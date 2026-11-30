"""Native camera SDP profile; codecs are session-local process configuration.
Only AAC is permitted in the selected answer. No captured transport identities.
"""

import aiortc.codecs as codecs
import aiortc.rtcrtpsender as sender
from aiortc import RTCSessionDescription
from aiortc.rtcrtpparameters import (
    RTCRtcpFeedback,
    RTCRtpCodecParameters,
    RTCRtpHeaderExtensionParameters,
)

NATIVE_PT = [111, 63, 103, 104, 9, 96, 102, 0, 8, 106, 105, 13, 110, 112, 113, 126]
EXTENSIONS = [
    (14, "urn:ietf:params:rtp-hdrext:ssrc-audio-level"),
    (2, "http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time"),
    (4, "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01"),
    (9, "urn:ietf:params:rtp-hdrext:sdes:mid"),
]


def install(framing="raw", bitrate=10000):
    from aac_sender import AacEncoder

    specs = [
        (111, "opus", 48000, 2, {"minptime": 10, "useinbandfec": 1}),
        (63, "red", 48000, 2, {"111/111": None}),
        (103, "ISAC", 16000, 1, {}),
        (104, "ISAC", 32000, 1, {}),
        (9, "G722", 8000, 1, {}),
        (96, "AAC", 16000, 1, {}),
        (102, "ILBC", 8000, 1, {}),
        (0, "PCMU", 8000, 1, {}),
        (8, "PCMA", 8000, 1, {}),
        (106, "CN", 32000, 1, {}),
        (105, "CN", 16000, 1, {}),
        (13, "CN", 8000, 1, {}),
        (110, "telephone-event", 48000, 1, {}),
        (112, "telephone-event", 32000, 1, {}),
        (113, "telephone-event", 16000, 1, {}),
        (126, "telephone-event", 8000, 1, {}),
    ]
    codecs.CODECS["audio"][:] = [
        RTCRtpCodecParameters(
            mimeType="audio/" + name,
            clockRate=rate,
            channels=ch,
            payloadType=pt,
            parameters=params,
            rtcpFeedback=[RTCRtcpFeedback(type="transport-cc")] if pt == 111 else [],
        )
        for pt, name, rate, ch, params in specs
    ]
    codecs.HEADER_EXTENSIONS["audio"][:] = [
        RTCRtpHeaderExtensionParameters(id=n, uri=u) for n, u in EXTENSIONS
    ]
    codecs.CODECS["video"][:] = [
        RTCRtpCodecParameters(
            mimeType="video/H264",
            clockRate=90000,
            payloadType=127,
            parameters={},
            rtcpFeedback=[
                RTCRtcpFeedback(type="nack"),
                RTCRtcpFeedback(type="nack", parameter="pli"),
                RTCRtcpFeedback(type="goog-remb"),
            ],
        )
    ]
    original = sender.get_encoder

    def get_encoder(codec):
        if codec.mimeType.lower() == "audio/aac":
            return AacEncoder(framing, bitrate)
        return original(codec)

    sender.get_encoder = get_encoder


def shape_offer(offer):
    lines = []
    for line in offer.sdp.splitlines():
        if line.startswith(("a=fingerprint:sha-384 ", "a=fingerprint:sha-512 ")):
            continue
        if line == "a=max-message-size:65536":
            line = "a=max-message-size:262144"
        if line.startswith("a=rtpmap:") and line.endswith("/1"):
            line = line[:-2]
        if line.startswith("a=msid-semantic:"):
            line = "a=msid-semantic:WMS KvsLocalMediaStream"
        lines.append(line)
    if "a=extmap-allow-mixed" not in lines:
        lines.insert(lines.index("a=group:BUNDLE 0 1 2") + 1, "a=extmap-allow-mixed")
    return RTCSessionDescription(sdp="\r\n".join(lines) + "\r\n", type=offer.type)


def answer_facts(sdp):
    from aiortc.sdp import SessionDescription

    audio = next(m for m in SessionDescription.parse(sdp).media if m.kind == "audio")
    assert audio.fmt == [96], "NATIVE_ANSWER_PT_NOT_96"
    assert (
        len(audio.rtp.codecs) == 1
        and audio.rtp.codecs[0].mimeType.lower() == "audio/aac"
    )
    c = audio.rtp.codecs[0]
    assert c.clockRate == 16000 and c.channels == 1 and not c.parameters
    return {
        "selected_pts": audio.fmt,
        "direction": audio.direction,
        "codec": "AAC/16000",
        "extmaps": [{"id": e.id, "uri": e.uri} for e in audio.rtp.headerExtensions],
        "mid": audio.rtp.muxId,
        "rtcp_mux": audio.rtcp_mux,
        "ice_present": bool(audio.ice.usernameFragment and audio.ice.password),
        "dtls_present": bool(audio.dtls and audio.dtls.fingerprints),
        "aac_fmtp": False,
    }
