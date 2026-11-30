"""Owned aiortc 1.15 legacy-KVS adapter, not a fabricated remote DCEP ACK.

KVS C v1.12 Sctp.c handleDcepPacket opens channels without sending ACK.
Only authenticated SCTP delivery of this exact reliable OPEN permits the local
compatibility state. All actual DATA, SACK, congestion and retries stay aiortc.
"""

import asyncio
import importlib.metadata
import json
import struct
import time

from aiortc.rtcsctptransport import (
    DATA_CHANNEL_ACK,
    DATA_CHANNEL_OPEN,
    WEBRTC_DCEP,
    WEBRTC_STRING,
    DataChunk,
    uint32_gt,
    uint32_gte,
)


def attach(sctp, channel, state, started, owner_active):
    proof = state["legacy_dcep"] = {
        "legacy_assumed_open": False,
        "remote_DCEP_ACK": False,
        "control_delivery": {"on": False, "off": False},
        "application_ack": "NOT_OBSERVED",
        "events": [],
    }
    # Refuse before reading or replacing any private SCTP interface.
    try:
        supported = importlib.metadata.version("aiortc") == "1.15.0"
    except importlib.metadata.PackageNotFoundError:
        supported = False
    if not supported:
        proof["error_enum"] = "LEGACY_UNSUPPORTED_AIORTC_VERSION"
        raise ValueError("LEGACY_UNSUPPORTED_AIORTC_VERSION")
    # Explicitly scoped to the existing reliable ordered in-band channel.
    if (
        channel.negotiated
        or not channel.ordered
        or channel.maxRetransmits is not None
        or channel.maxPacketLifeTime is not None
        or channel.id is not None
    ):
        raise ValueError("LEGACY_REQUIRES_RELIABLE_INBAND_CHANNEL")
    label, protocol = channel.label.encode(), channel.protocol.encode()
    expected = (
        struct.pack("!BBHLHH", DATA_CHANNEL_OPEN, 0, 0, 0, len(label), len(protocol))
        + label
        + protocol
    )
    generation = 0
    association = None
    pending = {}
    highest_sent = None
    invalid = False
    sctp._legacy_off_delivered = asyncio.Event()
    sctp._legacy_on_delivered = asyncio.Event()

    def event(event_name, **fields):
        if len(proof["events"]) < 32:
            proof["events"].append(
                dict(
                    event=event_name,
                    association_generation=generation,
                    elapsed_seconds=round(time.monotonic() - started, 6),
                    **fields,
                )
            )

    def current():
        return (generation, sctp._local_verification_tag, sctp._remote_verification_tag)

    def usable():
        return (
            not invalid
            and association == current()
            and sctp._association_state == sctp.State.ESTABLISHED
            and sctp.transport.state == "connected"
            and channel.readyState in ("connecting", "open")
            and sctp._data_channels.get(channel.id) is channel
        )

    transition = sctp._set_state

    def set_state(value):
        nonlocal generation, association, highest_sent, invalid
        if value == sctp.State.ESTABLISHED and sctp._association_state != value:
            generation += 1
            association = (
                generation,
                sctp._local_verification_tag,
                sctp._remote_verification_tag,
            )
            pending.clear()
            highest_sent = None
            invalid = generation != 1  # This adapter never reuses an association.
            event("ASSOCIATION_ESTABLISHED")
        elif value != sctp.State.ESTABLISHED:
            pending.clear()
            association = None
        transition(value)

    sctp._set_state = set_state

    send = sctp._send_chunk

    async def send_chunk(chunk):
        nonlocal highest_sent
        if isinstance(chunk, DataChunk) and usable():
            if highest_sent is None or uint32_gt(chunk.tsn, highest_sent):
                highest_sent = chunk.tsn
            if chunk.stream_id == channel.id and chunk.flags & 3 == 3:
                kind = None
                if chunk.protocol == WEBRTC_DCEP and chunk.user_data == expected:
                    kind = "open"
                elif chunk.protocol == WEBRTC_STRING:
                    try:
                        body = json.loads(chunk.user_data)
                    except (ValueError, UnicodeDecodeError):
                        body = None
                    if (
                        isinstance(body, dict)
                        and body.get("type") == "audioTrack"
                        and type(body.get("app")) is bool
                    ):
                        kind = "on" if body["app"] else "off"
                if kind is not None and chunk.tsn not in pending:
                    pending[chunk.tsn] = (association, chunk.stream_id, kind)
                    event(
                        "DATA_SENT", tsn=chunk.tsn, stream_id=chunk.stream_id, kind=kind
                    )
        await send(chunk)

    sctp._send_chunk = send_chunk

    receive_sack = sctp._receive_sack_chunk

    async def sack(chunk):
        # Called by aiortc only after DTLS authentication, packet parsing and
        # association verification-tag validation. Never inject an inbound chunk.
        candidates = []
        if (
            usable()
            and highest_sent is not None
            and not uint32_gt(chunk.cumulative_tsn, highest_sent)
        ):
            if uint32_gte(chunk.cumulative_tsn, sctp._last_sacked_tsn):
                for tsn, (identity, stream_id, kind) in list(pending.items()):
                    if identity != association or stream_id != channel.id:
                        continue
                    offset = (tsn - chunk.cumulative_tsn) & 0xFFFFFFFF
                    ack_kind = (
                        "cumulative"
                        if uint32_gte(chunk.cumulative_tsn, tsn)
                        else (
                            "gap"
                            if any(
                                0 < lo <= offset <= hi <= 65535 for lo, hi in chunk.gaps
                            )
                            else None
                        )
                    )
                    if ack_kind:
                        candidates.append((tsn, stream_id, kind, ack_kind))
        await receive_sack(chunk)  # Preserve all reliability and flow-control effects.
        if not usable():
            return
        for tsn, stream_id, kind, ack_kind in candidates:
            if tsn not in pending:
                continue
            pending.pop(tsn)
            delivery = dict(
                tsn=tsn,
                stream_id=stream_id,
                ack_kind=ack_kind,
                cumulative_tsn=chunk.cumulative_tsn,
                gap_blocks=[list(x) for x in chunk.gaps],
                association_generation=generation,
            )
            event(
                "SACK_DELIVERY",
                kind=kind,
                **{k: v for k, v in delivery.items() if k != "association_generation"},
            )
            if kind == "open":
                proof["open_delivery"] = delivery
                if (
                    channel.readyState == "connecting"
                    and owner_active()
                    and not proof["remote_DCEP_ACK"]
                ):
                    proof["legacy_assumed_open"] = True
                    channel._setReadyState("open")
            else:
                proof["control_delivery"][kind] = True
                if kind == "off":
                    sctp._legacy_off_delivered.set()
                elif kind == "on":
                    sctp._legacy_on_delivered.set()

    sctp._receive_sack_chunk = sack

    receive_channel = sctp._data_channel_receive

    async def data_channel_receive(stream_id, pp_id, data):
        if (
            stream_id == channel.id
            and pp_id == WEBRTC_DCEP
            and data == bytes([DATA_CHANNEL_ACK])
            and usable()
        ):
            proof["remote_DCEP_ACK"] = True
            event("REAL_DCEP_ACK", stream_id=stream_id)
        await receive_channel(stream_id, pp_id, data)

    sctp._data_channel_receive = data_channel_receive
