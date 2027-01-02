"""Signing-server client tests against a local fake HTTP signer."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

import httpx
import pytest

from qsick.signature.protocol.errors import SignerError, SignerUnavailable
from qsick.signature.protocol.signer import SignerClient


def _default_responder(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if path.endswith("/sign/number"):
        return 200, {
            "code": 0,
            "message": "",
            "platform": "Linux",
            "version": "3.2.36-55723",
            "value": {
                "sec_sign": "C0FFEE",
                "sec_token": "",
                "sec_extra": "BEEF",
            },
        }
    if path.endswith("/sign/sec-sign"):
        return 200, {
            "code": 0,
            "message": "",
            "platform": "Linux",
            "version": "3.2.36-55723",
            "value": {
                "sec_sign": "AABBCC",
                "sec_token": "DD",
                "sec_extra": "EE",
            },
        }
    if path in ("/milky", "/onebot"):
        return 200, {
            "platform": "Linux",
            "version": "3.2.36-55723",
            "value": {"sign": "1122", "token": "33", "extra": "44"},
        }
    return 404, {"status": "failed", "retcode": 404, "message": "not found"}


class _Handler(BaseHTTPRequestHandler):
    server: "FakeSignerServer"

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        self.server.requests.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "json": payload,
            }
        )
        status, response = self.server.responder(self.path, payload)
        encoded = json.dumps(response).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *args: Any) -> None:
        return


class FakeSignerServer:
    def __init__(self, responder: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None) -> None:
        self.responder = responder or _default_responder
        self.requests: list[dict[str, Any]] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.requests = self.requests  # type: ignore[attr-defined]
        self.httpd.responder = self.responder  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def __enter__(self) -> "FakeSignerServer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


@pytest.fixture()
def signer_server():
    server = FakeSignerServer()
    try:
        yield server
    finally:
        server.close()


async def test_v1_request_format_and_qskey_auth(signer_server: FakeSignerServer) -> None:
    async with SignerClient(
        "abcdef0123",
        base_url=signer_server.url,
        protocol="Lagrangev1",
        platform="linux",
    ) as client:
        result = await client.sign(
            "wtlogin.login",
            123,
            b"\x01\x02\x03",
            uin=456,
            guid="00" * 16,
            qua="V1_LNX_NQ_3.2.36_55723_GW_B",
        )
    request = signer_server.requests[0]
    assert request["path"] == "/milky"
    body = request["json"]
    assert body["cmd"] == "wtlogin.login"
    assert body["seq"] == 123
    assert body["src"] == "010203"
    assert body["qskey"] == "abcdef0123"
    assert body["platform"] == "Linux"
    assert "command" not in body
    assert request["headers"]["authorization"] == "Bearer abcdef0123"
    assert request["headers"]["x-qskey"] == "abcdef0123"
    assert result.sign == b"\x11\x22"
    assert result.token == b"\x33"
    assert result.extra == b"\x44"
    assert result.flavor == "v1"
    assert result.platform == "Linux"


async def test_v2_request_fields_and_platform(signer_server: FakeSignerServer) -> None:
    guid = "00112233445566778899aabbccddeeff"
    async with SignerClient(
        "0123456789",
        base_url=f"{signer_server.url}/milky",
        protocol="Lagrangev2",
        platform="windows",
        qq_version="9.9.33-52230",
        qua="V1_WIN_NQ_9.9.33_52230_GW_B",
    ) as client:
        result = await client.sign(
            "wtlogin.trans_emp",
            777,
            b"\xAA\xBB",
            uin=10001,
            guid=guid,
        )
    request = signer_server.requests[0]
    assert request["path"] == "/milky/sign/sec-sign"
    body = request["json"]
    assert body == {
        "uin": 10001,
        "command": "wtlogin.trans_emp",
        "seq": 777,
        "body": "AABB",
        "guid": guid,
        "qua": "V1_WIN_NQ_9.9.33_52230_GW_B",
        "platform": "Windows",
        "qskey": "0123456789",
    }
    assert result.sign == b"\xaa\xbb\xcc"
    assert result.token == b"\xdd"
    assert result.extra == b"\xee"
    assert result.flavor == "v2"
    assert result.version == "3.2.36-55723"


async def test_sign_number_uses_dedicated_endpoint(signer_server: FakeSignerServer) -> None:
    async with SignerClient(
        "0123456789",
        base_url=signer_server.url,
        protocol="Lagrangev2",
    ) as client:
        result = await client.sign_number("75411")
    request = signer_server.requests[0]
    assert request["path"] == "/milky/sign/number"
    assert request["json"] == {"number": "75411", "qskey": "0123456789"}
    assert request["headers"]["authorization"] == "Bearer 0123456789"
    assert request["headers"]["x-qskey"] == "0123456789"
    assert result.sign == b"\xc0\xff\xee"
    assert result.extra == b"\xbe\xef"
    assert result.token == b""
    assert result.flavor == "v2"


async def test_sign_number_rejects_non_ascii_digits_locally() -> None:
    async with SignerClient("0123456789", base_url="http://127.0.0.1:1") as client:
        with pytest.raises(SignerError, match="ASCII digits"):
            await client.sign_number("１２")


async def test_onebot_root_prefers_v2_and_falls_back_to_v1() -> None:
    def responder(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path.endswith("/sign/sec-sign"):
            return 404, {"status": "failed", "retcode": 404, "message": "no v2"}
        if path == "/onebot":
            return 200, {
                "platform": "Linux",
                "version": "3.2.36-55723",
                "value": {"sign": "CAFE", "token": "BABE", "extra": ""},
            }
        return 404, {"status": "failed", "retcode": 404, "message": "not found"}

    server = FakeSignerServer(responder)
    try:
        async with SignerClient(
            "aaaaaaaaaa", base_url=server.url, protocol="onebot", platform="linux"
        ) as client:
            result = await client.sign("wtlogin.login", 55, b"\x0a\x0b")
        assert [entry["path"] for entry in server.requests] == [
            "/onebot/sign/sec-sign",
            "/onebot",
        ]
        first, second = server.requests
        assert first["json"]["command"] == "wtlogin.login"
        assert first["json"]["body"] == "0A0B"
        assert second["json"]["cmd"] == "wtlogin.login"
        assert second["json"]["src"] == "0A0B"
        assert result.sign == b"\xca\xfe"
        assert result.token == b"\xba\xbe"
        assert result.flavor == "v1"
        assert result.onebot_fallback is True
    finally:
        server.close()


@pytest.mark.parametrize(
    ("status", "payload", "error_type"),
    [
        (401, {"status": "failed", "retcode": 401, "message": "qskey无效或缺失"}, SignerError),
        (
            503,
            {
                "status": "failed",
                "retcode": 503,
                "msg": "Windows签名服务不在线",
            },
            SignerUnavailable,
        ),
    ],
)
async def test_signer_errors(status: int, payload: dict[str, Any], error_type: type) -> None:
    server = FakeSignerServer(lambda path, body: (status, payload))
    try:
        async with SignerClient(
            "bbbbbbbbbb", base_url=server.url, protocol="lagrange_v2"
        ) as client:
            with pytest.raises(error_type) as info:
                await client.sign("wtlogin.login", 1, b"\x00")
            assert info.value.status == status
            assert "Windows" in str(info.value) or "qskey" in str(info.value)
    finally:
        server.close()


async def test_signer_retries_transient_503_then_succeeds() -> None:
    calls = 0

    def responder(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return 503, {"status": "failed", "retcode": 503, "msg": "busy"}
        return _default_responder(path, body)

    server = FakeSignerServer(responder)
    try:
        async with SignerClient(
            "dddddddddd",
            base_url=server.url,
            protocol="lagrange_v2",
            retry_backoff=0,
        ) as client:
            result = await client.sign("wtlogin.login", 77, b"\x00")
        assert calls == 2
        assert result.sign == b"\xaa\xbb\xcc"
    finally:
        server.close()


async def test_signer_retries_transport_errors_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary outage", request=request)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "",
                "platform": "Linux",
                "version": "3.2.36-55723",
                "value": {"sec_sign": "AABB", "sec_token": "", "sec_extra": ""},
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "eeeeeeeeee",
            base_url="http://signer.invalid",
            protocol="lagrange_v2",
            retry_backoff=0,
            client=http_client,
        ) as client:
            result = await client.sign("wtlogin.login", 88, b"\x00")
    assert calls == 2
    assert result.sign == b"\xaa\xbb"


async def test_signer_replaces_wedged_http_client_after_transport_error() -> None:
    replacement_calls = 0

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("wedged keep-alive pool", request=request)

    def working_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "",
                "platform": "Linux",
                "version": "3.2.36-55723",
                "value": {"sec_sign": "AABB", "sec_token": "", "sec_extra": ""},
            },
        )

    first = httpx.AsyncClient(transport=httpx.MockTransport(failing_handler))
    replacement = httpx.AsyncClient(transport=httpx.MockTransport(working_handler))
    async with SignerClient(
        "ffffffffff",
        base_url="http://signer.invalid",
        protocol="lagrange_v2",
        retry_backoff=0,
        max_attempts=2,
    ) as client:
        await client._client.aclose()
        client._client = first

        def factory() -> httpx.AsyncClient:
            nonlocal replacement_calls
            replacement_calls += 1
            return replacement

        client._new_http_client = factory  # type: ignore[method-assign]
        result = await client.sign("wtlogin.login", 99, b"\x00")

    assert replacement_calls == 1
    assert result.sign == b"\xaa\xbb"


async def test_signer_does_not_retry_401() -> None:
    server = FakeSignerServer(
        lambda path, body: (
            401,
            {"status": "failed", "retcode": 401, "message": "qskey无效或缺失"},
        )
    )
    try:
        async with SignerClient(
            "ffffffffff",
            base_url=server.url,
            protocol="lagrange_v2",
            max_attempts=3,
            retry_backoff=0,
        ) as client:
            with pytest.raises(SignerError):
                await client.sign("wtlogin.login", 11, b"\x00")
        assert len(server.requests) == 1
    finally:
        server.close()


async def test_v1_disabled_and_empty_signature_are_errors() -> None:
    def responder(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"code": 0, "value": {"sign": "", "token": "", "extra": ""}}

    server = FakeSignerServer(responder)
    try:
        async with SignerClient("cccccccccc", base_url=server.url) as client:
            with pytest.raises(SignerError, match="empty signature"):
                await client.sign("wtlogin.login", 1, b"")
            assert all(entry["path"] == "/milky/sign/sec-sign" for entry in server.requests)
    finally:
        server.close()


async def test_sec_token_exchange_uses_broker_endpoints_and_qskey_auth() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            {
                "path": request.url.path,
                "authorization": request.headers.get("authorization"),
                "x_qskey": request.headers.get("x-qskey"),
                "json": json.loads(request.content),
            }
        )
        if request.url.path == "/milky/sign/sec-token/request":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "",
                    "platform": "Linux",
                    "version": "3.2.36-55723",
                    "value": {
                        "id": "exchange-id",
                        "command": (
                            "trpc.o3.ecdh_access.EcdhAccess."
                            "SsoEstablishShareKey"
                        ),
                        "body": "0a0b0c",
                        "platform": "Linux",
                        "version": "3.2.36-55723",
                    },
                },
            )
        if request.url.path == "/milky/sign/sec-token/response":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "",
                    "platform": "Linux",
                    "version": "3.2.36-55723",
                    "value": {
                        "sec_token": "0102030405060708090a0b0c",
                        "token_bytes": 12,
                        "platform": "Linux",
                        "version": "3.2.36-55723",
                    },
                },
            )
        return httpx.Response(404, json={"status": "failed", "message": "not found"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "AABBCCDDEE",
            base_url="http://signer.invalid/milky",
            protocol="lagrange_v2",
            platform="linux",
            qua="V1_LNX_NQ_3.2.36_55723_GW_C",
            client=http_client,
        ) as client:
            challenge = await client.start_sec_token(
                uin=123456,
                guid="00" * 16,
                o3_device_info={"platform": "linux", "entries": []},
            )
            token = await client.finish_sec_token(
                challenge.id,
                b"\xde\xad\xbe\xef",
                uin=123456,
            )

    assert challenge.id == "exchange-id"
    assert challenge.command == (
        "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey"
    )
    assert challenge.body == b"\x0a\x0b\x0c"
    assert token == bytes(range(1, 13))
    assert [entry["path"] for entry in requests] == [
        "/milky/sign/sec-token/request",
        "/milky/sign/sec-token/response",
    ]
    assert [entry["json"] for entry in requests] == [
        {
            "uin": 123456,
            "guid": "00" * 16,
            "qua": "V1_LNX_NQ_3.2.36_55723_GW_C",
            "platform": "Linux",
            "qskey": "aabbccddee",
            "o3_device_info": {"platform": "linux", "entries": []},
        },
        {
            "id": "exchange-id",
            "uin": 123456,
            "body": "DEADBEEF",
            "ret_code": 0,
            "qskey": "aabbccddee",
        },
    ]
    for entry in requests:
        assert entry["authorization"] == "Bearer aabbccddee"
        assert entry["x_qskey"] == "aabbccddee"


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (501, SignerError),
        (409, SignerError),
        (503, SignerUnavailable),
    ],
)
async def test_sec_token_exchange_errors_are_mapped_without_retrying(
    status: int,
    error_type: type,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            json={
                "status": "failed",
                "code": status,
                "message": "broker rejected the exchange",
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "aabbccddee",
            base_url="http://signer.invalid",
            max_attempts=3,
            retry_backoff=0,
            client=http_client,
        ) as client:
            with pytest.raises(error_type) as info:
                await client.start_sec_token(uin=123456, guid="00" * 16)
    assert info.value.status == status
    assert calls == 1


async def test_sec_token_finish_conflict_does_not_resubmit() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.url.path.endswith("/request"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "value": {
                        "id": "exchange-id",
                        "command": (
                            "trpc.o3.ecdh_access.EcdhAccess."
                            "SsoEstablishShareKey"
                        ),
                        "body": "00",
                    },
                },
            )
        return httpx.Response(
            409,
            json={
                "status": "failed",
                "code": 409,
                "message": "exchange does not match",
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "aabbccddee",
            base_url="http://signer.invalid",
            max_attempts=3,
            retry_backoff=0,
            client=http_client,
        ) as client:
            challenge = await client.start_sec_token(uin=123456, guid="00" * 16)
            with pytest.raises(SignerError) as info:
                await client.finish_sec_token(challenge.id, b"\x01")
    assert info.value.status == 409
    assert calls == 2


async def test_sec_token_transport_failure_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("broker connection dropped", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "aabbccddee",
            base_url="http://signer.invalid",
            max_attempts=3,
            retry_backoff=0,
            client=http_client,
        ) as client:
            with pytest.raises(SignerUnavailable):
                await client.start_sec_token(uin=123456, guid="00" * 16)
    assert calls == 1


async def test_sec_token_request_can_return_a_cached_wrapper_token() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path == "/milky/sign/sec-token/request"
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "",
                "platform": "Linux",
                "version": "3.2.36-55723",
                "value": {
                    "cached": True,
                    "sec_token": "A1B2C3D4E5F60718191A1B1C",
                    "token_bytes": 12,
                    "platform": "Linux",
                    "version": "3.2.36-55723",
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        async with SignerClient(
            "aabbccddee",
            base_url="http://signer.invalid",
            client=http_client,
        ) as client:
            challenge = await client.start_sec_token(uin=123456, guid="00" * 16)
    assert calls == 1
    assert challenge.cached is True
    assert challenge.token == bytes.fromhex("A1B2C3D4E5F60718191A1B1C")
    assert challenge.id == ""
    assert challenge.command == ""
    assert challenge.body == b""
