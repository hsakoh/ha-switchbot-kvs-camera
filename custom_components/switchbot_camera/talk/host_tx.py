#!/usr/bin/env python3
"""Bounded host-only TALK session; talk.py owns authorized live invocation.

WebRTC owns codec negotiation, encoding, DTLS and SRTP. Received media is not
decoded, persisted or played. API inputs are explicit PCM, never MIC.
"""

import asyncio
import contextlib
import json
import math
import time
from fractions import Fraction

import adapter as baseline
from aiortc import (
    AudioStreamTrack,
    RTCBundlePolicy,
    RTCConfiguration,
    RTCPeerConnection,
)
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame
from model import control_text

RATE = 48000
SAMPLES = 960
# AWS kvswebrtc-limits: SendICECandidate hard limit 20 TPS per WSS.
# Half-quota pacing avoids boundary bursts; never catch up after scheduling delay.
ICE_CANDIDATE_INTERVAL_SECONDS = 0.1


class TxFailure(RuntimeError):
    """Fixed local failure codes, never raw network error text."""


class PCMSource(AudioStreamTrack):
    """Finite explicit PCM with a real asynchronous source gate and 20 ms pacing.

    OFF blocks recv, rather than sending silence. Frames are copied at admission;
    the input format is s16/mono/48k/960 samples. No resampling or codec guessing.
    """

    def __init__(self, frames):
        super().__init__()
        self.payloads = []
        for frame in frames:
            if (
                not isinstance(frame, AudioFrame)
                or frame.format.name != "s16"
                or frame.layout.name != "mono"
                or frame.sample_rate != RATE
                or frame.samples != SAMPLES
            ):
                raise ValueError("PCM_REQUIRES_S16_MONO_48000_960")
            self.payloads.append(bytes(frame.planes[0])[: SAMPLES * 2])
        if not self.payloads:
            raise ValueError("PCM_INPUT_REQUIRED")
        self.gate = asyncio.Event()
        self.active = False
        self.deadline = 0.0
        self.index = 0
        self.frames_emitted = 0
        self.next_at = 0.0
        self.exhausted = None

    def enable(self, deadline, *, max_frames=None):
        if self.readyState != "live" or self.index >= len(self.payloads):
            raise TxFailure("SOURCE_EXHAUSTED")
        # PCM count owns normal completion; deadline is only a finite stall guard.
        requested = round((deadline - time.monotonic()) * RATE / SAMPLES)
        self.frame_limit = min(
            len(self.payloads), max_frames if max_frames is not None else requested
        )
        self.deadline = deadline + (2.0 if max_frames is None else 0.0)
        self.active = True
        self.next_at = time.monotonic()
        self.gate.set()

    def disable(self):
        self.active = False
        self.gate.clear()

    def stop(self):
        self.active = False
        super().stop()
        self.gate.set()  # Wake pending recv so close cannot strand a task.

    async def recv(self):
        while self.readyState == "live":
            await self.gate.wait()
            if self.readyState != "live":
                break
            if not self.active:
                continue
            if not getattr(self, "aac_paced", False):
                await asyncio.sleep(max(0, self.next_at - time.monotonic()))
            if not self.active:
                continue
            if time.monotonic() >= self.deadline or self.index >= self.frame_limit:
                self.disable()
                if self.exhausted is not None:
                    self.exhausted()
                continue
            frame = AudioFrame(format="s16", layout="mono", samples=SAMPLES)
            frame.sample_rate = RATE
            frame.pts = self.index * SAMPLES
            frame.time_base = Fraction(1, RATE)
            frame.planes[0].update(self.payloads[self.index])
            self.index += 1
            self.frames_emitted += 1
            self.next_at = max(self.next_at + SAMPLES / RATE, time.monotonic())
            return frame
        raise MediaStreamError


def attach_first_packet_marker(sender, state):
    """Experimental aiortc 1.17.0 owned-instance, plaintext audio-RTP policy.

    Only the marker bit changes; the original DTLS method still protects SRTP.
    RTCP, other SSRCs and every other byte pass through unchanged.
    """
    import aiortc
    from aiortc.rtp import is_rtcp

    if aiortc.__version__ != "1.17.0" or sender.kind != "audio":
        raise ValueError("MARKER_UNSUPPORTED_SENDER_OR_VERSION")
    transport = sender.transport
    original = transport._send_rtp
    evidence = state["rtp_marker"] = {
        "policy": "first-packet",
        "boundary": "owned audio SSRC before SRTP protect",
        "packets": 0,
        "marker_1": 0,
        "marker_0": 0,
        "changed_packets": 0,
        "non_marker_bytes_preserved": True,
    }

    async def send(data):
        if (
            len(data) >= 12
            and data[0] >> 6 == 2
            and not is_rtcp(data)
            and int.from_bytes(data[8:12], "big") == sender._ssrc
        ):
            marker = int(evidence["packets"] == 0)
            updated = data[:1] + bytes([(data[1] & 0x7F) | (marker << 7)]) + data[2:]
            assert updated[:1] == data[:1] and updated[2:] == data[2:]
            assert (updated[1] & 0x7F) == (data[1] & 0x7F)
            evidence["changed_packets"] += int(updated != data)
            pts = evidence.setdefault("payload_type_counts", {})
            pt = str(updated[1] & 0x7F)
            pts[pt] = pts.get(pt, 0) + 1
            evidence["packets"] += 1
            evidence["marker_1" if updated[1] & 0x80 else "marker_0"] += 1
            data = updated
        await original(data)

    transport._send_rtp = send


class HostSession:
    """One owner of peer, retained DC, WSS, source and signaling task.

    API: construct -> await start(ws, ice_servers) -> on()/off() -> await close().
    start returns after answer+ICE+DTLS audio readiness; DC is independent.
    Missing audio readiness is fatal. ON uses a non-extendable finite deadline.
    Local OFF is synchronous, detaches sender and disables PCM before DC dispatch.
    A frame already handed to aiortc can be in flight; OFF is not remote silence
    acknowledgement. Hard cutoff also closes the peer to terminate that transport.
    """

    def __init__(
        self,
        cid,
        source,
        *,
        tx_seconds=8.0,
        session_seconds=45.0,
        intercom_mode="two-way",
        rtp_marker_policy=None,
        audio_codec="aac-native",
        audio_pt=110,
        pcm_after_on_sack=False,
        post_on_delay=0.3,
        aac_framing="raw",
        aac_bitrate=10000,
    ):
        if audio_codec not in ("opus", "aac", "aac-native"):
            raise ValueError("INVALID_AUDIO_CODEC")
        if type(audio_pt) is not int or not 96 <= audio_pt <= 127:
            raise ValueError("INVALID_AAC_PAYLOAD_TYPE")
        if audio_codec not in ("aac", "aac-native") and audio_pt != 110:
            raise ValueError("AUDIO_PT_AAC_ONLY")
        if (
            type(pcm_after_on_sack) is not bool
            or not math.isfinite(post_on_delay)
            or not 0 <= post_on_delay <= 2
        ):
            raise ValueError("INVALID_ON_SACK_GATE")
        self.pcm_after_on_sack, self.post_on_delay = pcm_after_on_sack, post_on_delay
        self.on_gate_task = None
        self.audio_codec = audio_codec
        self.audio_pt = 96 if audio_codec == "aac-native" else audio_pt
        self.aac_framing, self.aac_bitrate = aac_framing, aac_bitrate
        if (
            aac_framing not in ("raw", "adts", "rfc3640")
            or not 6000 <= aac_bitrate <= 64000
        ):
            raise ValueError("INVALID_AAC_ENCODING")
        if rtp_marker_policy is None:
            rtp_marker_policy = (
                "first-packet" if audio_codec in ("aac", "aac-native") else "default"
            )
        if audio_codec in ("aac", "aac-native"):
            source.aac_paced = True
        if rtp_marker_policy not in ("default", "first-packet"):
            raise ValueError("INVALID_RTP_MARKER_POLICY")
        self.rtp_marker_policy = rtp_marker_policy
        control_text(cid, False, intercom_mode=intercom_mode)
        self.intercom_mode = intercom_mode
        if not isinstance(source, PCMSource):
            raise ValueError("EXPLICIT_PCM_SOURCE_REQUIRED")
        if not (
            math.isfinite(tx_seconds)
            and tx_seconds > 0
            and math.isfinite(session_seconds)
            and session_seconds > 0
        ):
            raise ValueError("INVALID_BOUNDS")
        self.cid, self.source = cid, source
        self.tx_seconds, self.session_seconds = tx_seconds, session_seconds
        self.pc = self.dc = self.sender = self.ws = None
        self.signal_task = self.monitor_task = self.ice_task = None
        self.timers = []
        self.deadline = None
        self.closed = False
        self.closing = False
        self.state = {"message_counts": {}, "cleanup": {}, "controls_dispatched": 0}
        self.close_task = None
        self.closed_event = asyncio.Event()
        self.source.exhausted = lambda: self.request_close("SOURCE_EXHAUSTED")

    def request_close(self, reason):
        self.state.setdefault("stop_reason", reason)
        self.local_off()
        if self.close_task is None and not self.closed and not self.closing:
            self.close_task = asyncio.create_task(self.close())

    def local_off(self):
        self.state["on_requested"] = False
        if (
            self.on_gate_task is not None
            and self.on_gate_task is not asyncio.current_task()
        ):
            self.on_gate_task.cancel()
        self.source.disable()
        if self.sender is not None:
            self.sender.replaceTrack(None)
        self.state["local_tx_enabled"] = False

    def ready(self):
        if not self.pc or not self.dc or not self.sender:
            return False
        transceiver = next(
            t for t in self.pc.getTransceivers() if t.sender is self.sender
        )
        checks = {
            "owner_active": not self.closing and not self.closed,
            "answer_accepted": bool(self.state.get("remote_description_accepted")),
            "remote_description_present": self.pc.remoteDescription is not None,
            "peer_connected": self.pc.connectionState == "connected",
            "ice_connected": self.pc.iceConnectionState in ("connected", "completed"),
            "dtls_connected": self.sender.transport.state == "connected",
            "audio_send_negotiated": transceiver.currentDirection
            in ("sendonly", "sendrecv"),
            "signaling_active": self.signal_task is not None
            and not self.signal_task.done(),
        }
        self.state["audio_readiness"] = checks
        self.record_readiness(checks)
        return all(checks.values())

    def record_readiness(self, checks=None, *, force=False):
        if self.pc is None or self.sender is None:
            return
        audio = next(t for t in self.pc.getTransceivers() if t.sender is self.sender)
        sctp_dtls = self.pc.sctp.transport if self.pc.sctp is not None else None
        snapshot = {
            "checks": dict(checks or self.state.get("audio_readiness", {})),
            "peer": self.pc.connectionState,
            "ice": self.pc.iceConnectionState,
            "sender_dtls": self.sender.transport.state,
            "sctp_dtls": sctp_dtls.state if sctp_dtls is not None else None,
            "sender_sctp_dtls_identical": self.sender.transport is sctp_dtls,
            "sender_sctp_dtls_equal": self.sender.transport == sctp_dtls,
            "current_direction": audio.currentDirection,
            "sctp": self.pc.sctp.state if self.pc.sctp is not None else None,
            "dc": self.dc.readyState if self.dc is not None else None,
        }
        history = self.state.setdefault("readiness_history", [])
        previous = (
            {k: v for k, v in history[-1].items() if k != "elapsed_seconds"}
            if history
            else None
        )
        if force or snapshot != previous:
            snapshot["elapsed_seconds"] = time.monotonic() - self.started_monotonic
            history.append(snapshot)

    def dispatch(self, on):
        if self.dc is None or self.dc.readyState != "open":
            raise TxFailure("DC_NOT_OPEN")
        if self.dc.bufferedAmount > 16384:
            raise TxFailure("DC_BACKPRESSURE")
        self.dc.send(
            control_text(self.cid, on, intercom_mode=self.intercom_mode)
        )  # Text, never binary.
        self.state["controls_dispatched"] += 1
        key = "on_dispatched" if on else "off_dispatched"
        self.state[key] = True
        if not on:
            self.state["off_dispatch_failed"] = False

    def _enable_pcm(self):
        now = time.monotonic()
        self.deadline = now + self.tx_seconds + 2.0
        self.timers.append(
            asyncio.get_running_loop().call_at(
                self.deadline, self.request_close, "TX_CUTOFF"
            )
        )
        self.state["activation_monotonic"] = now
        self.state["audio_ordering"]["pcm_enabled_elapsed_seconds"] = (
            now - self.started_monotonic
        )
        self.source.enable(
            self.deadline, max_frames=math.ceil(self.tx_seconds * RATE / SAMPLES)
        )
        self.sender.replaceTrack(self.source)
        self.state["local_tx_enabled"] = True

    async def _pcm_after_on(self):
        try:
            async with asyncio.timeout(8.0):
                while self.dc.readyState != "open":
                    await asyncio.sleep(0.01)
                if not self.state.get("on_dispatched"):
                    self.dispatch(True)
                await self.pc.sctp._legacy_on_delivered.wait()
                await asyncio.sleep(self.post_on_delay)
                if not self.ready() or not self.state.get("on_requested"):
                    raise TxFailure("NEGOTIATION_NOT_READY")
                self._enable_pcm()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.request_close("ON_SACK_GATE_FAILED")

    def on(self):
        if not self.ready():
            self.local_off()
            raise TxFailure("NEGOTIATION_NOT_READY")
        if self.pcm_after_on_sack:
            if self.state.get("on_requested") or self.state.get("off_dispatched"):
                return
            self.state["on_requested"] = True
            self.state["dc_at_activation"] = self.dc.readyState
            self.state["peer_at_activation"] = self.pc.connectionState
            self.state["ice_at_activation"] = self.pc.iceConnectionState
            self.state["dtls_at_activation"] = self.sender.transport.state
            self.state["sctp_at_activation"] = self.pc.sctp.state
            self.on_gate_task = asyncio.create_task(self._pcm_after_on())
            return
        now = time.monotonic()
        if self.deadline is not None and now >= self.deadline:
            self.request_close("TX_CUTOFF")
            raise TxFailure("TX_CUTOFF")
        if self.deadline is None:
            self.deadline = now + self.tx_seconds + 2.0
            self.timers.append(
                asyncio.get_running_loop().call_at(
                    self.deadline, self.request_close, "TX_CUTOFF"
                )
            )
        try:
            self.state["dc_at_activation"] = self.dc.readyState
            self.state["peer_at_activation"] = self.pc.connectionState
            self.state["ice_at_activation"] = self.pc.iceConnectionState
            self.state["dtls_at_activation"] = self.sender.transport.state
            self.state["sctp_at_activation"] = self.pc.sctp.state
            if self.dc.readyState == "open":
                self.dispatch(True)
            self.state["activation_monotonic"] = now
            self.source.enable(
                self.deadline, max_frames=math.ceil(self.tx_seconds * RATE / SAMPLES)
            )
            self.sender.replaceTrack(self.source)
            self.state["local_tx_enabled"] = True
        except BaseException:
            self.local_off()
            with contextlib.suppress(Exception):
                self.dispatch(False)
            raise

    def off(self):
        self.local_off()  # No awaits, remote ACK or transport dependency.
        if self.state.get("off_dispatched"):
            return True
        if not self.state.get("on_dispatched"):
            return False
        try:
            self.dispatch(False)
            return True  # Local dispatch only, not ACK.
        except Exception:
            self.state["off_dispatch_failed"] = True
            return False

    async def _monitor(self):
        try:
            await baseline.candidate.receive_signaling(self.ws, self.pc, self.state)
        except asyncio.CancelledError:
            raise
        except baseline.candidate.ProbeFailure as error:
            self.state["first_error"] = error.diagnostic
            self.state["signaling_failure"] = True
        except Exception:
            self.state["signaling_failure"] = True
        finally:
            if not self.closing:
                self.request_close("SIGNALING_STOP")

    async def start(self, ws, ice_servers, *, ready_seconds=60.0):
        if self.pc is not None or self.closed or self.closing:
            raise TxFailure("OWNER_NOT_FRESH")
        if not math.isfinite(ready_seconds) or not 45 <= ready_seconds <= 75:
            raise ValueError("INVALID_READY_BOUND")
        self.ws = ws
        started = self.started_monotonic = time.monotonic()
        self.timers.append(
            asyncio.get_running_loop().call_later(
                self.session_seconds, self.request_close, "SESSION_CUTOFF"
            )
        )
        try:
            async with asyncio.timeout(ready_seconds):
                # Pinned KvsPullFlowManager.x0: MAXBUNDLE; k0 adds video before audio.
                self.pc = RTCPeerConnection(
                    RTCConfiguration(
                        iceServers=ice_servers, bundlePolicy=RTCBundlePolicy.MAX_BUNDLE
                    )
                )
                if self.audio_codec == "aac-native":
                    import aac_native

                    aac_native.install(self.aac_framing, self.aac_bitrate)
                    self.pc._aac_native_state = self.state
                self.pc.addTransceiver(
                    "video",
                    direction="sendrecv"
                    if self.audio_codec == "aac-native"
                    else "recvonly",
                )
                if self.audio_codec == "aac":
                    from aac_sender import install
                    from aiortc import RTCRtpSender

                    install(self.audio_pt)
                audio = self.pc.addTransceiver(
                    self.source,
                    direction="sendonly" if self.audio_codec == "aac" else "sendrecv",
                )
                if self.audio_codec == "aac":
                    audio.setCodecPreferences(
                        [
                            c
                            for c in RTCRtpSender.getCapabilities("audio").codecs
                            if c.mimeType.lower() == "audio/mpeg4-generic"
                        ]
                    )
                self.sender = audio.sender
                if self.audio_codec == "aac-native":
                    self.sender._stream_id = "KvsLocalMediaStream"
                    self.source._id = "KvsAudioTrack"
                    self.sender._track_id = "KvsAudioTrack"
                if self.pcm_after_on_sack:
                    from aiortc.rtp import is_rtcp

                    ordering = self.state["audio_ordering"] = {
                        "pcm_after_on_sack": True,
                        "post_on_delay": self.post_on_delay,
                        "clock": "session started_monotonic",
                        "rtp_packets": 0,
                    }
                    original_send = self.sender.transport._send_rtp

                    async def ordered_send(data):
                        if (
                            len(data) >= 12
                            and not is_rtcp(data)
                            and int.from_bytes(data[8:12], "big") == self.sender._ssrc
                        ):
                            elapsed = time.monotonic() - started
                            ordering.setdefault("first_rtp_elapsed_seconds", elapsed)
                            ordering["last_rtp_elapsed_seconds"] = elapsed
                            ordering["rtp_packets"] += 1
                        await original_send(data)

                    self.sender.transport._send_rtp = ordered_send
                if self.audio_codec in ("aac", "aac-native"):
                    from aac_sender import attach_pacing

                    attach_pacing(self.sender, self.state)
                if self.rtp_marker_policy == "first-packet":
                    attach_first_packet_marker(self.sender, self.state)
                from media_receipt import attach as attach_receipt

                attach_receipt(self.sender, self.state, started)
                self.state["connection_states"] = [self.pc.connectionState]
                self.state["ice_states"] = [self.pc.iceConnectionState]
                self.state["dc_states"] = []

                @self.pc.on("iceconnectionstatechange")
                def ice_change():
                    self.state["ice_states"].append(self.pc.iceConnectionState)

                self.dc = self.pc.createDataChannel(
                    "data-channel-of-" + self.cid,
                    ordered=True,
                    negotiated=False,
                    protocol="",
                )
                from media_receipt import attach_dc

                attach_dc(self.dc, self.state)
                from transport_trace import attach

                attach(self.pc, self.state, started)
                from legacy_dcep import attach as attach_legacy

                attach_legacy(
                    self.pc.sctp,
                    self.dc,
                    self.state,
                    started,
                    lambda: not self.closing and not self.closed,
                )

                @self.sender.transport.on("statechange")
                def dtls_change():
                    self.state.setdefault("dtls_states", []).append(
                        self.sender.transport.state
                    )

                self.state["dtls_states"] = [self.sender.transport.state]

                @self.pc.on("connectionstatechange")
                def connection_change():
                    self.state["connection_states"].append(self.pc.connectionState)
                    self.state.setdefault("transport_events", []).append(
                        {
                            "peer": self.pc.connectionState,
                            "ice": self.pc.iceConnectionState,
                            "dtls": self.sender.transport.state,
                            "sctp": self.pc.sctp.state,
                            "elapsed_seconds": time.monotonic() - started,
                        }
                    )
                    if self.pc.connectionState in ("failed", "closed", "disconnected"):
                        self.request_close("PEER_UNUSABLE")

                self.state["dc_states"].append(self.dc.readyState)

                @self.dc.on("open")
                def channel_opened():
                    self.state["dc_states"].append(self.dc.readyState)
                    if (
                        self.source.active or self.state.get("on_requested")
                    ) and not self.state.get("on_dispatched"):
                        try:
                            self.dispatch(True)
                        except TxFailure:
                            self.state["on_dispatch_failed"] = True

                @self.dc.on("close")
                def channel_closed():
                    self.state["dc_states"].append(self.dc.readyState)
                    self.request_close("DC_CLOSED")

                self.signal_task = asyncio.create_task(self._monitor())
                offer = await self.pc.createOffer()
                # Legacy KVS C setRemoteDescription overwrites its SHA-256 buffer
                # for every fingerprint line, including unsupported SHA-384/512.
                # Advertise the actual certificate's SHA-256 only, like native.
                from aiortc import RTCSessionDescription

                offer = RTCSessionDescription(
                    sdp="\r\n".join(
                        line
                        for line in offer.sdp.splitlines()
                        if not line.startswith(
                            ("a=fingerprint:sha-384 ", "a=fingerprint:sha-512 ")
                        )
                    )
                    + "\r\n",
                    type=offer.type,
                )
                if self.audio_codec == "aac-native":
                    offer = aac_native.shape_offer(offer)
                await self.pc.setLocalDescription(offer)
                self.state["offer_created"] = True
                self.state["offer_audio"] = baseline.candidate.audio_summary(
                    self.pc.localDescription.sdp
                )
                # Native callback sends original onCreateSuccess SDP, candidates separately.
                self.state["offer_wire_transport"] = (
                    baseline.candidate.transport_structure(offer.sdp)
                )
                await self.ws.send_json(
                    baseline.candidate.envelope(offer.sdp, self.cid)
                )
                self.state["offer_sent"] = True

                async def send_candidates():
                    mid, media_index = None, -1
                    self.state["ice_candidates_sent"] = 0
                    for line in self.pc.localDescription.sdp.replace("\r", "").split(
                        "\n"
                    ):
                        if line.startswith("m="):
                            media_index += 1
                        elif line.startswith("a=mid:"):
                            mid = line[6:]
                        elif line.startswith("a=candidate:"):
                            payload = {
                                "candidate": line[2:],
                                "sdpMid": mid,
                                "sdpMLineIndex": media_index,
                            }
                            encoded = (
                                baseline.candidate.base64.urlsafe_b64encode(
                                    json.dumps(payload, separators=(",", ":")).encode()
                                )
                                .decode()
                                .rstrip("=")
                            )
                            await asyncio.sleep(ICE_CANDIDATE_INTERVAL_SECONDS)
                            if self.closing or self.closed or self.signal_task.done():
                                raise TxFailure("SIGNALING_STOP")
                            await self.ws.send_json(
                                {
                                    "action": "ICE_CANDIDATE",
                                    "recipientClientId": "",
                                    "senderClientId": self.cid,
                                    "messagePayload": encoded,
                                }
                            )
                            self.state["ice_candidates_sent"] += 1

                self.ice_task = asyncio.create_task(send_candidates())

                def candidates_done(task):
                    if not task.cancelled() and task.exception() is not None:
                        self.request_close("SIGNALING_STOP")

                self.ice_task.add_done_callback(candidates_done)
                while not self.ready():
                    if self.ice_task.done():
                        self.ice_task.result()
                    if self.closing or self.closed or self.signal_task.done():
                        raise TxFailure("SIGNALING_STOP")
                    await asyncio.sleep(0.01)
                self.state["ready"] = True
                return self
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self.closed:
            return
        if self.closing:
            await self.closed_event.wait()
            return
        self.ready()  # Preserve exact subpredicates before local cleanup changes them.
        self.record_readiness(force=True)
        self.closing = True
        if self.state.get("activation_monotonic") is not None:
            self.state["activation_elapsed_seconds"] = (
                time.monotonic() - self.state["activation_monotonic"]
            )
        if self.sender is not None:
            self.state["dtls_before_cleanup"] = self.sender.transport.state
        if self.pc is not None and self.pc.sctp is not None:
            self.state["sctp_before_cleanup"] = self.pc.sctp.state
        self.off()
        self.source.stop()
        if self.state.get("off_dispatched") and self.pc is not None:
            delivered = getattr(self.pc.sctp, "_legacy_off_delivered", None)
            if delivered is not None:
                try:
                    await asyncio.wait_for(delivered.wait(), 0.75)
                except TimeoutError:
                    self.state["off_sctp_delivery_timeout"] = True
        receipt = self.state.get("media_receipt", {})
        if (
            self.state.get("stop_reason") == "SOURCE_EXHAUSTED"
            and receipt.get("instrumented")
            and not receipt["matching_report_blocks"]
        ):
            before = self.source.frames_emitted
            until = time.monotonic() + 8.0
            while time.monotonic() < until and not receipt["matching_report_blocks"]:
                await asyncio.sleep(min(0.1, max(0, until - time.monotonic())))
            receipt["post_audio_grace_seconds"] = round(
                8.0 - max(0, until - time.monotonic()), 3
            )
            receipt["grace_pcm_frames_delta"] = self.source.frames_emitted - before
        for timer in self.timers:
            timer.cancel()
        self.timers.clear()
        for task in (self.signal_task, self.ice_task):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(task, 1)
        for name, resource in (("peer", self.pc), ("wss", self.ws)):
            if resource is not None:
                try:
                    await asyncio.wait_for(resource.close(), 2)
                    self.state["cleanup"][name] = "CLOSED"
                except Exception:
                    self.state["cleanup"][name] = "FAILED"
        self.closed = True
        self.state["cleanup"]["source"] = self.source.readyState
        self.closed_event.set()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()
