"""Authenticated real-SRTP loopback, constrained to localhost."""

import asyncio
import base64
import ipaddress
import json
import socket
from types import MethodType, SimpleNamespace

import pytest


@pytest.mark.parametrize("legacy_no_ack", [False, True])
def test_native_session_loopback(monkeypatch, legacy_no_ack):
    pytest.importorskip("aiortc")
    av = pytest.importorskip("av")
    import aiohttp
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.sdp import candidate_from_sdp
    from host_tx import HostSession
    from worker import pcm_source

    # No discovery, vendor HTTP, AWS or non-loopback socket traffic is possible.
    original_sendto = socket.socket.sendto
    original_connect = socket.socket.connect

    def sendto(sock, data, *args):
        address = args[-1]
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            assert ipaddress.ip_address(address[0]).is_loopback
        return original_sendto(sock, data, *args)

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            assert ipaddress.ip_address(address[0]).is_loopback
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "sendto", sendto)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **kwargs: ["127.0.0.1"])

    async def check():
        queue, packets, decoded, controls = asyncio.Queue(), [], [], []
        remote = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        decoder = av.CodecContext.create("aac", "r")
        decoder.extradata = bytes.fromhex("1408")

        @remote.on("datachannel")
        def channel(dc):
            @dc.on("message")
            def message(text):
                controls.append(json.loads(text))

        class WS:
            closed = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await queue.get()

            async def close(self):
                self.closed = True

            async def send_json(self, value):
                from candidate import decode_payload

                payload = decode_payload(value["messagePayload"])
                if value["action"] == "SDP_OFFER":
                    assert "a=rtpmap:96 AAC/16000\r\n" in payload["sdp"]
                    assert "sha-512" not in payload["sdp"]
                    await remote.setRemoteDescription(
                        RTCSessionDescription(payload["sdp"], "offer")
                    )
                    if legacy_no_ack:
                        from aiortc.rtcsctptransport import (
                            DATA_CHANNEL_ACK,
                            WEBRTC_DCEP,
                        )

                        send = remote.sctp._send

                        async def suppress_ack(
                            stream_id, protocol, data, *args, **kwargs
                        ):
                            if protocol == WEBRTC_DCEP and data == bytes(
                                [DATA_CHANNEL_ACK]
                            ):
                                return
                            return await send(
                                stream_id, protocol, data, *args, **kwargs
                            )

                        remote.sctp._send = suppress_ack
                    audio = remote.getTransceivers()[1]
                    audio._codecs = [
                        c for c in audio._codecs if c.mimeType.lower() == "audio/aac"
                    ]
                    audio.direction = "sendrecv"
                    audio._headerExtensions = []

                    async def receive(this, packet, arrival_time_ms):
                        packets.append(
                            (packet.payload_type, packet.timestamp, packet.marker)
                        )
                        decoded.extend(decoder.decode(av.Packet(packet.payload)))

                    audio.receiver._handle_rtp_packet = MethodType(
                        receive, audio.receiver
                    )
                    await remote.setLocalDescription(await remote.createAnswer())
                    sdp = remote.localDescription.sdp.replace(
                        "AAC/16000/1", "AAC/16000"
                    )
                    encoded = base64.b64encode(
                        json.dumps({"type": "answer", "sdp": sdp}).encode()
                    ).decode()
                    await queue.put(
                        SimpleNamespace(
                            type=aiohttp.WSMsgType.TEXT,
                            data=json.dumps(
                                {"messageType": "SDP_ANSWER", "messagePayload": encoded}
                            ),
                        )
                    )
                else:
                    candidate = candidate_from_sdp(
                        payload["candidate"].removeprefix("candidate:")
                    )
                    candidate.sdpMid = payload["sdpMid"]
                    candidate.sdpMLineIndex = payload["sdpMLineIndex"]
                    await remote.addIceCandidate(candidate)

        source = pcm_source({"tone": "beep", "length": 0.64})
        owner = HostSession(
            "loopback-client",
            source,
            tx_seconds=0.64,
            session_seconds=70,
            audio_codec="aac-native",
            pcm_after_on_sack=True,
        )
        try:
            await owner.start(WS(), [], ready_seconds=60)
            owner.on()
            await asyncio.wait_for(owner.closed_event.wait(), 12)
            assert source.frames_emitted == 32
            assert len(packets) >= 7 and decoded
            assert {p[0] for p in packets} == {96}
            assert [p[2] for p in packets] == [1] + [0] * (len(packets) - 1)
            assert {b[1] - a[1] for a, b in zip(packets, packets[1:])} == {1024}
            assert controls[0]["app"] and controls[0]["device"]
            assert controls[-1]["app"] is False and controls[-1]["device"]
            assert owner.state["legacy_dcep"]["control_delivery"] == {
                "on": True,
                "off": True,
            }
            assert owner.state["native_answer"]["answer_untouched"]
            if legacy_no_ack:
                assert owner.state["legacy_dcep"]["legacy_assumed_open"]
                assert owner.state["legacy_dcep"]["remote_DCEP_ACK"] is False
        finally:
            await owner.close()
            await remote.close()

    asyncio.run(check())
