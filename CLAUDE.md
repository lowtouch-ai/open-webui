# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

This is the lowtouch.ai fork of **Open WebUI v0.13.5**: a self-hosted AI platform for Ollama and OpenAI-compatible APIs, with RAG, web search and tool use. It's a full-stack app: a **SvelteKit frontend** and a **FastAPI backend**.

The branch `update-to-0.13.5` is upstream tag `v0.13.5` plus the lowtouch.ai changes listed under [Custom Features](#custom-features-lowtouchai). agentomatic (AppZ-Images `agentomatic-3.1`) builds Open WebUI by cloning this branch (`OPENWEBUI_VERSION=update-to-0.13.5` in its `build.*.conf`). A change merged here reaches a server only after an agentomatic rebuild with `APPZ_USE_CACHED_BUILD=NO`.

## Commands

### Frontend

```bash
npm run dev            # Dev server with hot reload (fetches Pyodide first)
npm run build          # Production build
npm run check          # SvelteKit sync + svelte-check (TypeScript)
npm run lint           # ESLint + svelte-check + Pylint
npm run format         # Prettier (JS/TS/Svelte/CSS/MD/HTML/JSON)
npm run format:backend # ruff format (Python)
npm run test:frontend  # Vitest
npm run cy:open        # Cypress E2E
```

### Backend

```bash
cd backend
pip install -r requirements.txt
uvicorn open_webui.main:app --reload --port 8080
```

### Tests (lowtouch.ai backend tests)

The lowtouch.ai tests run without Docker services: fake upstreams, SQLite, no real provider or Vault. The simplest way is inside the agentomatic image, so the dependencies match production:

```bash
cd backend
docker run --rm -v $PWD:/b:ro --entrypoint sh appz/agentomatic:3.1 -c '
  export PATH=/app/backend/venv/bin:$PATH
  pip install -q pytest pytest-asyncio
  cp -r /b/open_webui/. /app/backend/open_webui/
  mkdir -p /tmp/o && cd /app/backend
  DATA_DIR=/tmp/o WEBUI_SECRET_KEY=x OFFLINE_MODE=True \
    python -m pytest -q -o asyncio_mode=auto open_webui/test/'
```

With a local venv that has `backend/requirements.txt` installed, the same `DATA_DIR=... WEBUI_SECRET_KEY=x OFFLINE_MODE=True python -m pytest -q -o asyncio_mode=auto open_webui/test/` works from `backend/`.

## Architecture

### Frontend (`src/`)

- **Framework**: SvelteKit 2 + Svelte 5, TypeScript, Vite, Tailwind CSS 4
- **`src/lib/apis/`**: typed API client functions, one file per backend router
- **`src/lib/components/`**: Svelte components, organised by feature
- **`src/lib/stores/`**: Svelte stores for global state
- **`src/routes/`**: file-based routing

### Backend (`backend/open_webui/`)

- **Framework**: FastAPI + Uvicorn, async throughout
- **`main.py`**: app setup, router includes, and the top-level `/api/...` routes (chat completions, embeddings, responses)
- **`routers/`**: one file per feature area, mostly under `/api/v1/`. `openai.py` and `ollama.py` are mounted at `/openai` and `/ollama`
- **`models/`**: SQLAlchemy models + Pydantic schemas
- **`utils/`**: auth, chat, embeddings, middleware (`process_chat_payload`), headers (`get_headers_and_cookies`), tools, the plugin pipeline
- **`utils/session_pool.py`**: the shared aiohttp `ClientSession` used for all upstream calls
- **`retrieval/`**: RAG (vector DB adapters, web search, document loaders)
- **`migrations/versions/`**: Alembic migrations. They run automatically at startup

### Database

- SQLite (default, `DATA_DIR/webui.db`) or PostgreSQL (`DATABASE_URL`; optional `DATABASE_SCHEMA`, e.g. `schema_openwebui` on aistaging)
- 0.13 stores config as **one row per key** (`Config.get('rag.full_context')`, etc.). A saved row wins over the env default; without a row, the env default applies
- Migrations are one-way. An upgraded DB can't be opened by an older version, so **back up the DB (and `DATA_DIR`) before deploying an upgrade**

### Configuration

- **`env.py`**: environment variables read once at startup
- **`config.py`**: persistent config, with env defaults and DB values
- Notable 0.13 defaults that differ from 0.8.5: `ENABLE_API_KEYS` (off), `USER_PERMISSIONS_FEATURES_API_KEYS` (off), `ENABLE_OPENAI_API_PASSTHROUGH` (off). agentomatic sets the first two to `True` in its env; see [Deployment notes](#deployment-notes-agentomatic)

### Key conventions

- **New API endpoint**: router in `routers/`, model in `models/`, client in `src/lib/apis/`
- **New DB table or data change**: Alembic migration in `migrations/versions/` (set `down_revision` to the current head)
- **Auth**: `get_verified_user` / `get_admin_user` dependencies. API keys (`Bearer sk-...`) resolve to the same user
- **Python style**: single quotes, 120-character lines (`ruff format`). Keep upstream's style in upstream files, so future syncs merge cleanly
- **Mark lowtouch.ai changes** in upstream files with a `# lowtouch.ai:` comment that says why

---

## Custom Features (lowtouch.ai)

These features are maintained in this fork and **must be re-applied whenever syncing from upstream**. Each has tests in `backend/open_webui/test/`. Run them after every sync.

### 1. X-LTAI header forwarding

Every incoming `x-ltai-*` request header is forwarded to the upstream model provider (Ollama and OpenAI-compatible, which is how agentomatic agents receive them).

| File | What was changed |
|---|---|
| `main.py` | In `chat_completion()`: builds `ltai_headers` (all `x-ltai-*`), sets `x-ltai-vault-user` from `resolve_vault_user_id()`, and stores `vault_user_id`, `vault_keys` and `ltai_headers` in `metadata` |
| `utils/headers.py` | End of `get_headers_and_cookies()` (used by both `openai.py` and `ollama.py`): copies `x-ltai-*` from the request, normalises `x-ltai-vault-keys` with `sanitize_vault_keys_header()`, sets `x-ltai-vault-user`, then adds the `metadata['ltai_headers']` built by the chat handler |
| `utils/headers.py` | `resolve_vault_user_id(request, user)`: **only admins** may choose the Vault user through `x-ltai-vault-user`. Everyone else always gets their own user id |
| `utils/headers.py` | `collect_ltai_attachment_headers()`: `x-ltai-file-urls`, `x-ltai-image-urls`, `x-ltai-image-data-count` for the chat's attachments, as Open WebUI file URLs |
| `utils/middleware.py` | In `process_chat_payload()`: adds the attachment headers to `metadata['ltai_headers']` after the history (and its files) is loaded from the DB, before image file ids are converted to base64 |
| `src/lib/utils/clientTimeHeaders.ts`, `installClientTimeHeadersFetchPatch.ts`, `src/routes/+layout.svelte` | The browser adds `x-ltai-client-local-time`, `x-ltai-client-timezone` and `x-ltai-client-utc-offset` to Open WebUI API requests (a `fetch` patch installed once in the root layout) |
| `src/lib/apis/openai/index.ts`, `chat/Chat.svelte`, `playground/Chat.svelte`, `playground/Completions.svelte` | Chat requests send `x-ltai-vault-keys` (from `buildVaultKeysHeader(agentId)`) and the user id |

**Vault key format.** The agent derives its name with `re.sub(r'[^a-zA-Z0-9]', '_', model.split(':')[0])`, so model `appz/tracker` expects `appz_tracker/KEY_NAME`. `sanitize_vault_keys_header()` (`utils/vault.py`) normalises:
- `^KEY_NAME`: COMMON scope, unchanged
- `appz/tracker_KEY_NAME` or `appz/tracker/KEY_NAME`: becomes `appz_tracker/KEY_NAME`
- `appz_tracker/KEY_NAME`: already correct, unchanged

Tests: `test_ltai_headers.py`.

### 2. HashiCorp Vault + Agent Connections

Per-user agent credentials (API keys for the tools an agent calls) are stored in HashiCorp Vault (KV v1), not in the Open WebUI database. Users manage them under **Workspace → Agent Connections**; admins also see them under **Admin → Settings → Agent Connections**.

| File | Purpose |
|---|---|
| `utils/vault.py` | `VaultClient` (hvac); `store_/get_/delete_agent_connection_from_vault()`; `format_secret_key()`; `sanitize_agent_name()`; `sanitize_vault_keys_header()`. Settings come from env: `ENABLE_VAULT_INTEGRATION`, `VAULT_URL`, `VAULT_TOKEN`, `VAULT_MOUNT_PATH`, `VAULT_VERSION`, `VAULT_TIMEOUT`, `VAULT_VERIFY_SSL` |
| `routers/agent_connections.py` | `/api/v1/agent_connections`: `POST /`, `GET /`, `GET /admin/all` (admin), and `GET`/`PUT`/`DELETE /{key_id:path}`. It never trusts `X-LTAI-Vault-User` from non-admins. Agent names are matched case-insensitively on delete |
| `main.py` | Includes the router |
| `requirements.txt` | `hvac==2.3.0` |
| `src/lib/apis/agent-connections.ts`, `src/lib/apis/vault.ts`, `src/lib/utils/agent-connections.ts` | API client; `extractAgentIdFromModel()`, `buildVaultKeysHeader()` |
| `src/lib/components/common/AgentConnections/*` | Shared UI (base, table, modal) |
| `src/lib/components/workspace/AgentConnections.svelte`, `Workspace.svelte`, `src/routes/(app)/workspace/agent-connections/+page.svelte`, `chat/Tabs/Page.svelte` | Workspace tab and page (also registered in the tabs page map) |
| `src/lib/components/admin/Settings/AgentConnections*`, `AdminTabIcon.svelte`, `chat/Settings/AgentConnections.svelte`, `chat/SettingsModal.svelte` | Admin and settings entries |

**Vault layout:** `users/<user_id>/<agent_name>` → `{ <KEY_NAME>: <value> }`; the COMMON scope is `users/<user_id>/COMMON`.

```
ENABLE_VAULT_INTEGRATION=true
VAULT_URL=http://vault:8200
VAULT_TOKEN=<token>
VAULT_MOUNT_PATH=secret   # KV v1
```

Docs: `docs/AGENT_CONNECTIONS_OVERVIEW.md`, `docs/api/agent-connections.md`, `docs/vault-integration.md`, `scripts/setup-vault.sh`. Tests: `test_agent_connections.py`, `cypress/e2e/agent-connections.cy.ts`.

### 3. ENABLE_TOOLS_FUNCTION_CALLING: tool-selection preflight off by default

Upstream sends an extra non-streaming "tool selection" call ("Available Tools: [...]") before every chat message, even when no tools are configured. That adds cost and latency, and DAG-starting agents (e.g. ClipFoundry) fire their pipeline on the preflight. It now runs only when `ENABLE_TOOLS_FUNCTION_CALLING` is on. **Default: off.**

| File | What was changed |
|---|---|
| `config.py` | `ENABLE_TOOLS_FUNCTION_CALLING` env (default `False`), stored as `task.tools.enable` |
| `routers/tasks.py` | In the task config GET/POST. Optional in the form, so the admin UI (which doesn't send it) keeps the stored value |
| `utils/middleware.py` | `else:` → `elif await Config.get('task.tools.enable'):` in the tools handler |

Tests: `test_tools_function_calling.py`.

### 4. File Context on by default (uploaded files reach agents)

Upstream 0.13 turns **File Context** off for browser chats with native function calling, and lets the model read files through its built-in file tools. agentomatic agents don't use those tools, so they never saw an uploaded file's text ("I'm unable to access the PDF"). It's on unless the model's **File Context** capability is turned off.

| File | What was changed |
|---|---|
| `utils/tools.py` | `is_file_context_enabled()`: `capabilities.get('file_context', True)` |
| `src/lib/components/workspace/Models/Capabilities.svelte` | The checkbox shows `file_context ?? true` |

Tests: `test_file_context_default.py`.

### 5. Responses API at `/api/v1/responses` and `/api/responses`

Clients that use the OpenAI Responses API with the same base URL and API key as chat completions (e.g. LangChain `ChatOpenAI(use_responses_api=True, base_url=".../api")`) call `{base_url}/responses`. Upstream only has `/openai/responses`, so these paths answered 405.

| File | What was changed |
|---|---|
| `main.py` | `@app.post('/api/responses')` and `@app.post('/api/v1/responses')` → `openai.responses()` (same handler, auth and model access as `/openai/responses`) |
| `routers/openai.py` | In `responses()` and `embeddings()`: an exception after a 2xx reply goes out as 500, never as HTTP 200 (`r.status if r is not None and r.status >= 400 else 500`) |

Tests: `test_responses_api.py`.

### 6. `POST /openai/embeddings` (PR #26)

On 0.8.5, `/openai/embeddings` went through the `/openai/{path}` passthrough. Upstream v0.9.0 (#23640) turned that passthrough off by default (`ENABLE_OPENAI_API_PASSTHROUGH`), so the path answered 403. `/api/embeddings` is no alternative, because OpenAI embedding models are filtered out of the model list ("Model not found").

| File | What was changed |
|---|---|
| `routers/openai.py` | `EmbeddingsForm` (`model: str`, `extra='allow'`) and `@router.post('/embeddings')` → `embeddings()`. Registered **before** the `/{path:path}` passthrough; other `/openai/*` paths stay blocked |

Any verified user or API key can call it with any model, as on 0.8.5. A model allowlist was considered and left out for now (only OpenAI is used). Tests: `test_openai_embeddings.py`.

### 7. LangChain 0.x imports in stored functions (migration `a7c3e1f05b29`)

Functions and tools are stored as code in the DB. Some import message classes from `langchain.schema`, which LangChain 1.x removed (0.13.5's venv has no `langchain` package). The migration rewrites `from langchain.schema import <message classes>` to `from langchain_core.messages import ...` in the `function` and `tool` tables. Other imports are left alone. No downgrade.

Files: `migrations/versions/a7c3e1f05b29_langchain_schema_import_in_functions.py` (`down_revision = '5e7a2c9d4b13'`). Tests: `test_langchain_import_migration.py`. **On a sync, keep this migration after upstream's head**: update its `down_revision` if upstream adds migrations.

### 8. UI changes

| File(s) | What |
|---|---|
| `chat/MessageInput/VoiceRecording.svelte`, `models/users.py` | Pause/resume for voice input; new users default to the browser (web) speech-to-text engine |
| `chat/Messages/Markdown/AudioPlayer.svelte`, `MarkdownInlineTokens.svelte` | Links to audio files (`.mp3`, `.wav`, ... or `/audio/`) render as an inline audio player |
| `common/ConfirmDialog.svelte` | `data-cy` attributes for the Cypress tests |

### 9. Dev-only files

`backend/Dockerfile.dev`, `Dockerfile.frontend.dev`, `docker-compose.dev.yaml`, `run-vault.sh`, `vite.config.ts` (dev server host and allowed hosts), `package.json` (`@types/node`). These don't affect the production build.

---

## Deployment notes (agentomatic)

Settings that live in AppZ-Images (`agentomatic-3.1`), not in this repo, but that these features depend on:

- `ENABLE_API_KEYS=True` and `USER_PERMISSIONS_FEATURES_API_KEYS=True`: 0.13 renamed the API-key switch (old `ENABLE_API_KEY`, default on) and added a per-user permission (default off). Without them, `Bearer sk-...` calls are refused
- `OFFLINE_MODE=True`: Open WebUI doesn't pip-install function requirements at runtime, so packages that functions need (e.g. `langchain-ollama`) are installed in the image
- The built-in MiniLM embedding model is downloaded at image build time (offline mode can't fetch it later)
- "lowtouch.ai" branding is applied by `sed` in the agentomatic Dockerfile, not in this repo
- `WEBUI_SECRET_KEY` comes from Vault on aistaging

## Syncing from upstream (checklist)

1. Start the new branch from the upstream tag (e.g. `update-to-0.X.Y` from `v0.X.Y`) and re-apply sections 1–9.
2. Check upstream's CHANGELOG for **default changes** that affect our servers: auth, API keys, passthrough, file handling, config migrations.
3. Rebase migration `a7c3e1f05b29` onto upstream's new head.
4. Run all tests in `backend/open_webui/test/`.
5. Compare the API routes against the previous version, so no route that clients use disappears.
6. Before deploying: back up the database and `DATA_DIR`. Migrations are one-way.
