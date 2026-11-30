"""Exercise the actual HA service boundary with minimal HA interface doubles."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "custom_components/switchbot_camera"


@pytest.fixture
def service_module(monkeypatch):
    names = [
        "homeassistant",
        "homeassistant.core",
        "homeassistant.exceptions",
        "homeassistant.helpers",
        "homeassistant.helpers.entity_registry",
        "homeassistant.auth",
        "homeassistant.auth.permissions",
        "homeassistant.auth.permissions.const",
        "test_component",
        "test_component.talk",
    ]
    for name in names:
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["homeassistant.core"].SupportsResponse = SimpleNamespace(
        OPTIONAL="optional"
    )
    sys.modules["homeassistant.exceptions"].HomeAssistantError = RuntimeError
    sys.modules["homeassistant.auth.permissions.const"].POLICY_CONTROL = "control"
    registry = SimpleNamespace(
        async_get=lambda entity_id: SimpleNamespace(device_id="fixture-device")
    )
    sys.modules["homeassistant.helpers.entity_registry"].async_get = lambda hass: (
        registry
    )
    const = ModuleType("test_component.const")
    const.DOMAIN = "switchbot_camera"
    monkeypatch.setitem(sys.modules, "test_component.const", const)
    import model

    monkeypatch.setitem(sys.modules, "test_component.talk.model", model)
    spec = importlib.util.spec_from_file_location(
        "test_component.talk_service", ROOT / "talk_service.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixtures(module):
    events = []
    hass = SimpleNamespace(
        bus=SimpleNamespace(
            async_fire=lambda name, data, **kwargs: events.append((name, dict(data)))
        )
    )
    service = module.TalkService(hass)
    camera = SimpleNamespace(
        entity_id="camera.fixture",
        device=SimpleNamespace(device_mac="fictional-camera"),
    )
    service.cameras[camera.entity_id] = camera
    return service, camera, events


def test_target_resolution(service_module):
    service, camera, _ = fixtures(service_module)
    assert service.resolve({"entity_id": "camera.fixture"}) is camera
    assert service.resolve({"device_id": "fixture-device"}) is camera
    for data in (
        {},
        {"entity_id": "camera.foreign"},
        {"entity_id": ["camera.fixture", "camera.foreign"]},
        {"entity_id": "camera.fixture", "device_id": "fixture-device"},
    ):
        with pytest.raises(RuntimeError):
            service.resolve(data)


def test_service_response_event_and_single_flight(service_module):
    service, _, events = fixtures(service_module)

    async def check():
        entered, finish = asyncio.Event(), asyncio.Event()

        async def invoke(camera, data):
            entered.set()
            await finish.wait()
            return {
                "audio_sent": True,
                "on_sack": True,
                "off_sack": True,
                "ack": [0],
                "outcome": "VALID",
                "acoustic": "UNKNOWN",
            }

        service.invoke = invoke
        call = SimpleNamespace(
            data={"entity_id": "camera.fixture", "duration": 1},
            context=SimpleNamespace(user_id=None),
        )
        first = asyncio.create_task(service.handle(call))
        await entered.wait()
        busy = await service.handle(call)
        assert busy["outcome"] == "FAILED" and busy["error"] == "CAMERA_BUSY"
        finish.set()
        response = await first
        assert response["outcome"] == "VALID"
        assert events[-1] == ("switchbot_camera_talk_result", response)
        assert not service.tasks

    asyncio.run(check())


def test_entity_unload_cancels_and_emits_failure(service_module):
    service, camera, events = fixtures(service_module)

    async def check():
        entered = asyncio.Event()

        async def invoke(camera, data):
            entered.set()
            await asyncio.Event().wait()

        service.invoke = invoke
        call = SimpleNamespace(
            data={"entity_id": "camera.fixture", "duration": 1},
            context=SimpleNamespace(user_id=None),
        )
        task = asyncio.create_task(service.handle(call))
        await entered.wait()
        await service.remove(camera)
        assert task.cancelled() and not service.cameras and not service.tasks
        assert events[-1][1]["error"] == "CANCELLED"

    asyncio.run(check())


def test_worker_real_subprocess_refuses_conflicting_sources():
    import subprocess

    # Tone and media together violate the schema; the helper reports a fixed FAILED.
    proc = subprocess.run(
        [sys.executable, str(ROOT / "talk/worker.py")],
        input=json.dumps({"tone": "beep", "media": "", "use_two_way": True}),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0 and not proc.stderr
    assert json.loads(proc.stdout) == {
        "audio_sent": False,
        "on_sack": False,
        "off_sack": False,
        "ack": [],
        "outcome": "FAILED",
        "acoustic": "UNKNOWN",
        "error_code": "WORKER_STARTUP",
        "error_type": "MultipleInvalid",
        "error_message": "invalid worker input",
    }


def test_worker_defaults_to_ha_interpreter_and_venv_overrides(service_module):
    # No venv: HA's own interpreter (aiortc via manifest, av via HA's pin).
    assert service_module.worker_python("") == sys.executable
    assert service_module.worker_python("/config/talk-venv") == (
        "/config/talk-venv/bin/python"
    )
    with pytest.raises(RuntimeError):
        service_module.worker_python("relative/venv")
