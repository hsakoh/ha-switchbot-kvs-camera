"""Bounded payload-free instrumentation for this owned SCTP/DTLS transport."""

import time

from aiortc.rtcsctptransport import InitChunk, parse_packet


def attach(pc, state, started):
    sctp = pc.sctp
    dtls = sctp.transport
    records = state.setdefault("sctp_trace", [])

    def event(kind, **fields):
        if len(records) < 256:
            records.append(
                dict(
                    event=kind,
                    elapsed_seconds=round(time.monotonic() - started, 6),
                    association=sctp._association_state.name,
                    ice_role=dtls.transport.role,
                    dtls=dtls.state,
                    is_server=sctp.is_server,
                    **fields,
                )
            )

    send = sctp._send_chunk

    async def send_chunk(chunk):
        event("SEND_CHUNK", chunk=type(chunk).__name__)
        await send(chunk)

    sctp._send_chunk = send_chunk
    receive = sctp._handle_data

    async def receive_data(data):
        try:
            source, target, tag, chunks = parse_packet(data)
            expected = (
                0
                if any(isinstance(c, InitChunk) for c in chunks)
                else sctp._local_verification_tag
            )
            event(
                "RECEIVE_PACKET",
                chunks=[type(c).__name__ for c in chunks],
                source_port=source,
                target_port=target,
                verification_tag_valid=tag == expected,
            )
        except ValueError:
            event("RECEIVE_INVALID_PACKET", length=len(data))
        await receive(data)

    sctp._handle_data = receive_data
    transition = sctp._set_state

    def set_state(value):
        event("ASSOCIATION_STATE", next_state=value.name)
        transition(value)

    sctp._set_state = set_state
    expire = sctp._t1_expired

    def expired():
        event("T1_EXPIRED", failures=sctp._t1_failures, rto=sctp._rto)
        expire()

    sctp._t1_expired = expired
    # A narrow logger hook captures aiortc's explicit peer shutdown branch only.
    debug = dtls._RTCDtlsTransport__log_debug

    def dtls_debug(message, *args):
        if message == "- DTLS shutdown by remote party":
            event("REMOTE_DTLS_CLOSE_NOTIFY")
        debug(message, *args)

    dtls._RTCDtlsTransport__log_debug = dtls_debug
    event("ATTACHED")
