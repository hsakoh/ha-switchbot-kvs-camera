"""Signaling handoff and public diagnostic regression coverage; no WAN traffic."""

import asyncio
import json
import time
from types import SimpleNamespace

from model import failure_diagnostics, public_diagnostics


def test_ice_server_handoff_uses_aiortc_class():
    from adapter import NativeTransport
    from aiortc import RTCIceServer

    async def check():
        class Client:
            def get_signaling_channel_endpoint(self, **kwargs):
                return {
                    "ResourceEndpointList": [
                        {
                            "Protocol": "WSS",
                            "ResourceEndpoint": "wss://fixture.kinesisvideo.us-east-1.amazonaws.com",
                        },
                        {
                            "Protocol": "HTTPS",
                            "ResourceEndpoint": "https://fixture.kinesisvideo.us-east-1.amazonaws.com",
                        },
                    ]
                }

            def get_ice_server_config(self, **kwargs):
                return {
                    "IceServerList": [
                        {
                            "Uris": ["turn:localhost:3478"],
                            "Username": "synthetic-user",
                            "Password": "synthetic-password",
                        }
                    ]
                }

            def close(self):
                pass

        ws = SimpleNamespace(closed=True)

        async def connect(*args, **kwargs):
            return ws

        transport = NativeTransport(
            SimpleNamespace(ws_connect=connect),
            lambda *args, **kwargs: Client(),
            {"wss_attempts": 0},
        )
        try:
            actual, servers = await transport.open_wss(
                {
                    "expiration": int(time.time() * 1000) + 60000,
                    "accessKeyId": "synthetic",
                    "secretAccessKey": "synthetic",
                    "sessionToken": "synthetic",
                },
                {"awsRegion": "us-east-1", "channelARN": "synthetic-channel"},
                "synthetic-client",
            )
            assert actual is ws
            assert len(servers) == 2 and all(
                isinstance(s, RTCIceServer) for s in servers
            )
            assert servers[1].credential == "synthetic-password"
            assert transport.state["wss_attempts"] == 1
        finally:
            await transport.close()

    asyncio.run(check())


def test_wrapped_error_is_bounded_and_redacted():
    from adapter import BoundaryFailure

    try:
        try:
            raise AttributeError(
                "credential=synthetic-secret SDP v=0 https://private.invalid"
            )
        except AttributeError:
            raise BoundaryFailure("AWS_WSS_FAILURE") from None
    except BoundaryFailure as exc:
        result = failure_diagnostics(exc, "WORKER_SESSION")
    assert result == {
        "error_code": "AWS_WSS_FAILURE",
        "error_type": "AttributeError",
        "error_message": "required runtime attribute missing",
    }
    assert public_diagnostics(result) == result
    assert "synthetic-secret" not in json.dumps(result)
    assert public_diagnostics(result | {"error_message": "synthetic-secret"}) == {}
    assert public_diagnostics(result | {"error_type": "synthetic-secret"}) == {}


def test_worker_failure_fixture_has_diagnostics(monkeypatch):
    import adapter
    import worker

    async def fail(*args, **kwargs):
        raise AttributeError("synthetic-secret")

    monkeypatch.setattr(adapter.NativeTransport, "open_wss", fail)
    result = asyncio.run(
        worker.run(
            {
                "tone": "beep",
                "length": 0.04,
                "use_two_way": True,
                "cid": "synthetic-client",
                "credentials": {},
                "metadata": {},
            }
        )
    )
    assert result["outcome"] == "FAILED"
    assert result["error_type"] == "AttributeError"
    assert result["error_code"] == "WORKER_SESSION"
    assert "synthetic-secret" not in json.dumps(result)
