"""RFC 3640 AAC-hbr sender for the camera's AAC-only audio negotiation.

Uses the installed FFmpeg AAC encoder; aiortc retains RTP, DTLS and SRTP.
Only sendonly is offered: this tool never claims AAC receive support.
"""

import struct
from fractions import Fraction

import aiortc.codecs as codecs
import aiortc.rtcrtpsender as sender
from aiortc.rtcrtpparameters import RTCRtpCodecParameters
from av import AudioResampler, CodecContext

AAC = RTCRtpCodecParameters(
    mimeType="audio/MPEG4-GENERIC",
    clockRate=16000,
    channels=1,
    payloadType=110,
    parameters={
        "streamtype": "5",
        "profile-level-id": "1",
        "mode": "AAC-hbr",
        "config": "1408",
        "sizelength": "13",
        "indexlength": "3",
        "indexdeltalength": "3",
    },
)


class AacEncoder:
    def __init__(self, framing="rfc3640", bitrate=24000):
        self.framing = framing
        if framing not in ("raw", "adts", "rfc3640"):
            raise ValueError("INVALID_AAC_FRAMING")
        self.codec = CodecContext.create("aac", "w")
        self.codec.sample_rate = 16000
        self.codec.layout = "mono"
        self.codec.format = "fltp"
        self.codec.bit_rate = bitrate
        self.codec.time_base = Fraction(1, 16000)
        self.codec.open()
        if self.codec.extradata[:2] != bytes.fromhex("1408"):
            raise ValueError("AAC_CONFIG_MISMATCH")
        self.resampler = AudioResampler(format="fltp", layout="mono", rate=16000)
        self.origin = None

    def encode(self, frame, force_keyframe=False):
        payloads, timestamp = [], None
        for converted in self.resampler.resample(frame):
            for packet in self.codec.encode(converted):
                # RFC3640 AU-headers-length=16 bits, AU-size=13, AU-index=3.
                raw = bytes(packet)
                if len(raw) > 8191:
                    raise ValueError("AAC_AU_TOO_LARGE")
                if self.origin is None:
                    self.origin = packet.pts
                if timestamp is None:
                    timestamp = packet.pts - self.origin
                # aiortc sends a returned batch with one timestamp. At 20ms input
                # and 64ms AAC frames there is at most one AU per call.
                if payloads:
                    raise ValueError("AAC_MULTIPLE_AU_UNSUPPORTED")
                if self.framing == "rfc3640":
                    raw = struct.pack("!HH", 16, len(raw) << 3) + raw
                elif self.framing == "adts":
                    size = len(raw) + 7
                    raw = (
                        bytes(
                            [
                                0xFF,
                                0xF1,
                                0x60,
                                0x40 | (size >> 11),
                                (size >> 3) & 255,
                                ((size & 7) << 5) | 0x1F,
                                0xFC,
                            ]
                        )
                        + raw
                    )
                payloads.append(raw)
        return payloads, timestamp or 0

    def pack(self, packet):
        raise ValueError("AAC_PREENCODED_INPUT_NOT_SUPPORTED")


def attach_pacing(sender, state):
    """Pace encoded AUs, not 20ms input chunks; preserve real RTP/SRTP sender."""
    import asyncio
    import time

    original = sender._next_encoded_frame
    next_at = None
    evidence = state["aac_rtp"] = {
        "packets": 0,
        "clock_rate": 16000,
        "au_samples": 1024,
        "timestamp_step_counts": {},
        "first_elapsed": None,
        "last_elapsed": None,
        "frame_interval_seconds": 0.064,
    }
    origin = time.monotonic()
    previous = None

    async def next_frame(codec, *args):  # aiortc 1.17 also passes the track
        nonlocal next_at, previous
        evidence["payload_type"] = codec.payloadType
        frame = await original(codec, *args)
        if frame is not None:
            now = time.monotonic()
            if next_at is not None:
                await asyncio.sleep(max(0, next_at - now))
            now = time.monotonic()
            next_at = now + 0.064
            if previous is not None:
                step = str((frame.timestamp - previous) % 2**32)
                evidence["timestamp_step_counts"][step] = (
                    evidence["timestamp_step_counts"].get(step, 0) + 1
                )
            previous = frame.timestamp
            evidence["packets"] += len(frame.payloads)
            elapsed = now - origin
            if evidence["first_elapsed"] is None:
                evidence["first_elapsed"] = elapsed
            evidence["last_elapsed"] = elapsed
            span = elapsed - evidence["first_elapsed"]
            evidence["pps"] = (evidence["packets"] - 1) / span if span else None
        return frame

    sender._next_encoded_frame = next_frame


def install(payload_type=110):
    """Register AAC at the selected dynamic PT; one active host session per process."""
    if type(payload_type) is not int or not 96 <= payload_type <= 127:
        raise ValueError("INVALID_AAC_PAYLOAD_TYPE")
    AAC.payloadType = payload_type
    if any(c.mimeType.lower() == AAC.mimeType.lower() for c in codecs.CODECS["audio"]):
        return
    codecs.CODECS["audio"].append(AAC)
    original = sender.get_encoder

    def get_encoder(codec):
        if codec.mimeType.lower() == AAC.mimeType.lower():
            return AacEncoder()
        return original(codec)

    sender.get_encoder = get_encoder
