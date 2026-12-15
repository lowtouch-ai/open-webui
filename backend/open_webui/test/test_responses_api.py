"""
POST /api/responses (and /openai/responses): pass-through to the OpenAI Responses API.

A fake upstream (aiohttp, on its own thread) serves POST /v1/responses and records what
it receives; one OpenAI connection points at it. No real provider is called.
"""

import asyncio
import json
import socket
import threading
import time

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


@pytest.fixture(scope="module")
def app(upstream):
    from open_webui.main import app as owui_app

    cfg = owui_app.state.config
    cfg.OPENAI_API_BASE_URLS = [upstream.base_url]
    cfg.OPENAI_API_KEYS = [SERVER_KEY]
    cfg.OPENAI_API_CONFIGS = {"0": {}}
    # The model is known, so responses() doesn't try to list the models first
    owui_app.state.OPENAI_MODELS = {MODEL: {"id": MODEL, "urlIdx": 0}}
    return owui_app


@pytest.fixture
def client(app, upstream):
    """Authenticated as a normal user (auth itself is covered by the 401/403 tests)."""
    from open_webui.utils.auth import get_verified_user

    class _User:
        id = "user-1"
        role = "user"
        name = "Test"
        email = "test@example.com"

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
    # No brotli: aiohttp 3.13.3 + Brotli 1.1.0 can't decode it (the "Server Connection Error")
    assert "br" not in sent["headers"].get("Accept-Encoding", "")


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


def test_unreachable_upstream_is_500_not_200(app, client):
    cfg = app.state.config
    saved = cfg.OPENAI_API_BASE_URLS
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    cfg.OPENAI_API_BASE_URLS = [f"http://127.0.0.1:{dead}/v1"]
    try:
        r = client.post("/api/responses", json=REQUEST)
    finally:
        cfg.OPENAI_API_BASE_URLS = saved
    assert r.status_code == 500
    assert "Server Connection Error" in r.json()["detail"]


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer sk-not-a-real-key"}], ids=["no-key", "invalid-key"]
)
@pytest.mark.parametrize("path", ["/api/responses", "/api/v1/responses"])
def test_requires_valid_api_key(app, upstream, headers, path):
    upstream.calls.clear()
    r = TestClient(app).post(path, json=REQUEST, headers=headers)
    assert r.status_code in (401, 403)
    assert upstream.calls == []
