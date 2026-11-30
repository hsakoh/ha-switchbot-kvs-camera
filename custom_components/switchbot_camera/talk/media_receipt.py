"""Owned authenticated-RTCP metadata; observe normal aiortc dispatch unchanged."""

import json
import time

from aiortc.rtp import (
    RTCP_RTPFB_NACK,
    RtcpPacket,
    RtcpRrPacket,
    RtcpRtpfbPacket,
    RtcpSrPacket,
)


def attach(sender, state, started):
    transport = sender.transport
    original = transport._handle_rtcp_data
    evidence = state["media_receipt"] = {
        "instrumented": True,
        "boundary": "owned DTLS transport after SRTCP authentication",
        "received_rr_packets": 0,
        "received_sr_packets": 0,
        "matching_report_blocks": 0,
        "received_matching_nack_packets": 0,
        "nack_requested_sequences": 0,
        "report_blocks": [],
        "post_audio_grace_seconds": 0,
        "grace_pcm_frames_delta": 0,
        "dc_messages": [],
        "decoding": "UNKNOWN",
        "acoustic": "UNKNOWN",
    }

    async def observed(data):
        try:
            packets = RtcpPacket.parse(data)
        except ValueError:
            evidence["parse_errors"] = evidence.get("parse_errors", 0) + 1
        else:
            for packet in packets:
                if isinstance(packet, (RtcpRrPacket, RtcpSrPacket)):
                    key = (
                        "received_rr_packets"
                        if isinstance(packet, RtcpRrPacket)
                        else "received_sr_packets"
                    )
                    evidence[key] += 1
                    for report in packet.reports:
                        if report.ssrc != sender._ssrc:
                            continue
                        evidence["matching_report_blocks"] += 1
                        if len(evidence["report_blocks"]) < 32:
                            evidence["report_blocks"].append(
                                {
                                    "packet_kind": "RR"
                                    if isinstance(packet, RtcpRrPacket)
                                    else "SR",
                                    "sent_audio_ssrc_match": True,
                                    "elapsed_seconds": round(
                                        time.monotonic() - started, 3
                                    ),
                                    "packets_lost": report.packets_lost,
                                    "fraction_lost_256": report.fraction_lost,
                                    "highest_sequence": report.highest_sequence,
                                    "jitter_rtp_units": report.jitter,
                                }
                            )
                elif (
                    isinstance(packet, RtcpRtpfbPacket)
                    and packet.fmt == RTCP_RTPFB_NACK
                    and packet.media_ssrc == sender._ssrc
                ):
                    evidence["received_matching_nack_packets"] += 1
                    evidence["nack_requested_sequences"] += len(packet.lost)
        return await original(data)

    transport._handle_rtcp_data = observed


def safe_dc_response(value, current_cid, elapsed_seconds):
    """Bounded metadata only; never retain raw JSON, unknown names or string values."""
    record = {
        "kind": "TEXT" if isinstance(value, str) else "BINARY",
        "length": len(value),
        "observer_elapsed_seconds": round(elapsed_seconds, 3),
    }
    if not isinstance(value, str) or len(value) > 16384:
        return record

    def unique_object(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = item
        return result

    try:
        parsed = json.loads(value, object_pairs_hook=unique_object)
    except (ValueError, TypeError, RecursionError):
        record["json_kind"] = "NOT_JSON_OR_AMBIGUOUS"
        return record
    record["json_kind"] = type(parsed).__name__
    if not isinstance(parsed, dict):
        return record
    record["object_fields"] = len(parsed)
    record["value_types"] = sorted(type(v).__name__ for v in parsed.values())
    record["contains_ack"] = "ack" in value
    record["ack_field_present"] = "ack" in parsed
    if "ack" in parsed:
        record["ack_field_type"] = type(parsed["ack"]).__name__
    safe = {}
    unknown = {}
    for key, item in parsed.items():
        if key == "type":
            safe["type"] = "audioTrack" if item == "audioTrack" else "OTHER"
        elif key in ("app", "device") and type(item) is bool:
            safe[key] = item
        elif (
            key
            in (
                "ack",
                "code",
                "status",
                "errorCode",
                "error_code",
                "statusCode",
                "result",
            )
            and type(item) is int
            and -(2**31) <= item < 2**31
        ):
            safe[key] = item
        elif key == "identifier" and isinstance(item, str):
            safe["identifier"] = (
                "MATCH_CURRENT" if item == current_cid else "NOT_MATCH_CURRENT"
            )
        elif key == "timestamp" and type(item) is int:
            # Persist only a delta, never an absolute camera timestamp.
            delta = item - int(time.time())
            safe["timestamp_delta_seconds"] = delta if abs(delta) <= 86400 else None
            safe["timestamp_class"] = (
                "NEAR_UNIX_SECONDS" if abs(delta) <= 86400 else "OTHER_INTEGER"
            )
        else:
            kind = type(item).__name__
            unknown[kind] = unknown.get(kind, 0) + 1
    record["safe_protocol"] = safe
    record["unexposed_field_types"] = unknown
    # Field presence only: the pinned native receiver does not establish ack value semantics.
    record["application_ack"] = (
        "ACK_FIELD_OBSERVED" if record["ack_field_present"] else "NOT_OBSERVED"
    )
    return record


def attach_dc(dc, state):
    started = time.monotonic()

    @dc.on("message")
    def message(value):
        records = state["media_receipt"]["dc_messages"]
        if len(records) >= 32:
            state["media_receipt"]["dc_messages_omitted"] = (
                state["media_receipt"].get("dc_messages_omitted", 0) + 1
            )
            return
        record = safe_dc_response(
            value, dc.label.removeprefix("data-channel-of-"), time.monotonic() - started
        )
        record["on_dispatched_at_receive"] = bool(state.get("on_dispatched"))
        record["off_dispatched_at_receive"] = bool(state.get("off_dispatched"))
        records.append(record)
