"""Pure service contract and media admission, independent of HA/RTC."""

import base64
import json
import math
import time
from pathlib import Path

import voluptuous as vol

# Tone defaults. Level 1.0 is full scale: the largest 16-bit amplitude, no
# attenuation. Only these values are the defaults; there is no other ceiling.
DEFAULT_TONE_HZ = 700.0
DEFAULT_TONE_LEVEL = 1.0
DEFAULT_TONE_LENGTH = 4.8
DEFAULT_USE_TWO_WAY = True


def positive_number(value):
    """Refuse nonfinite, boolean and nonpositive numbers instead of clamping them."""
    if isinstance(value, bool):
        raise vol.Invalid("must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as err:
        raise vol.Invalid("must be a number") from err
    if not math.isfinite(number) or number <= 0:
        raise vol.Invalid("must be a finite number greater than zero")
    return number


def tone_hz(value):
    number = positive_number(value)
    if number >= 24000:
        raise vol.Invalid("hz must be below the 48 kHz Nyquist frequency")
    return number


def tone_level(value):
    """Full-scale ratio. Above 1.0 would clip 16-bit samples, so it is refused."""
    number = positive_number(value)
    if number > 1:
        raise vol.Invalid("level must be greater than 0 and at most 1 (full scale)")
    return number


def source_choice(data):
    if ("tone" in data) == ("media_file" in data):
        raise vol.Invalid("Specify exactly one of tone or media_file")
    if "tone" in data and "duration" in data:
        raise vol.Invalid("duration clips media_file; use length for a tone")
    if "media_file" in data and any(k in data for k in ("hz", "level", "length")):
        raise vol.Invalid("hz, level and length apply to tone only")
    return data


SERVICE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("entity_id"): vol.Any(str, [str]),
            vol.Optional("device_id"): vol.Any(str, [str]),
            vol.Optional("tone"): vol.In(["beep"]),
            vol.Optional("hz"): tone_hz,
            vol.Optional("level"): tone_level,
            vol.Optional("length"): positive_number,
            vol.Optional("media_file"): str,
            # Omitted means the whole media file is sent.
            vol.Optional("duration"): positive_number,
            vol.Optional("use_two_way", default=DEFAULT_USE_TWO_WAY): bool,
        }
    ),
    source_choice,
)


def control_text(cid, on, *, intercom_mode="two-way"):
    """Native text DataChannel audioTrack payload, not a binary frame."""
    if (
        not isinstance(cid, str)
        or not cid
        or len(cid) > 256
        or type(on) is not bool
        or intercom_mode not in ("half-duplex", "two-way")
    ):
        raise ValueError("INVALID_CONTROL_INPUT")
    return json.dumps(
        {
            "app": on,
            "device": not on or intercom_mode == "two-way",
            "identifier": cid,
            "timestamp": time.time_ns() // 1_000_000_000,
            "type": "audioTrack",
        },
        separators=(",", ":"),
    )


def read_media(config_dir, filename, is_allowed):
    """Read one regular file that HA admits, returned base64 for the helper.

    Relative names resolve under HA's configuration directory. The path is
    resolved (symlinks included) before `is_allowed` runs, so a link cannot
    lead outside the admitted tree. `is_allowed` is supplied by the caller and
    is HA's own test (configuration directory or allowlist_external_dirs).
    The format and length of the file are not checked here; the isolated
    helper decodes it with PyAV.
    """
    path = Path(filename)
    if not path.is_absolute():
        path = Path(config_dir) / path
    path = path.resolve(strict=True)
    if not path.is_file() or not is_allowed(path):
        raise ValueError("MEDIA_PATH_NOT_ALLOWED")
    return base64.b64encode(path.read_bytes()).decode("ascii")


# Never forward arbitrary exception text: it can contain credentials, URLs or SDP.
ERROR_MESSAGES = {
    "AttributeError": "required runtime attribute missing",
    "ImportError": "required dependency unavailable",
    "ModuleNotFoundError": "required dependency unavailable",
    "ValueError": "invalid worker input or runtime value",
    "MultipleInvalid": "invalid worker input",
    "TimeoutError": "operation timed out",
    "CancelledError": "operation cancelled",
    "BoundaryFailure": "signaling boundary failed",
    "ApiError": "credential request failed",
    "Exception": "worker operation failed",
}
ERROR_CODES = {
    "WORKER_STARTUP",
    "WORKER_SESSION",
    "TALK_SERVICE",
    "AWS_WSS_FAILURE",
    "AWS_OPERATION_FAILURE",
    "AWS_ENDPOINT_INVALID",
    "NATIVE_CREDENTIAL_EXPIRED",
    "NATIVE_HTTP_REJECTED",
    "NATIVE_HTTP_TOO_LARGE",
    "NATIVE_HTTP_SCHEMA",
    "NATIVE_HTTP_FAILURE",
    "TALK_AUTH_MISSING",
    "TALK_METADATA_MISSING",
    "TALK_CREDENTIAL_REJECTED",
    "TALK_CREDENTIAL_TOO_LARGE",
    "TALK_CREDENTIAL_SCHEMA",
}


def failure_diagnostics(exc, code):
    """Bounded public diagnostics; even chained SDK errors never escape verbatim."""
    error_code = code if code in ERROR_CODES else "WORKER_SESSION"
    if type(exc).__name__ in {"BoundaryFailure", "ApiError"}:
        message = str(exc)
        if message in ERROR_CODES:
            error_code = message
    # Boundary wrappers retain __context__ despite `raise ... from None`.
    seen = set()
    while (
        type(exc).__name__ == "BoundaryFailure"
        and exc.__context__ is not None
        and id(exc) not in seen
    ):
        seen.add(id(exc))
        exc = exc.__context__
    name = type(exc).__name__
    name = name if name in ERROR_MESSAGES else "Exception"
    return {
        "error_code": error_code,
        "error_type": name,
        "error_message": ERROR_MESSAGES[name],
    }


def public_diagnostics(response):
    """Validate the subprocess boundary independently before logging or returning."""
    if response.get("error_code") not in ERROR_CODES:
        return {}
    name = response.get("error_type")
    if (
        name not in ERROR_MESSAGES
        or response.get("error_message") != ERROR_MESSAGES[name]
    ):
        return {}
    return {k: response[k] for k in ("error_code", "error_type", "error_message")}


def result_from_state(state, frames_emitted=0, required_frames=1, *, failed=False):
    """Transport-valid is not acoustic verification or decoded camera receipt."""
    delivery = state.get("legacy_dcep", {}).get("control_delivery", {})
    audio_sent = state.get("outbound_audio_rtp_packets", 0) > 0
    on_sack, off_sack = bool(delivery.get("on")), bool(delivery.get("off"))
    records = state.get("media_receipt", {}).get("dc_messages", [])
    replies = [r.get("safe_protocol", {}) for r in records]
    ack = [
        r["ack"]
        for r in replies
        if type(r.get("ack")) is int
        and r.get("identifier") == "MATCH_CURRENT"
        and r.get("type") == "audioTrack"
    ]
    complete = frames_emitted >= required_frames
    valid = audio_sent and on_sack and off_sack and complete and not failed
    return {
        "audio_sent": audio_sent,
        "on_sack": on_sack,
        "off_sack": off_sack,
        "ack": ack,
        "outcome": "VALID" if valid else "FAILED" if failed else "STALLED",
        "acoustic": "UNKNOWN",
    }
