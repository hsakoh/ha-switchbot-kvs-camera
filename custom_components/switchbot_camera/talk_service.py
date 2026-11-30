"""HA service boundary for the isolated TALK process."""

import asyncio
import contextlib
import json
import logging
import os
import sys
from pathlib import Path

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .talk.model import (
    SERVICE_SCHEMA,
    failure_diagnostics,
    public_diagnostics,
    read_media,
    result_from_state,
)

EVENT = "switchbot_camera_talk_result"
OPTION = "talk_venv_path"
LOGGER = logging.getLogger(__name__)


def worker_python(venv):
    """HA's own interpreter by default; an explicit venv path overrides it.

    aiortc comes from the manifest requirements, av from HA's own pin. The worker
    still runs in a separate process: it patches aiortc internals and codec
    tables process-wide, and a native crash must not take HA down.
    """
    if not venv:
        return sys.executable
    if not Path(venv).is_absolute():
        raise HomeAssistantError("Configure an absolute TALK virtual environment path")
    return str(Path(venv) / "bin" / "python")


class TalkService:
    """One active, nonqueued invocation per physical camera."""

    def __init__(self, hass):
        self.hass = hass
        self.cameras = {}
        self.locks = {}
        self.tasks = {}

    async def remove(self, camera):
        self.cameras.pop(camera.entity_id, None)
        task = self.tasks.get(camera.device.device_mac)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def resolve(self, data):
        entities = data.get("entity_id", [])
        devices = data.get("device_id", [])
        entities = [entities] if isinstance(entities, str) else entities
        devices = [devices] if isinstance(devices, str) else devices
        registry = er.async_get(self.hass)
        matches = []
        for entity_id, camera in self.cameras.items():
            entry = registry.async_get(entity_id)
            if entity_id in entities or (
                entry is not None and entry.device_id in devices
            ):
                matches.append(camera)
        if len(matches) != 1 or len(entities) + len(devices) != 1:
            raise HomeAssistantError(
                "Target exactly one SwitchBot camera entity or device"
            )
        return matches[0]

    async def handle(self, call):
        camera = self.resolve(call.data)
        if call.context.user_id is not None:
            user = await self.hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.permissions.check_entity(
                camera.entity_id, POLICY_CONTROL
            ):
                raise HomeAssistantError("Not authorized to control this camera")
        key = camera.device.device_mac
        lock = self.locks.setdefault(key, asyncio.Lock())
        result = result_from_state({}, failed=True)
        result["entity_id"] = camera.entity_id
        if lock.locked():
            result["error"] = "CAMERA_BUSY"
            self.hass.bus.async_fire(EVENT, result, context=call.context)
            return result
        async with lock:
            self.tasks[key] = asyncio.current_task()
            try:
                result.update(await self.invoke(camera, call.data))
            except asyncio.CancelledError:
                result["error"] = "CANCELLED"
                raise
            except Exception as exc:
                result["error"] = "TALK_FAILED"
                result.update(failure_diagnostics(exc, "TALK_SERVICE"))
            finally:
                self.tasks.pop(key, None)
                if result.get("outcome") == "FAILED":
                    safe = public_diagnostics(result)
                    LOGGER.warning(
                        "TALK failed: %s %s: %s",
                        safe.get("error_code", "TALK_SERVICE"),
                        safe.get("error_type", "Exception"),
                        safe.get("error_message", "worker operation failed"),
                    )
                self.hass.bus.async_fire(EVENT, result, context=call.context)
        return result

    def media_admitted(self, path):
        """HA's own boundary: the config directory or allowlist_external_dirs."""
        config_dir = Path(self.hass.config.config_dir).resolve()
        return path.is_relative_to(config_dir) or self.hass.config.is_allowed_path(
            str(path)
        )

    async def invoke(self, camera, data):
        entry = camera.coordinator.config_entry
        python = worker_python(entry.options.get(OPTION, ""))
        payload = {
            k: data[k]
            for k in ("use_two_way", "tone", "hz", "level", "length", "duration")
            if k in data
        }
        if "media_file" in data:
            payload["media"] = await self.hass.async_add_executor_job(
                read_media,
                self.hass.config.config_dir,
                data["media_file"],
                self.media_admitted,
            )
        # Existing authenticated HA client owns token refresh and identity. No login.
        payload.update(
            await camera.coordinator.api_client.get_talk_session(camera.device)
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}
            and not k.startswith("AWS_")
        }
        proc = await asyncio.create_subprocess_exec(
            python,
            "-E",
            "-s",
            str(Path(__file__).parent / "talk" / "worker.py"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            limit=16384,
        )
        try:
            stdout, _ = await proc.communicate(json.dumps(payload).encode())
            if proc.returncode != 0 or len(stdout) > 16384:
                raise HomeAssistantError("TALK helper failed")
            response = json.loads(stdout)
            # Only fixed public diagnostics may cross back into HA/events.
            if (
                response.get("outcome") not in {"VALID", "STALLED", "FAILED"}
                or any(
                    type(response.get(k)) is not bool
                    for k in ("audio_sent", "on_sack", "off_sack")
                )
                or not isinstance(response.get("ack"), list)
                or len(response["ack"]) > 32
                or any(type(x) is not int for x in response["ack"])
            ):
                raise HomeAssistantError("Invalid TALK helper result")
            return (
                {
                    k: response[k]
                    for k in ("audio_sent", "on_sack", "off_sack", "ack", "outcome")
                }
                | {"acoustic": "UNKNOWN"}
                | public_diagnostics(response)
            )
        finally:
            if proc.returncode is None:
                proc.terminate()  # Worker handles SIGTERM: local OFF, real OFF-SACK wait.
                try:
                    await asyncio.wait_for(proc.wait(), 15)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()


def async_register(hass):
    """Install once for all config entries; entity lifecycle controls availability."""
    state = hass.data.setdefault(DOMAIN, {})
    if "talk_service" not in state:
        state["talk_service"] = service = TalkService(hass)
        hass.services.async_register(
            DOMAIN,
            "talk",
            service.handle,
            schema=SERVICE_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    return state["talk_service"]
