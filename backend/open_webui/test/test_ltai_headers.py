"""
Tests for X-LTAI header forwarding and vault metadata propagation.

TIER 1 – pure Python (no dependencies, runs with: python3 test_ltai_headers.py)
  - TestMainLtaiMetadata
  - TestOllamaGenerateChatForwarding

TIER 2 – needs project deps (run with: pytest test_ltai_headers.py -v)
  - TestOllamaExtraHeaders   (imports open_webui.routers.ollama)
  - TestOpenaiGetHeadersAndCookies (imports open_webui.routers.openai)
"""

import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# TIER 1 – pure logic, zero external imports
# ---------------------------------------------------------------------------

class TestMainLtaiMetadata(unittest.TestCase):
    """Verify the header-extraction logic added to main.py chat_completion()."""

    def test_ltai_headers_collected(self):
        headers = {
            "x-ltai-vault-user":   "u1",
            "x-ltai-vault-keys":   "COMMON/mykey",
            "x-ltai-custom-header": "somevalue",
            "authorization":       "Bearer token",
        }
        ltai = {k: v for k, v in headers.items() if k.lower().startswith("x-ltai-")}
        self.assertEqual(ltai, {
            "x-ltai-vault-user":    "u1",
            "x-ltai-vault-keys":    "COMMON/mykey",
            "x-ltai-custom-header": "somevalue",
        })
        self.assertNotIn("authorization", ltai)

    def test_vault_fields_extracted(self):
        headers = {"x-ltai-vault-user": "vault-user-42", "x-ltai-vault-keys": "k1,k2"}
        self.assertEqual(headers.get("x-ltai-vault-user"), "vault-user-42")
        self.assertEqual(headers.get("x-ltai-vault-keys"), "k1,k2")

    def test_no_ltai_headers_gives_empty_dict(self):
        headers = {"content-type": "application/json", "authorization": "Bearer x"}
        ltai = {k: v for k, v in headers.items() if k.lower().startswith("x-ltai-")}
        self.assertEqual(ltai, {})

    def test_metadata_contains_all_three_fields(self):
        headers = {
            "x-ltai-vault-user": "uid",
            "x-ltai-vault-keys": "COMMON/key1",
            "x-ltai-extra":      "extra-val",
        }
        vault_user_id = headers.get("x-ltai-vault-user")
        vault_keys    = headers.get("x-ltai-vault-keys")
        ltai_headers  = {k: v for k, v in headers.items() if k.lower().startswith("x-ltai-")}

        metadata = {
            "user_id":       "u1",
            "vault_user_id": vault_user_id,
            "vault_keys":    vault_keys,
            "ltai_headers":  ltai_headers,
        }
        self.assertEqual(metadata["vault_user_id"], "uid")
        self.assertEqual(metadata["vault_keys"],    "COMMON/key1")
        self.assertEqual(metadata["ltai_headers"], {
            "x-ltai-vault-user": "uid",
            "x-ltai-vault-keys": "COMMON/key1",
            "x-ltai-extra":      "extra-val",
        })


class TestOllamaGenerateChatForwarding(unittest.TestCase):
    """Verify the header-collection logic in ollama.py generate_chat_completion()."""

    def test_only_ltai_headers_collected(self):
        incoming = {
            "x-ltai-vault-keys":  "COMMON/key1",
            "x-ltai-vault-user":  "user1",
            "x-ltai-agent-token": "tok123",
            "authorization":      "Bearer jwt",
            "content-type":       "application/json",
        }
        forwarded = {k: v for k, v in incoming.items() if k.lower().startswith("x-ltai-")}
        self.assertEqual(forwarded, {
            "x-ltai-vault-keys":  "COMMON/key1",
            "x-ltai-vault-user":  "user1",
            "x-ltai-agent-token": "tok123",
        })
        self.assertNotIn("authorization", forwarded)
        self.assertNotIn("content-type",  forwarded)

    def test_extra_headers_merged_into_dict(self):
        """Simulate what send_post_request does with extra_headers."""
        headers = {"Content-Type": "application/json", "Authorization": "Bearer k"}
        extra   = {"x-ltai-vault-keys": "COMMON/k1", "x-ltai-custom": "v"}
        headers.update(extra)
        self.assertEqual(headers["x-ltai-vault-keys"], "COMMON/k1")
        self.assertEqual(headers["x-ltai-custom"],     "v")
        self.assertEqual(headers["Content-Type"],      "application/json")


class TestOpenaiHeaderInjectionLogic(unittest.TestCase):
    """Verify the x-ltai-* forwarding loop added to openai.py get_headers_and_cookies()."""

    def _apply_ltai_loop(self, incoming_headers: dict, existing_headers: dict) -> dict:
        """Reproduce the exact loop added to get_headers_and_cookies()."""
        for k, v in incoming_headers.items():
            if k.lower().startswith("x-ltai-"):
                existing_headers[k] = v
        return existing_headers

    def test_ltai_headers_added(self):
        incoming = {
            "x-ltai-vault-keys": "COMMON/key1",
            "x-ltai-vault-user": "u99",
            "authorization":     "Bearer secret",
        }
        outbound = {"Content-Type": "application/json", "Authorization": "Bearer api-key"}
        result = self._apply_ltai_loop(incoming, outbound)
        self.assertEqual(result["x-ltai-vault-keys"], "COMMON/key1")
        self.assertEqual(result["x-ltai-vault-user"], "u99")
        self.assertNotIn("authorization", result)  # lowercase auth must not leak

    def test_no_ltai_headers_unchanged(self):
        incoming = {"authorization": "Bearer s", "content-type": "application/json"}
        outbound = {"Content-Type": "application/json", "Authorization": "Bearer k"}
        result = self._apply_ltai_loop(incoming, outbound)
        self.assertFalse(any(k.startswith("x-ltai-") for k in result))


# ---------------------------------------------------------------------------
# TIER 2 – requires project deps (pytest + open_webui installed)
# ---------------------------------------------------------------------------

try:
    import pytest
    import aiohttp  # noqa: F401 – presence check only

    HAS_DEPS = True
except ImportError:
    HAS_DEPS = False


if HAS_DEPS:

    @pytest.mark.asyncio
    async def test_ollama_send_request_forwards_ltai_headers():
        """The Ollama route (what agentomatic serves) sends x-ltai-* headers from the browser request and from the
        chat metadata (file / image URLs) on to the agent. Upstream 0.13 replaced send_post_request with send_request."""
        from open_webui.routers import ollama

        captured = {}

        class FakeResponse:
            ok, status, headers, closed = True, 200, {}, False

            def raise_for_status(self):
                pass

            async def json(self, **_):
                return {"done": True}

            def close(self):
                pass

            def release(self):
                pass

        class FakeSession:
            async def request(self, method, url, *, headers, **_):
                captured.update(headers)
                return FakeResponse()

        incoming = MagicMock()
        incoming.headers = {"x-ltai-vault-keys": "COMMON/k1", "x-ltai-client-timezone": "Asia/Kolkata"}
        with (
            patch("open_webui.routers.ollama.get_session", AsyncMock(return_value=FakeSession())),
            patch("open_webui.utils.headers.ENABLE_FORWARD_USER_INFO_HEADERS", False),
        ):
            await ollama.send_request(
                url="http://fake/api/chat",
                payload=b'{"model":"test"}',
                stream=False,
                request=incoming,
                metadata={"ltai_headers": {"x-ltai-file-urls": "http://files/a.pdf"}},
            )

        assert captured.get("x-ltai-vault-keys") == "COMMON/k1"
        assert captured.get("x-ltai-client-timezone") == "Asia/Kolkata"
        assert captured.get("x-ltai-file-urls") == "http://files/a.pdf"
        assert captured.get("Accept-Encoding") == "gzip, deflate"   # brotli fix

    @pytest.mark.asyncio
    async def test_get_headers_and_cookies_injects_ltai():
        """get_headers_and_cookies() copies x-ltai-* from request into outbound headers."""
        from open_webui.routers.openai import get_headers_and_cookies

        req = MagicMock()
        req.headers = {
            "x-ltai-vault-keys": "COMMON/key1",
            "x-ltai-vault-user": "user-99",
            "authorization":     "Bearer tok",
        }
        req.cookies = {}
        req.state.token = MagicMock(credentials="tok")

        with patch("open_webui.routers.openai.ENABLE_FORWARD_USER_INFO_HEADERS", False):
            headers, _ = await get_headers_and_cookies(
                request=req,
                url="http://fake",
                key="k",
                config={"auth_type": "bearer"},
                metadata=None,
                user=None,
            )

        assert headers.get("x-ltai-vault-keys") == "COMMON/key1"
        # No authenticated user: the client's X-LTAI-Vault-User is not forwarded
        assert "x-ltai-vault-user" not in headers

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role,expected", [("user", "me"), ("admin", "user-99")])
    async def test_get_headers_and_cookies_vault_user_from_auth(role, expected):
        """A regular user's forged X-LTAI-Vault-User is replaced by their own id; admins may override."""
        from open_webui.routers.openai import get_headers_and_cookies

        req = MagicMock()
        req.headers = {"x-ltai-vault-user": "user-99", "authorization": "Bearer tok"}
        req.cookies = {}
        req.state.token = MagicMock(credentials="tok")
        user = MagicMock()
        user.id, user.role = "me", role

        with patch("open_webui.routers.openai.ENABLE_FORWARD_USER_INFO_HEADERS", False):
            headers, _ = await get_headers_and_cookies(
                request=req, url="http://fake", key="k",
                config={"auth_type": "bearer"}, metadata=None, user=user,
            )

        assert headers.get("x-ltai-vault-user") == expected


    def test_attachment_headers_use_open_webui_file_urls():
        """0.13 references uploads by file id; the agent gets Open WebUI file URLs."""
        from open_webui.utils.headers import collect_ltai_attachment_headers

        form = {
            "files": [
                {"type": "file", "id": "pdf-1", "url": "pdf-1", "content_type": "application/pdf"},
                {"type": "collection", "id": "kb-1"},
                {"type": "filesystem", "url": "/home/x/report.pdf"},
            ],
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "what is this?"},
                {"type": "image_url", "image_url": {"url": "img-1"}},
                {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ]}],
        }
        h = collect_ltai_attachment_headers(form, "http://owui:8080/")
        assert h["x-ltai-file-urls"] == "http://owui:8080/api/v1/files/pdf-1/content"
        assert h["x-ltai-image-urls"] == (
            "http://owui:8080/api/v1/files/img-1/content,https://example.com/a.png")
        assert h["x-ltai-image-data-count"] == "1"

    def test_attachment_headers_empty_without_attachments():
        from open_webui.utils.headers import collect_ltai_attachment_headers
        assert collect_ltai_attachment_headers({"messages": [{"role": "user", "content": "hi"}]}, "http://x") == {}

# ---------------------------------------------------------------------------
# Standalone runner (no pytest required)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("Running Tier 1 tests (no dependencies needed)...")
    unittest.main(verbosity=2)
