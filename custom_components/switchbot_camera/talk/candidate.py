"""Bounded KVS signaling and answer compatibility; no discovery or credential loader."""

import asyncio
import base64
import json
import re
import time
from collections import deque

from aiortc import (
    RTCSessionDescription,
)
from aiortc.sdp import candidate_from_sdp


class Stop(Exception):
    pass


def audio_summary(sdp):
    # Only allowlisted audio media facts; no m-line port, transport addresses or IDs.
    out = []
    current = None
    for line in sdp.replace("\r", "").split("\n"):
        if line.startswith("m="):
            current = None
            parts = line.split()
            if len(parts) >= 4 and parts[0] == "m=audio":
                current = {
                    "rejected": parts[1] == "0",
                    "payload_types": [
                        int(x)
                        for x in parts[3:]
                        if x.isascii() and x.isdigit() and len(x) <= 3 and int(x) <= 127
                    ],
                    "direction": "sendrecv",
                    "rtpmap": [],
                    "fmtp": [],
                }
                out.append(current)
        elif current is not None:
            if line in ("a=recvonly", "a=sendonly", "a=sendrecv", "a=inactive"):
                current["direction"] = line[2:]
            elif re.fullmatch(
                r"a=rtpmap:\d{1,3} (?:opus/48000/2|PCMU/8000|PCMA/8000|G722/8000)", line
            ):
                current["rtpmap"].append(line[2:])
            # Omit all fmtp: untrusted parameter text is not a codec fact.
    return out


def structural_summary(sdp):
    """Secret-free negotiation fixture; never retain endpoints or opaque IDs."""
    media, current = [], None
    codec_names = {
        "opus",
        "MPEG4-GENERIC",
        "PCMU",
        "PCMA",
        "G722",
        "VP8",
        "VP9",
        "H264",
        "rtx",
        "red",
        "ulpfec",
    }
    for line in sdp.replace("\r", "").split("\n"):
        if line.startswith("m="):
            fields = line[2:].split()
            current = {
                "kind": fields[0]
                if fields[0] in ("audio", "video", "application")
                else "OTHER",
                "rejected": len(fields) > 1 and fields[1] == "0",
                "payload_types": [
                    int(x)
                    for x in fields[3:]
                    if x.isascii() and x.isdigit() and len(x) <= 3 and int(x) <= 127
                ],
                "direction": "sendrecv",
                "codecs": [],
                "fmtp": [],
                "ice_ufrag_present": False,
                "ice_pwd_present": False,
                "rtcp_mux": False,
                "fingerprint_algorithms": [],
            }
            media.append(current)
        elif current is not None:
            if line in ("a=recvonly", "a=sendonly", "a=sendrecv", "a=inactive"):
                current["direction"] = line[2:]
            elif re.fullmatch(r"a=mid:[0-9]{1,3}", line):
                current["mid"] = line[6:]
            elif line.startswith("a=mid:"):
                current["mid"] = "OPAQUE"
            elif line in ("a=setup:active", "a=setup:passive", "a=setup:actpass"):
                current["dtls_setup"] = line[8:]
            elif line.startswith("a=ice-ufrag:"):
                current["ice_ufrag_present"] = bool(line[12:])
            elif line.startswith("a=ice-pwd:"):
                current["ice_pwd_present"] = bool(line[10:])
            elif line == "a=rtcp-mux":
                current["rtcp_mux"] = True
            elif line.startswith("a=fingerprint:"):
                algorithm = line[14:].split(" ")[0]
                if algorithm in ("sha-256", "sha-384", "sha-512"):
                    current["fingerprint_algorithms"].append(algorithm)
            elif line.startswith("a=rtpmap:"):
                match = re.fullmatch(
                    r"a=rtpmap:(\d{1,3}) ([A-Za-z0-9-]+)/([0-9]{1,6})(?:/([0-9]{1,2}))?",
                    line,
                )
                if match and match[2] in codec_names:
                    current["codecs"].append(
                        {
                            "pt": int(match[1]),
                            "name": match[2],
                            "rate": int(match[3]),
                            "channels": int(match[4] or 1),
                        }
                    )
            elif line.startswith("a=fmtp:"):
                match = re.fullmatch(r"a=fmtp:(\d{1,3}) (.*)", line)
                if match:
                    safe = {}
                    for item in match[2].split(";"):
                        key, _, value = item.strip().partition("=")
                        if key in (
                            "apt",
                            "minptime",
                            "useinbandfec",
                            "stereo",
                            "sprop-stereo",
                            "packetization-mode",
                            "level-asymmetry-allowed",
                            "profile-level-id",
                        ) and re.fullmatch(r"[0-9a-fA-F]{1,8}", value):
                            safe[key] = value
                    current["fmtp"].append({"pt": int(match[1]), "parameters": safe})
    return media


def transport_structure(sdp):
    """Allowlisted transport presence and line boundaries, never SDP values."""
    sections = [[]]
    for line in sdp.splitlines(keepends=True):
        if line.startswith("m="):
            sections.append([])
        sections[-1].append(line)

    def facts(lines):
        text = "".join(lines)
        plain = [line.rstrip("\r\n") for line in lines]
        return {
            "line_count": len(lines),
            "crlf": text.count("\r\n"),
            "bare_lf": text.count("\n") - text.count("\r\n"),
            "bare_cr": text.count("\r") - text.count("\r\n"),
            "ice_ufrag_present": any(
                x.startswith("a=ice-ufrag:") and x[12:] for x in plain
            ),
            "ice_pwd_present": any(
                x.startswith("a=ice-pwd:") and x[10:] for x in plain
            ),
            "fingerprint_present": any(
                x.startswith("a=fingerprint:") and x[14:] for x in plain
            ),
            "setup_present": any(
                x in ("a=setup:active", "a=setup:passive", "a=setup:actpass")
                for x in plain
            ),
            "sctp_port_count": sum(x.startswith("a=sctp-port:") for x in plain),
            "max_message_size_count": sum(
                x.startswith("a=max-message-size:") for x in plain
            ),
            "sctpmap_count": sum(x.startswith("a=sctpmap:") for x in plain),
            "sctp_profile": next(
                (
                    x.split()[2]
                    for x in plain
                    if x.startswith("m=application ")
                    and x.split()[2] in ("DTLS/SCTP", "UDP/DTLS/SCTP")
                ),
                None,
            ),
            "mid_count": sum(x.startswith("a=mid:") for x in plain),
            "candidate_count": sum(x.startswith("a=candidate:") for x in plain),
        }

    # Convert arbitrary MID identifiers to positions; no opaque token is retained.
    mids = [
        [x.rstrip("\r\n")[6:] for x in section if x.startswith("a=mid:")]
        for section in sections[1:]
    ]
    bundles = []
    for line in sections[0]:
        if line.startswith("a=group:BUNDLE "):
            members = line.strip().split()[1:]
            bundles.append(
                {
                    "member_count": len(members),
                    "media_indexes": [
                        next(
                            (i for i, values in enumerate(mids) if token in values),
                            None,
                        )
                        for token in members
                    ],
                    "numeric_mids": [
                        token if re.fullmatch(r"[0-9]{1,3}", token) else "OPAQUE"
                        for token in members
                    ],
                }
            )
    return {
        "session": facts(sections[0]),
        "bundle_groups": bundles,
        "media": [facts(section) for section in sections[1:]],
        "ends_crlf": sdp.endswith("\r\n"),
        "nul_count": sdp.count("\x00"),
    }


def sdp_exception_facts(error):
    # Exact known library predicates only: error text can contain raw SDP.
    predicates = {
        "COMPAT_BUNDLE_NOT_EXPLICIT": "COMPAT_BUNDLE_NOT_EXPLICIT",
        "COMPAT_TARGET_NOT_BUNDLED": "COMPAT_TARGET_NOT_BUNDLED",
        "COMPAT_UNKNOWN_BUNDLE_MEMBER": "COMPAT_UNKNOWN_BUNDLE_MEMBER",
        "COMPAT_MEDIA_MAPPING_UNPROVEN": "COMPAT_MEDIA_MAPPING_UNPROVEN",
        "COMPAT_BUNDLE_TRANSPORT_CONFLICT_OR_ABSENT": "COMPAT_BUNDLE_TRANSPORT_CONFLICT_OR_ABSENT",
        "COMPAT_NO_COMPLETE_BUNDLE_TRANSPORT": "COMPAT_NO_COMPLETE_BUNDLE_TRANSPORT",
        "COMPAT_RTCP_MUX_UNPROVEN": "COMPAT_RTCP_MUX_UNPROVEN",
        "ICE username fragment or password is missing": "ICE_CREDENTIALS_MISSING",
        "DTLS setup attribute must be 'active' or 'passive' for an answer": "DTLS_ROLE_INVALID",
        "RTCP mux is not enabled": "RTCP_MUX_MISSING",
        "Media sections in answer do not match offer": "MEDIA_SECTIONS_MISMATCH",
        "None is not in list": "DIRECTION_MISSING",
    }
    from sdp_compat import REPAIR_CODES, CompatibilityRefused

    repair_code = (
        error.repair_code
        if isinstance(error, CompatibilityRefused) and error.repair_code in REPAIR_CODES
        else "NONE"
    )
    category = (
        repair_code
        if repair_code != "NONE"
        else predicates.get(str(error), "OTHER_SDP_EXCEPTION")
    )

    def safe_identifier(value):
        return value if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value) else "OTHER"

    functions, stack_functions = [], []
    trace = error.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        stack_functions.append(safe_identifier(code.co_name))
        if "/aiortc/" in code.co_filename:
            functions.append(safe_identifier(code.co_name))
        trace = trace.tb_next
    return {
        "sdp_error_category": category,
        "exception_class": safe_identifier(type(error).__name__),
        "repair_code": repair_code,
        "traceback_functions": stack_functions[-24:],
        "aiortc_stack_functions": functions[-24:],
    }


def envelope(sdp, client):
    inner = {"type": "offer", "sdp": sdp, "resolution": 1, "play_type": 0}
    payload = (
        base64.urlsafe_b64encode(json.dumps(inner, separators=(",", ":")).encode())
        .decode()
        .rstrip("=")
    )
    return {
        "action": "SDP_OFFER",
        "recipientClientId": "",
        "senderClientId": client,
        "messagePayload": payload,
    }


MAX_FRAME_CHARS = 524288

MAX_PAYLOAD_BYTES = 262144

MAX_INBOUND_FRAMES_PER_SECOND = 100

MESSAGE_TYPES = (
    "SDP_ANSWER",
    "ICE_CANDIDATE",
    "STATUS_RESPONSE",
    "GO_AWAY",
    "RECONNECT_ICE_SERVER",
)


class ProbeFailure(Stop):
    def __init__(self, diagnostic):
        super().__init__()
        self.diagnostic = diagnostic


def fail(diagnostic, layer, **facts):
    raise ProbeFailure({**diagnostic, "parse_type": layer, **facts}) from None


def json_value_type(value):
    if value is None:
        return "NULL"
    return {
        dict: "OBJECT",
        list: "ARRAY",
        str: "STRING",
        bool: "BOOLEAN",
        int: "NUMBER",
        float: "NUMBER",
    }.get(type(value), "OTHER")


def parse_json(value, layer, diagnostic):
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        fail(
            diagnostic,
            layer,
            json_error_position=exc.pos,
            json_error_line=exc.lineno,
            json_error_column=exc.colno,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        fail(diagnostic, layer)


def decode_payload(value, diagnostic=None):
    diagnostic = {} if diagnostic is None else diagnostic
    if not isinstance(value, str):
        fail(diagnostic, "OUTER_SCHEMA")
    diagnostic["payload_encoded_length"] = len(value)
    if not value or len(value) > 4 * ((MAX_PAYLOAD_BYTES + 2) // 3):
        fail(diagnostic, "BASE64")
    # Both alphabets, padded or unpadded; no mixed alphabet, whitespace,
    # excess padding, non-zero pad bits, or silently discarded characters.
    if not re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", value) or (
        re.search(r"[+/]", value) and re.search(r"[-_]", value)
    ):
        fail(diagnostic, "BASE64")
    body = value.rstrip("=")
    padding = len(value) - len(body)
    if len(body) % 4 == 1 or (
        padding and (len(value) % 4 or padding != -len(body) % 4)
    ):
        fail(diagnostic, "BASE64")
    try:
        raw = base64.b64decode(
            body.translate(str.maketrans("-_", "+/")) + "=" * (-len(body) % 4),
            validate=True,
        )
    except ValueError:
        fail(diagnostic, "BASE64")
    if len(raw) > MAX_PAYLOAD_BYTES or base64.b64encode(raw).decode().rstrip(
        "="
    ) != body.translate(str.maketrans("-_", "+/")):
        fail(diagnostic, "BASE64")
    diagnostic["payload_decoded_length"] = len(raw)
    return parse_json(raw, "INNER_JSON", diagnostic)


def parse_frame(ws_type, value):
    """Pure boundary: raw data stays in memory; diagnostics are enums/numbers."""
    name = getattr(ws_type, "name", "OTHER")
    name = (
        name
        if name
        in ("TEXT", "BINARY", "PING", "PONG", "CLOSE", "CLOSING", "CLOSED", "ERROR")
        else "OTHER"
    )
    diagnostic = {"ws_type": name}
    if name != "TEXT" or not isinstance(value, str):
        fail(
            diagnostic,
            "TRANSPORT",
            status_enum="CLOSED"
            if name in ("CLOSE", "CLOSING", "CLOSED")
            else "TRANSPORT_ERROR",
        )
    diagnostic["data_length_chars"] = len(value)
    if len(value) > MAX_FRAME_CHARS:
        fail(diagnostic, "OUTER_SCHEMA")
    # Only JSON whitespace is eligible for the finite empty-frame policy.
    if not value.strip(" \t\r\n"):
        return "EMPTY", None, diagnostic
    data = parse_json(value, "OUTER_JSON", diagnostic)
    diagnostic["json_value_type"] = json_value_type(data)
    if not isinstance(data, dict):
        fail(diagnostic, "OUTER_SCHEMA")
    kind = data.get("messageType")
    kind = kind if isinstance(kind, str) and kind in MESSAGE_TYPES else "OTHER"
    diagnostic["message_type"] = kind
    if kind == "OTHER":
        fail(diagnostic, "OUTER_SCHEMA", status_enum="UNKNOWN")
    if kind in ("GO_AWAY", "RECONNECT_ICE_SERVER"):
        fail(
            diagnostic,
            "OUTER_SCHEMA",
            status_enum="GO_AWAY" if kind == "GO_AWAY" else "RECONNECT_REQUIRED",
        )
    if kind == "STATUS_RESPONSE":
        status = data.get("statusResponse")
        if not isinstance(status, dict):
            fail(diagnostic, "OUTER_SCHEMA", status_enum="MALFORMED")
        code = status.get("statusCode")
        status_enum = "ABSENT" if "statusCode" not in status else "MALFORMED"
        if type(code) is int:
            status_enum = (
                "SUCCESS"
                if code == 200
                else "AUTH_FAILURE"
                if code in (401, 403)
                else "THROTTLED"
                if code == 429
                else "SERVICE_FAILURE"
                if 500 <= code <= 599
                else "UNKNOWN"
            )
        diagnostic["status_enum"] = status_enum
        if status_enum != "SUCCESS":
            fail(diagnostic, "OUTER_SCHEMA")
        return kind, None, diagnostic
    payload = decode_payload(data.get("messagePayload"), diagnostic)
    diagnostic["json_value_type"] = json_value_type(payload)
    if not isinstance(payload, dict):
        fail(diagnostic, "INNER_SCHEMA")
    if kind == "SDP_ANSWER":
        if (
            payload.get("type") != "answer"
            or not isinstance(payload.get("sdp"), str)
            or not payload["sdp"].strip()
        ):
            fail(diagnostic, "INNER_SCHEMA")
    else:
        candidate = payload.get("candidate")
        mid, index = payload.get("sdpMid"), payload.get("sdpMLineIndex")
        if (
            not isinstance(candidate, str)
            or (mid is not None and not isinstance(mid, str))
            or (
                index is not None
                and (type(index) is not int or not 0 <= index <= 65535)
            )
        ):
            fail(diagnostic, "INNER_SCHEMA")
        if candidate and mid is None and index is None:
            fail(diagnostic, "INNER_SCHEMA")
    return kind, payload, diagnostic


def audio_section_diagnostic(offer, answer):
    """Allowlisted audio-only evidence; never persist transport or SSRC secrets."""

    def audio_lines(text):
        active = False
        for line in re.split(r"\r\n|\n|\r", text):
            if line.startswith("m="):
                active = line.startswith("m=audio ")
            if not active or not line.startswith(("m=audio ", "a=", "c=", "b=")):
                continue
            if line.lower().startswith(
                (
                    "a=ice-ufrag",
                    "a=ice-pwd",
                    "a=fingerprint",
                    "a=candidate",
                    "a=ssrc",
                    "a=msid",
                )
            ):
                continue
            yield line

    def fact(line):
        item = {"repr": json.dumps(line, ensure_ascii=True), "length": len(line)}
        if line.startswith(("a=rtpmap:", "a=fmtp:")):
            value = line.partition(" ")[2]
            item["value_first8_hex"] = value.encode("utf-8")[:8].hex()
        return item

    return {
        "audio_section_lines": [fact(line) for line in audio_lines(answer)],
        "offered_audio_pt110_lines": [
            fact(line)
            for line in audio_lines(offer)
            if line.startswith(("a=rtpmap:110 ", "a=fmtp:110 "))
        ],
    }


def record_failure(state, diagnostic):
    state.setdefault("first_error", diagnostic.copy())


async def receive_signaling(ws, pc, state):
    recent = deque()
    async for message in ws:
        now = time.monotonic()
        while recent and now - recent[0] >= 1.0:
            recent.popleft()
        if len(recent) >= MAX_INBOUND_FRAMES_PER_SECOND:
            fail({"ws_type": "OTHER"}, "TRANSPORT", status_enum="RATE_LIMIT")
        recent.append(now)
        kind, payload, diagnostic = parse_frame(message.type, message.data)
        if kind == "EMPTY":
            # AWS JS onMessage ignores unparseable events. Narrow this to JSON
            # whitespace only: it is neither an answer nor a fatal JSON record.
            # Do not reset/extend the finite startup/session deadline on traffic.
            state["empty_frames_skipped"] = state.get("empty_frames_skipped", 0) + 1
            await asyncio.sleep(
                0
            )  # cancellation remains prompt even for buffered frames
            continue
        state["message_counts"][kind] = state["message_counts"].get(kind, 0) + 1
        state["last_frame_diagnostic"] = diagnostic
        if kind == "SDP_ANSWER":
            state["sdp_structure"] = {
                "offer": structural_summary(pc.localDescription.sdp),
                "answer": structural_summary(payload["sdp"]),
                "offer_transport": transport_structure(pc.localDescription.sdp),
                "answer_transport": transport_structure(payload["sdp"]),
            }
            from sdp_compat import normalize_bundled_answer

            try:
                if hasattr(pc, "_aac_native_state"):
                    from aac_native import answer_facts

                    facts = answer_facts(payload["sdp"])
                    if (
                        facts["ice_present"]
                        and facts["dtls_present"]
                        and facts["rtcp_mux"]
                        and facts["mid"] == "1"
                    ):
                        answer = payload["sdp"]
                        compatibility = {
                            "status": "UNCHANGED",
                            "valid_native_answer_untouched": True,
                        }
                        assert answer == payload["sdp"]
                    else:
                        answer, compatibility = normalize_bundled_answer(
                            pc.localDescription.sdp, payload["sdp"]
                        )
                    facts["answer_untouched"] = answer == payload["sdp"]
                    pc._aac_native_state["native_answer"] = facts
                else:
                    answer, compatibility = normalize_bundled_answer(
                        pc.localDescription.sdp, payload["sdp"]
                    )
                state["sdp_structure"]["compatibility"] = compatibility
                state["sdp_structure"]["normalized_answer"] = structural_summary(answer)
                state["sdp_structure"]["normalized_transport"] = transport_structure(
                    answer
                )
                await pc.setRemoteDescription(
                    RTCSessionDescription(sdp=answer, type="answer")
                )
            except Exception as error:
                from sdp_compat import CompatibilityRefused

                evidence = (
                    audio_section_diagnostic(pc.localDescription.sdp, payload["sdp"])
                    if isinstance(error, CompatibilityRefused)
                    else {}
                )
                fail(
                    diagnostic,
                    "SDP_ACCEPTANCE",
                    sdp_acceptance="REJECTED",
                    **sdp_exception_facts(error),
                    **evidence,
                )
            from aiortc.sdp import SessionDescription

            parsed = SessionDescription.parse(answer)
            state["remote_sctp"] = [
                {
                    "legacy": media.profile == "DTLS/SCTP",
                    "port": int(media.fmt[0])
                    if media.profile == "DTLS/SCTP"
                    else media.sctp_port,
                    "max_message_size": media.sctpCapabilities.maxMessageSize
                    if media.sctpCapabilities is not None
                    else None,
                }
                for media in parsed.media
                if media.kind == "application"
            ]
            state["remote_description_accepted"] = True
            state["answer_audio"] = audio_summary(payload["sdp"])
        elif kind == "ICE_CANDIDATE" and payload["candidate"]:
            try:
                candidate = candidate_from_sdp(
                    payload["candidate"].removeprefix("candidate:")
                )
                candidate.sdpMid = payload.get("sdpMid")
                candidate.sdpMLineIndex = payload.get("sdpMLineIndex")
                await pc.addIceCandidate(candidate)
            except Exception:
                fail(diagnostic, "INNER_SCHEMA")
    fail({"ws_type": "CLOSED"}, "TRANSPORT", status_enum="CLOSED")


def parse_native_credentials(data):
    code = data.get("statusCode", data.get("resultCode"))
    if type(code) is not int or code not in (100, 200):
        raise Stop("NATIVE_CREDENTIAL_REJECTED")
    body = data.get("body", data.get("data"))
    if not isinstance(body, dict):
        raise Stop("NATIVE_CREDENTIAL_SCHEMA")
    keys = ("accessKeyId", "secretAccessKey", "sessionToken")
    if not all(isinstance(body.get(key), str) and body[key] for key in keys):
        raise Stop("NATIVE_CREDENTIAL_SCHEMA")
    if type(body.get("expiration")) is not int:
        raise Stop("NATIVE_CREDENTIAL_SCHEMA")
    return {key: body[key] for key in (*keys, "expiration")}
