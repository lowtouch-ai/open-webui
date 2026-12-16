"""
POST /openai/embeddings (0.13.5): dedicated route, works with the /openai/{path} passthrough off.

On 0.8.5 this path went through the passthrough. 0.13 turns the passthrough off by default
(ENABLE_OPENAI_API_PASSTHROUGH), which made /openai/embeddings answer 403.

A fake upstream (aiohttp, on its own thread) serves POST /v1/embeddings and records what it
receives; one OpenAI connection points at it. No real provider is called.
"""

import asyncio
import socket
import threading

import pytest
from aiohttp import web
from fastapi.testclient import TestClient

SERVER_KEY = 'sk-upstream-test-key'
# OpenAI hides embedding models from the model list, so the route must not need the model listed
EMBED_MODEL = 'text-embedding-3-small'


class FakeUpstream:
    def __init__(self):
        self.calls = []
        self.mode = 'ok'
        self.loop = asyncio.new_event_loop()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        assert self._ready.wait(10), 'fake upstream did not start'

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.port}/v1'

    def _run(self):
        asyncio.set_event_loop(self.loop)
        app = web.Application()
        app.router.add_post('/v1/embeddings', self._handle)
        runner = web.AppRunner(app)
        self.loop.run_until_complete(runner.setup())
        self.loop.run_until_complete(web.TCPSite(runner, '127.0.0.1', self.port).start())
        self._ready.set()
        self.loop.run_forever()

    async def _handle(self, req):
        body = await req.json()
        self.calls.append({'headers': dict(req.headers), 'body': body})
        if self.mode == 'ok':
            inputs = body['input'] if isinstance(body['input'], list) else [body['input']]
            return web.json_response(
                {
                    'object': 'list',
                    'model': body['model'],
                    'data': [{'object': 'embedding', 'index': i, 'embedding': [0.1, 0.2, 0.3]} for i in range(len(inputs))],
                    'usage': {'prompt_tokens': 1, 'total_tokens': 1},
                }
            )
        if self.mode == '400':
            return web.json_response(
                {'error': {'message': 'The model `nope` does not exist', 'type': 'invalid_request_error'}}, status=400
            )
        raise AssertionError(f'unknown mode {self.mode}')


@pytest.fixture(scope='module')
def upstream():
    return FakeUpstream()


class _User:
    id = 'user-1'
    role = 'user'  # a normal user, as with an API key; the passthrough on 0.8.5 allowed any verified user
    name = 'Test'
    email = 'test@example.com'


@pytest.fixture(scope='module')
def app():
    from open_webui.main import app as owui_app

    return owui_app


@pytest.fixture
def connection(upstream, monkeypatch):
    state = {'url': upstream.base_url}

    async def fake_get_openai_connection(idx):
        assert idx == 0
        return state['url'], SERVER_KEY, {}

    async def fake_get_all_models(request, user=None):
        return {}

    monkeypatch.setattr('open_webui.routers.openai.get_openai_connection', fake_get_openai_connection)
    monkeypatch.setattr('open_webui.routers.openai.get_all_models', fake_get_all_models)
    monkeypatch.setattr('open_webui.utils.session_pool._session', None)
    return state


@pytest.fixture
def client(app, upstream, connection):
    from open_webui.utils.auth import get_verified_user

    app.state.OPENAI_MODELS = {}
    upstream.calls.clear()
    upstream.mode = 'ok'
    app.dependency_overrides[get_verified_user] = lambda: _User()
    yield TestClient(app)
    app.dependency_overrides.pop(get_verified_user, None)


def test_passthrough_is_off():
    from open_webui.env import ENABLE_OPENAI_API_PASSTHROUGH

    assert ENABLE_OPENAI_API_PASSTHROUGH is False


def test_embeddings_forwarded(client, upstream):
    r = client.post('/openai/embeddings', json={'model': EMBED_MODEL, 'input': 'hello'})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['object'] == 'list' and data['data'][0]['embedding'] == [0.1, 0.2, 0.3]
    call = upstream.calls[-1]
    assert call['body'] == {'model': EMBED_MODEL, 'input': 'hello'}
    assert call['headers']['Authorization'] == f'Bearer {SERVER_KEY}'


def test_embeddings_list_input_and_extra_fields(client, upstream):
    body = {'model': EMBED_MODEL, 'input': ['a', 'b'], 'dimensions': 256, 'encoding_format': 'float'}
    r = client.post('/openai/embeddings', json=body)
    assert r.status_code == 200, r.text
    assert len(r.json()['data']) == 2
    assert upstream.calls[-1]['body'] == body


def test_other_openai_paths_still_blocked(client, upstream):
    # Only /embeddings is opened; the rest of the passthrough stays off
    r = client.post('/openai/files', json={})
    assert r.status_code == 403
    assert 'passthrough is disabled' in r.json()['detail']
    assert upstream.calls == []


def test_upstream_error_passed_through(client, upstream):
    upstream.mode = '400'
    r = client.post('/openai/embeddings', json={'model': 'nope', 'input': 'x'})
    assert r.status_code == 400
    assert 'does not exist' in r.json()['error']['message']


def test_unreachable_upstream_is_500(client, connection):
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    connection['url'] = f'http://127.0.0.1:{port}/v1'  # nothing listens here
    r = client.post('/openai/embeddings', json={'model': EMBED_MODEL, 'input': 'x'})
    assert r.status_code == 500


def test_requires_auth(app, connection):
    r = TestClient(app).post('/openai/embeddings', json={'model': EMBED_MODEL, 'input': 'x'})
    assert r.status_code == 401


def test_invalid_api_key_rejected(app, connection):
    r = TestClient(app).post(
        '/openai/embeddings',
        json={'model': EMBED_MODEL, 'input': 'x'},
        headers={'Authorization': 'Bearer sk-not-a-real-key'},
    )
    assert r.status_code in (401, 403)
