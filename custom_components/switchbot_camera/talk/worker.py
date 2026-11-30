"""One bounded TALK worker. JSON stdin/stdout only; never log credentials."""

import array
import asyncio
import base64
import contextlib
import io
import json
import math
import signal
import sys
from fractions import Fraction

from model import (
    DEFAULT_TONE_HZ,
    DEFAULT_TONE_LENGTH,
    DEFAULT_TONE_LEVEL,
    SERVICE_SCHEMA,
    failure_diagnostics,
    result_from_state,
)

RATE = 48000
SAMPLES = 960  # 20 ms frame at 48 kHz.
# Session cutoff beyond the audio: readiness (<=60 s), ON SACK gate and OFF wait.
# Host-side cutoffs (SESSION_CUTOFF, TX_CUTOFF) bound the run; no wall-clock guard
# is scaled to the audio length, so long media is not truncated by an outer timer.
SESSION_OVERHEAD_SECONDS = 120


def decode_media(raw, seconds=None):
    """Decode any container/codec PyAV can read to s16 mono 48 kHz PCM bytes.

    Only the isolated TALK venv decodes; HA never imports PyAV. `seconds` clips
    the decoded audio; omitted means the whole file.
    """
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    out = bytearray()

    def take(frames):
        for frame in frames:
            out.extend(bytes(frame.planes[0])[: frame.samples * 2])

    with av.open(io.BytesIO(raw)) as container:
        streams = container.streams.audio
        if not streams:
            raise ValueError("MEDIA_HAS_NO_AUDIO")
        for frame in container.decode(streams[0]):
            take(resampler.resample(frame))
    take(resampler.resample(None))
    if seconds is not None:
        del out[math.ceil(seconds * RATE) * 2 :]
    if not out:
        raise ValueError("MEDIA_HAS_NO_AUDIO")
    return bytes(out)


def tone_pcm(hz, level, seconds):
    """Pure sine at `hz`, amplitude = level * full scale, 20 ms edge ramps."""
    samples = math.ceil(seconds * RATE)
    amplitude = 32767 * level
    ramp = SAMPLES
    tone = array.array(
        "h",
        (
            round(
                amplitude
                * min(1.0, i / ramp, (samples - i) / ramp)
                * math.sin(2 * math.pi * hz * i / RATE)
            )
            for i in range(samples)
        ),
    )
    return tone.tobytes()


def pcm_source(request):
    from av import AudioFrame
    from host_tx import PCMSource

    if "media" in request:
        raw = decode_media(
            base64.b64decode(request["media"], validate=True), request.get("duration")
        )
    else:
        raw = tone_pcm(
            request.get("hz", DEFAULT_TONE_HZ),
            request.get("level", DEFAULT_TONE_LEVEL),
            request.get("length", DEFAULT_TONE_LENGTH),
        )
    frames = []
    for offset in range(0, len(raw), SAMPLES * 2):
        frame = AudioFrame(format="s16", layout="mono", samples=SAMPLES)
        frame.sample_rate = RATE
        frame.pts, frame.time_base = offset // 2, Fraction(1, RATE)
        frame.planes[0].update(
            raw[offset : offset + SAMPLES * 2].ljust(SAMPLES * 2, b"\0")
        )
        frames.append(frame)
    return PCMSource(frames)


async def run(request):
    import aiortc

    if aiortc.__version__ != "1.17.0":
        raise ValueError("LEGACY_UNSUPPORTED_AIORTC_VERSION")
    import aiohttp
    import boto3
    from adapter import NativeTransport
    from host_tx import HostSession

    # Validate again at the process boundary; credentials cannot override the contract.
    data = {k: request[k] for k in ("use_two_way",)}
    for key in ("tone", "hz", "level", "length", "duration"):
        if key in request:
            data[key] = request[key]
    if "media" in request:
        data["media_file"] = "inline"
    elif "tone" not in data:
        raise ValueError("TONE_OR_MEDIA_REQUIRED")
    SERVICE_SCHEMA(data)
    source = pcm_source(request)
    # Length comes from decoded audio, so the session scales with what is sent.
    seconds = len(source.payloads) * SAMPLES / RATE
    owner = HostSession(
        request["cid"],
        source,
        tx_seconds=seconds,
        session_seconds=seconds + SESSION_OVERHEAD_SECONDS,
        audio_codec="aac-native",
        aac_framing="raw",
        aac_bitrate=10000,
        pcm_after_on_sack=True,
        post_on_delay=0.3,
        intercom_mode="two-way" if request["use_two_way"] else "half-duplex",
    )
    required = len(source.payloads)
    failed = False
    diagnostics = {}
    transport = None
    original_close = owner.close

    async def close_with_stats():
        if owner.sender is not None:
            try:
                stats = await owner.sender.getStats()
                for value in stats.values():
                    if value.type == "outbound-rtp" and value.kind == "audio":
                        owner.state["outbound_audio_rtp_packets"] = max(
                            owner.state.get("outbound_audio_rtp_packets", 0),
                            value.packetsSent,
                        )
            except Exception:
                pass
        await original_close()

    owner.close = close_with_stats
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=8), trust_env=False
        ) as http:
            transport = NativeTransport(http, boto3.client, {"wss_attempts": 0})
            try:
                ws, servers = await transport.open_wss(
                    request["credentials"], request["metadata"], request["cid"]
                )
                await owner.start(ws, servers, ready_seconds=60)
                owner.on()
                await owner.closed_event.wait()
            finally:
                owner.off()
                await owner.close()
                await transport.close()
    except asyncio.CancelledError as exc:
        failed = True
        diagnostics = failure_diagnostics(exc, "WORKER_SESSION")
    except Exception as exc:
        failed = True
        diagnostics = failure_diagnostics(exc, "WORKER_SESSION")
    finally:
        owner.off()
        await owner.close()
        if transport is not None:
            await transport.close()
    return (
        result_from_state(owner.state, source.frames_emitted, required, failed=failed)
        | diagnostics
    )


async def interruptible(request):
    task = asyncio.create_task(run(request))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, task.cancel)
    return await task


def main():
    result = result_from_state({}, failed=True)
    try:
        # The whole request arrives on stdin; the parent owns its size.
        request = json.loads(sys.stdin.buffer.read())
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            result = asyncio.run(interruptible(request))
    except Exception as exc:
        result.update(failure_diagnostics(exc, "WORKER_STARTUP"))
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
