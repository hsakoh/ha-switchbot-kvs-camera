"""TALK contract tests run without Home Assistant or camera/network access."""

import asyncio
import base64
import io
import json
import struct
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol

TALK = Path(__file__).resolve().parents[1] / "custom_components/switchbot_camera/talk"
sys.path.insert(0, str(TALK))
from model import (
    DEFAULT_TONE_HZ,
    DEFAULT_TONE_LENGTH,
    DEFAULT_TONE_LEVEL,
    SERVICE_SCHEMA,
    control_text,
    read_media,
    result_from_state,
)
from sdp_compat import CompatibilityRefused, normalize_bundled_answer


def wav_bytes(seconds=0.1, rate=48000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * round(rate * seconds))
    return stream.getvalue()


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), True, "bad"])
@pytest.mark.parametrize(
    "data_for_key",
    [
        lambda v: {"tone": "beep", "length": v},
        lambda v: {"tone": "beep", "hz": v},
        lambda v: {"media_file": "x.wav", "duration": v},
    ],
)
def test_non_positive_or_nonfinite_numbers_refused(data_for_key, value):
    with pytest.raises(vol.Invalid):
        SERVICE_SCHEMA(data_for_key(value))


def test_no_duration_cap_and_defaults():
    # Omitted duration means the whole media file; no upper bound is configured.
    assert "duration" not in SERVICE_SCHEMA({"media_file": "x.bin"})
    assert SERVICE_SCHEMA({"media_file": "x.bin", "duration": 3600})["duration"] == 3600
    assert SERVICE_SCHEMA({"tone": "beep", "length": 3600})["length"] == 3600
    default = SERVICE_SCHEMA({"tone": "beep"})
    assert default["use_two_way"] is True
    assert "length" not in default and "hz" not in default and "level" not in default
    assert (DEFAULT_TONE_HZ, DEFAULT_TONE_LEVEL, DEFAULT_TONE_LENGTH) == (700, 1, 4.8)


def test_tone_parameter_admission():
    assert SERVICE_SCHEMA({"tone": "beep", "hz": 8000, "level": 0.25})["hz"] == 8000
    for data in (
        {"tone": "beep", "hz": 24000},
        {"tone": "beep", "level": 1.5},
        {"tone": "beep", "level": 0},
        {"tone": "beep", "duration": 2},
        {"media_file": "x.wav", "hz": 440},
        {"media_file": "x.wav", "level": 0.5},
        {"media_file": "x.wav", "length": 2},
    ):
        with pytest.raises(vol.Invalid):
            SERVICE_SCHEMA(data)


def test_schema_choice_and_strictness():
    for data in (
        {},
        {"tone": "beep", "media_file": "x.wav"},
        {"tone": "unknown"},
        {"tone": "beep", "use_two_way": "yes"},
        {"tone": "beep", "unexpected": 1},
    ):
        with pytest.raises(vol.Invalid):
            SERVICE_SCHEMA(data)


def test_native_control_json():
    on = json.loads(control_text("fictional-client", True))
    off = json.loads(control_text("fictional-client", False))
    half = json.loads(
        control_text("fictional-client", True, intercom_mode="half-duplex")
    )
    assert list(on) == ["app", "device", "identifier", "timestamp", "type"]
    assert on["app"] and on["device"] and on["type"] == "audioTrack"
    assert type(on["timestamp"]) is int
    assert off["app"] is False and off["device"] is True
    assert half["device"] is False
    with pytest.raises(ValueError):
        control_text("fictional-client", 1)


def test_media_is_any_readable_file_under_admitted_roots(tmp_path):
    config = tmp_path / "config"
    (config / "talk").mkdir(parents=True)
    # Any format is accepted at this layer; decoding is the helper's job.
    payload = b"not-a-wav-but-bytes" * 1000
    (config / "talk" / "clip.mp3").write_bytes(payload)

    def admitted(path):
        return path.is_relative_to(config.resolve())

    encoded = read_media(config, "talk/clip.mp3", admitted)
    assert base64.b64decode(encoded) == payload
    long_wav = config / "talk" / "long.wav"
    long_wav.write_bytes(wav_bytes(seconds=600))
    assert len(base64.b64decode(read_media(config, str(long_wav), admitted))) > 0


def test_media_path_containment_is_ha_boundary(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    outside = tmp_path / "outside.wav"
    outside.write_bytes(wav_bytes())
    (config / "link.wav").symlink_to(outside)

    def admitted(path):
        return path.is_relative_to(config.resolve())

    for bad in (outside, config / "link.wav", config / "missing.wav"):
        with pytest.raises((ValueError, FileNotFoundError)):
            read_media(config, str(bad), admitted)
    allowlisted = tmp_path / "shared.wav"
    allowlisted.write_bytes(wav_bytes())
    assert read_media(config, str(allowlisted), lambda p: p == allowlisted.resolve())


def test_results_never_invent_sack_or_audibility():
    state = {
        "outbound_audio_rtp_packets": 4,
        "legacy_dcep": {"control_delivery": {"on": True, "off": False}},
    }
    assert result_from_state(state, 4, 4)["outcome"] == "STALLED"
    state["legacy_dcep"]["control_delivery"]["off"] = True
    assert result_from_state(state, 4, 5)["outcome"] == "STALLED"
    assert result_from_state(state, 5, 5)["outcome"] == "VALID"
    assert result_from_state(state, 5, 5)["acoustic"] == "UNKNOWN"
    assert result_from_state(state, 5, 5, failed=True)["outcome"] == "FAILED"
    state["media_receipt"] = {
        "dc_messages": [
            {
                "safe_protocol": {
                    "ack": 0,
                    "identifier": "MATCH_CURRENT",
                    "type": "audioTrack",
                }
            },
            {
                "safe_protocol": {
                    "ack": 9,
                    "identifier": "NOT_MATCH_CURRENT",
                    "type": "audioTrack",
                }
            },
        ]
    }
    assert result_from_state(state)["ack"] == [0]


def bundle_fixture():
    transport = "a=ice-ufrag:fixture\r\na=ice-pwd:fixture-password\r\na=fingerprint:sha-256 AA:BB\r\na=setup:active\r\n"
    session = "v=0\r\na=group:BUNDLE 0 1\r\n"
    video = "m=video 9 UDP/TLS/RTP/SAVPF 127\r\na=mid:0\r\na=rtcp-mux\r\n"
    audio = "m=audio 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 AAC/16000\r\n"
    offer = (
        session + video + transport + audio + "a=mid:1\r\na=rtcp-mux\r\n" + transport
    )
    answer = session + video + transport + audio
    return offer, answer


def test_compat_same_answer_bundle_only():
    offer, answer = bundle_fixture()
    normalized, report = normalize_bundled_answer(offer, answer)
    assert report["status"] == "NORMALIZED_EXPLICIT_BUNDLE"
    assert "a=mid:1" in normalized and "a=sendrecv" in normalized
    assert normalized.count("a=fingerprint:sha-256 AA:BB") == 2
    for bad in (
        answer.replace("a=group:BUNDLE 0 1\r\n", ""),
        answer.replace("a=group:BUNDLE 0 1", "a=group:BUNDLE 0 0"),
        answer + "a=ice-pwd:conflict\r\n",
        answer.replace("a=fingerprint:sha-256 AA:BB\r\n", ""),
    ):
        with pytest.raises(CompatibilityRefused):
            normalize_bundled_answer(offer, bad)


def test_real_native_sdp_profile():
    pytest.importorskip("aiortc")
    import aac_native
    from aiortc import RTCPeerConnection
    from aiortc.sdp import SessionDescription

    async def check():
        aac_native.install()
        pc = RTCPeerConnection()
        try:
            pc.addTransceiver("video", direction="sendrecv")
            pc.addTransceiver("audio", direction="sendrecv")
            pc.createDataChannel("fixture")
            offer = aac_native.shape_offer(await pc.createOffer())
            parsed = SessionDescription.parse(offer.sdp)
            audio = parsed.media[1]
            assert audio.fmt == aac_native.NATIVE_PT
            codec = next(c for c in audio.rtp.codecs if c.payloadType == 96)
            assert codec.mimeType == "audio/AAC" and codec.clockRate == 16000
            assert not codec.parameters and audio.direction == "sendrecv"
            assert "a=rtpmap:96 AAC/16000\r\n" in offer.sdp
            assert "a=fmtp:96" not in offer.sdp
            assert "sha-384" not in offer.sdp and "sha-512" not in offer.sdp
            assert "a=fingerprint:sha-256 " in offer.sdp
            assert parsed.media[0].fmt == [127]
        finally:
            await pc.close()

    asyncio.run(check())


def test_real_aac_framing_and_timestamp_steps():
    pytest.importorskip("aiortc")
    av = pytest.importorskip("av")
    from fractions import Fraction

    from aac_sender import AacEncoder

    outputs = {}
    for framing in ("raw", "adts", "rfc3640"):
        encoder = AacEncoder(framing, 10000)
        packets = []
        for i in range(40):
            frame = av.AudioFrame(format="s16", layout="mono", samples=960)
            frame.sample_rate, frame.pts, frame.time_base = (
                48000,
                i * 960,
                Fraction(1, 48000),
            )
            frame.planes[0].update(b"\0" * 1920)
            payloads, timestamp = encoder.encode(frame)
            packets.extend((p, timestamp) for p in payloads)
        assert len(packets) > 5
        assert {b[1] - a[1] for a, b in zip(packets, packets[1:])} == {1024}
        outputs[framing] = packets
    raw = outputs["raw"][0][0]
    assert outputs["adts"][0][0][:2] == b"\xff\xf1"
    assert outputs["adts"][0][0][7:] == raw
    assert outputs["rfc3640"][0][0] == struct.pack("!HH", 16, len(raw) << 3) + raw


def test_legacy_refuses_wrong_version(monkeypatch):
    pytest.importorskip("aiortc")
    import legacy_dcep

    monkeypatch.setattr(
        legacy_dcep.importlib.metadata, "version", lambda _: "unsupported"
    )
    with pytest.raises(ValueError, match="LEGACY_UNSUPPORTED"):
        legacy_dcep.attach(None, None, {}, 0, lambda: True)


def test_marker_only_first_owned_packet():
    pytest.importorskip("aiortc")
    from host_tx import attach_first_packet_marker

    sent = []

    async def send(data):
        sent.append(data)

    transport = SimpleNamespace(_send_rtp=send)
    sender = SimpleNamespace(kind="audio", transport=transport, _ssrc=42)
    packet = b"\x80\xe0\x00\x01" + struct.pack("!II", 1024, 42) + b"payload"

    async def check():
        attach_first_packet_marker(sender, {})
        await transport._send_rtp(packet)
        await transport._send_rtp(packet)

    asyncio.run(check())
    assert sent[0] == packet
    assert sent[1][1] == 96
    assert sent[1][:1] + sent[1][2:] == packet[:1] + packet[2:]


def test_decode_any_container_to_48k_mono_s16(tmp_path):
    pytest.importorskip("av")
    import av
    from worker import decode_media

    # 44.1 kHz stereo FLAC: not WAV, not 48 kHz, not mono. Decoder normalizes it.
    path = tmp_path / "sample.flac"
    with av.open(str(path), "w") as out:
        stream = out.add_stream("flac", rate=44100, layout="stereo")
        frame = av.AudioFrame(format="s16", layout="stereo", samples=44100)
        frame.sample_rate = 44100
        frame.planes[0].update(bytes(44100 * 2 * 2))
        for packet in stream.encode(frame):
            out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    raw = decode_media(path.read_bytes())
    assert len(raw) >= 48000 * 2 * 0.99 and len(raw) % 2 == 0
    clipped = decode_media(path.read_bytes(), seconds=0.5)
    assert len(clipped) == 48000 * 2 // 2


def test_tone_pcm_length_and_amplitude_follow_request():
    import array

    from worker import tone_pcm

    pcm = array.array("h", tone_pcm(700, 0.5, 0.25))
    assert len(pcm) == 12000
    assert max(abs(v) for v in pcm) <= 32767 * 0.5 + 1
    assert max(abs(v) for v in pcm) > 1000
