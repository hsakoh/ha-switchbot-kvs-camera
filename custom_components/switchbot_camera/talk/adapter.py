"""AWS signaling transport; supplied temporary credentials remain in memory."""

import asyncio
import json
import time
from urllib.parse import urlsplit

import aiohttp
import candidate
from aiortc import RTCIceServer
from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.credentials import Credentials


class BoundaryFailure(Exception):
    """Fixed boundary failure code."""


class NativeTransport:
    """Own AWS clients from creation; HTTP session is owned by run_once.

    Candidate owns returned WSS and peer. Transport also retains WSS immediately
    after handshake so cancellation during handoff cannot orphan the socket.
    SDK calls run off-loop with finite socket timeouts and exactly one attempt.
    """

    def __init__(self, session, aws_client_factory, state):
        self.session = session
        self.aws_client_factory = aws_client_factory
        self.state = state
        self.clients = []
        self.pending = set()
        self.ws = None

    async def post_json(self, url, *, headers, body):
        try:
            async with self.session.post(
                url,
                headers=headers,
                json=body,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as response:
                if response.status != 200:
                    raise BoundaryFailure("NATIVE_HTTP_REJECTED")
                raw = bytearray()
                while True:
                    chunk = await response.content.read(
                        candidate.MAX_FRAME_CHARS + 1 - len(raw)
                    )
                    if not chunk:
                        break
                    raw.extend(chunk)
                    if len(raw) > candidate.MAX_FRAME_CHARS:
                        raise BoundaryFailure("NATIVE_HTTP_TOO_LARGE")
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise BoundaryFailure("NATIVE_HTTP_SCHEMA")
                return value
        except BoundaryFailure:
            raise
        except Exception:
            raise BoundaryFailure("NATIVE_HTTP_FAILURE") from None

    async def aws_call(self, client, operation, **kwargs):
        task = asyncio.create_task(
            asyncio.to_thread(getattr(client, operation), **kwargs)
        )
        self.pending.add(task)
        try:
            # Shield prevents timeout cancellation from losing the worker handle.
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise BoundaryFailure("AWS_OPERATION_FAILURE") from None
        finally:
            if task.done():
                self.pending.discard(task)

    async def open_wss(self, credentials, metadata, client_id):
        try:
            if credentials["expiration"] <= int(time.time() * 1000):
                raise BoundaryFailure("NATIVE_CREDENTIAL_EXPIRED")
            region, channel = metadata["awsRegion"], metadata["channelARN"]
            kwargs = dict(
                region_name=region,
                aws_access_key_id=credentials["accessKeyId"],
                aws_secret_access_key=credentials["secretAccessKey"],
                aws_session_token=credentials["sessionToken"],
                config=Config(
                    retries={"total_max_attempts": 1}, connect_timeout=2, read_timeout=3
                ),
            )
            client = self.aws_client_factory("kinesisvideo", **kwargs)
            self.clients.append(client)
            result = await self.aws_call(
                client,
                "get_signaling_channel_endpoint",
                ChannelARN=channel,
                SingleMasterChannelEndpointConfiguration={
                    "Protocols": ["WSS", "HTTPS"],
                    "Role": "VIEWER",
                },
            )
            endpoints = {
                item["Protocol"]: item["ResourceEndpoint"]
                for item in result["ResourceEndpointList"]
            }
            for protocol, scheme in (("WSS", "wss"), ("HTTPS", "https")):
                parts = urlsplit(endpoints[protocol])
                if (
                    parts.scheme != scheme
                    or not parts.hostname
                    or not parts.hostname.endswith(
                        ".kinesisvideo." + region + ".amazonaws.com"
                    )
                    or parts.username
                    or parts.password
                    or parts.query
                    or parts.fragment
                    or parts.port not in (None, 443)
                    or parts.path not in ("", "/")
                ):
                    raise BoundaryFailure("AWS_ENDPOINT_INVALID")
            signal = self.aws_client_factory(
                "kinesis-video-signaling", endpoint_url=endpoints["HTTPS"], **kwargs
            )
            self.clients.append(signal)
            ice = await self.aws_call(
                signal, "get_ice_server_config", ChannelARN=channel, ClientId="VIEWER"
            )
            servers = [
                RTCIceServer(urls=f"stun:stun.kinesisvideo.{region}.amazonaws.com:443")
            ]
            for item in ice["IceServerList"]:
                servers.append(
                    RTCIceServer(
                        urls=item["Uris"],
                        username=item["Username"],
                        credential=item["Password"],
                    )
                )
            request = AWSRequest(
                method="GET",
                url=endpoints["WSS"],
                params={"X-Amz-ChannelARN": channel, "X-Amz-ClientId": client_id},
            )
            SigV4QueryAuth(
                Credentials(
                    credentials["accessKeyId"],
                    credentials["secretAccessKey"],
                    credentials["sessionToken"],
                ),
                "kinesisvideo",
                region,
                299,
            ).add_auth(request)
            self.state["wss_attempts"] += 1
            # No native auth/header dict is forwarded to AWS.
            self.ws = await self.session.ws_connect(
                request.prepare().url,
                timeout=8,
                autoclose=True,
                max_msg_size=candidate.MAX_FRAME_CHARS,
            )
            return self.ws, servers
        except BoundaryFailure:
            raise
        except Exception:
            raise BoundaryFailure("AWS_WSS_FAILURE") from None

    async def close(self):
        cleanup = self.state.setdefault("cleanup", {})
        # Do not close a client underneath a still-running SDK request.
        if self.pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self.pending, return_exceptions=True), 6
                )
            except Exception:
                cleanup["aws_pending_status"] = "FAILED"
        if self.ws is not None and not self.ws.closed:
            try:
                await asyncio.wait_for(self.ws.close(), 2)
                cleanup["wss_closed"] = self.ws.closed
            except Exception:
                cleanup["wss_status"] = "FAILED"
        cleanup["aws_clients_closed"] = 0
        cleanup["aws_status"] = "SUCCESS"
        for client in reversed(self.clients):
            try:
                await asyncio.wait_for(asyncio.to_thread(client.close), 2)
                cleanup["aws_clients_closed"] += 1
            except Exception:
                cleanup["aws_status"] = "FAILED"
