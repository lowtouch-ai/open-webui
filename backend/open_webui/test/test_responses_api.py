"""
POST /api/v1/responses, /api/responses and /openai/responses: pass-through to the OpenAI Responses API (0.13.5).

A fake upstream (aiohttp, on its own thread) serves POST /v1/responses and records what
it receives; one OpenAI connection points at it. No real provider is called.
"""

import asyncio
import json
import socket
import threading
import time

import brotli
import pytest
from aiohttp import web
from fastapi.testclient import TestClient

SERVER_KEY = "sk-upstream-test-key"
MODEL = "gpt-6.1-sol"

PING_TOOL = {
    "type": "function",
    "name": "ping",
    "description": "t",
    "parameters": {"type": "object", "properties": {}},
}


class FakeUpstream:
    """POST /v1/responses. Behaviour is chosen per test through self.mode."""

    def __init__(self):
        self.calls = []
        self.mode = "ok"
        self.loop = asyncio.new_event_loop()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        assert self._ready.wait(10), "fake upstream did not start"

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def _run(self):
        asyncio.set_event_loop(self.loop)
        app = web.Application()
        app.router.add_post("/v1/responses", self._handle)
        runner = web.AppRunner(app)
        self.loop.run_until_complete(runner.setup())
        self.loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", self.port).start())
        self._ready.set()
        self.loop.run_forever()

    async def _handle(self, req):
        body = await req.json()
        self.calls.append({"headers": dict(req.headers), "body": body})
        if self.mode == "br":  # brotli-encoded body, when the client accepts br
            payload = json.dumps({"id": "resp_br", "object": "response", "output": []}).encode()
            if "br" in req.headers.get("Accept-Encoding", ""):
                return web.Response(body=brotli.compress(payload), headers={"Content-Encoding": "br", "Content-Type": "application/json"})
            return web.Response(body=payload, content_type="application/json")
        if self.mode == "ok":
            return web.json_response(
                {"id": "resp_1", "object": "response", "model": body["model"],
                 "output": [{"type": "message", "content": [{"type": "output_text", "text": "OK"}]}]}
            )
        if self.mode == "stream":
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            for ev in ("response.created", "response.output_text.delta", "response.completed"):
                await resp.write(f"event: {ev}\ndata: {json.dumps({'type': ev})}\n\n".encode())
            await resp.write_eof()
            return resp
        if self.mode == "429":
            return web.json_response(
                {"error": {"message": "Rate limit reached", "type": "rate_limit_error", "code": "rate_limit_exceeded"}},
                status=429,
            )
        if self.mode == "500":
            return web.json_response({"error": {"message": "upstream exploded", "type": "server_error"}}, status=500)
        if self.mode == "400":
            return web.json_response(
                {"error": {"message": "Unsupported parameter: 'reasoning.effort'", "type": "invalid_request_error"}},
                status=400,
            )
        raise AssertionError(f"unknown mode {self.mode}")


@pytest.fixture(scope="module")
def upstream():
    return FakeUpstream()


class _User:
    id = "user-1"
    role = "admin"  # admins may call any model; access control has its own test below
    name = "Test"
    email = "test@example.com"


@pytest.fixture(scope="module")
def app(upstream):
    from open_webui.main import app as owui_app

    # The model is known, so responses() doesn't try to list the models first
    owui_app.state.OPENAI_MODELS = {MODEL: {"id": MODEL, "urlIdx": 0}}
    return owui_app


@pytest.fixture
def connection(upstream, monkeypatch):
    """One OpenAI connection (index 0) pointing at the fake upstream."""
    state = {"url": upstream.base_url}

    async def fake_get_openai_connection(idx):
        assert idx == 0
        return state["url"], SERVER_KEY, {}

    monkeypatch.setattr("open_webui.routers.openai.get_openai_connection", fake_get_openai_connection)
    # 0.13.5 keeps one shared aiohttp session; the test client runs each test on a new
    # event loop, so start every test without the previous test's session.
    monkeypatch.setattr("open_webui.utils.session_pool._session", None)
    return state


@pytest.fixture
def client(app, upstream, connection):
    """Authenticated (auth itself is covered by the 401/403 tests)."""
    from open_webui.utils.auth import get_verified_user

    upstream.calls.clear()
    upstream.mode = "ok"
    app.dependency_overrides[get_verified_user] = lambda: _User()
    yield TestClient(app)
    app.dependency_overrides.pop(get_verified_user, None)


REQUEST = {
    "model": MODEL,
    "input": "Say OK",
    "reasoning": {"effort": "medium"},
    "tools": [PING_TOOL],
}


@pytest.mark.parametrize("path", ["/api/responses", "/api/v1/responses", "/openai/responses"])
def test_non_stream_forwarded_unchanged(client, upstream, path):
    r = client.post(path, json=REQUEST, headers={"Authorization": "Bearer client-token"})

    assert r.status_code == 200, r.text
    assert r.json()["object"] == "response"
    assert r.json()["output"][0]["content"][0]["text"] == "OK"

    assert len(upstream.calls) == 1
    sent = upstream.calls[0]
    assert sent["body"] == REQUEST  # tools + reasoning unchanged
    # The provider key is set server-side; the client's token never goes upstream
    assert sent["headers"]["Authorization"] == f"Bearer {SERVER_KEY}"


@pytest.mark.parametrize("path", ["/api/responses", "/api/v1/responses"])
def test_stream_returns_sse(client, upstream, path):
    upstream.mode = "stream"
    r = client.post(path, json={**REQUEST, "stream": True})

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "content-encoding" not in r.headers
    assert "event: response.created" in r.text
    assert "event: response.completed" in r.text
    assert upstream.calls[0]["body"]["stream"] is True


@pytest.mark.parametrize("mode,status", [("400", 400), ("429", 429), ("500", 500)])
def test_upstream_error_status_and_body_passed_through(client, upstream, mode, status):
    upstream.mode = mode
    r = client.post("/api/responses", json=REQUEST)

    assert r.status_code == status
    assert "error" in r.json()
    assert r.json()["error"]["message"] == {
        "400": "Unsupported parameter: 'reasoning.effort'",
        "429": "Rate limit reached",
        "500": "upstream exploded",
    }[mode]


def test_unreachable_upstream_is_500_not_200(client, connection):
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    connection["url"] = f"http://127.0.0.1:{dead}/v1"
    r = client.post("/api/v1/responses", json=REQUEST)
    assert r.status_code == 500
    assert "Server Connection Error" in r.json()["detail"]


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer sk-not-a-real-key"}], ids=["no-key", "invalid-key"]
)
@pytest.mark.parametrize("path", ["/api/responses", "/api/v1/responses"])
def test_requires_valid_api_key(app, upstream, connection, headers, path):
    upstream.calls.clear()
    r = TestClient(app).post(path, json=REQUEST, headers=headers)
    assert r.status_code in (401, 403)
    assert upstream.calls == []


def test_brotli_reply_is_decoded(client, upstream):
    """The 0.8.5 root cause (aiohttp 3.13.3 + Brotli 1.1.0) doesn't apply: 0.13.5 pins
    aiohttp 3.14.5 + Brotli 1.2.1, which decode a br-encoded reply."""
    upstream.mode = "br"
    r = client.post("/api/v1/responses", json=REQUEST)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "resp_br"


def test_normal_user_needs_model_access(app, upstream, connection):
    """As for /api/chat/completions, a normal user can't use a model they have no access to."""
    from open_webui.utils.auth import get_verified_user

    class _NormalUser(_User):
        role = "user"

    upstream.calls.clear()
    app.dependency_overrides[get_verified_user] = lambda: _NormalUser()
    try:
        r = TestClient(app).post("/api/v1/responses", json=REQUEST)
    finally:
        app.dependency_overrides.pop(get_verified_user, None)
    assert r.status_code == 403
    assert upstream.calls == []
