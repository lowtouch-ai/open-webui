import pytest
import unittest.mock as mock
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock

from open_webui.routers.agent_connections import router
from open_webui.utils.vault import (
    store_agent_connection_in_vault,
    get_agent_connection_from_vault,
    delete_agent_connection_from_vault,
    format_secret_key
)


@pytest.fixture
def client():
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


class TestVaultUtils:
    """Test Vault utility functions."""
    
    def test_format_secret_key_common(self):
        """Test format_secret_key for common connections."""
        key = format_secret_key("api_key", "user123", is_common=True)
        assert key == "users/user123/COMMON"   # common secrets live under the uppercase COMMON scope
    
    def test_format_secret_key_agent_specific(self):
        """Test format_secret_key for agent-specific connections."""
        key = format_secret_key("api_key", "user123", agent_id="agent456")
        assert key == "users/user123/agent456"
    
    def test_format_secret_key_default(self):
        """Test format_secret_key for default connections."""
        key = format_secret_key("api_key", "user123")
        assert key == "users/user123/default"
    
    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', False)
    def test_store_connection_vault_disabled(self):
        """Test storing connection when Vault is disabled."""
        connection = {
            "name": "test_key",
            "value": "test_value",
            "is_common": False,
            "agent_id": "agent123"
        }
        result = store_agent_connection_in_vault(connection, "user123")
        assert result is False
    
    @patch('open_webui.utils.vault.get_vault_client')
    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    def test_store_connection_success(self, mock_get_client):
        """Test successful connection storage."""
        mock_client = MagicMock()
        mock_client.set_secret.return_value = True
        mock_get_client.return_value = mock_client
        
        connection = {
            "name": "test_key",
            "value": "test_value",
            "is_common": False,
            "agent_id": "agent123"
        }
        result = store_agent_connection_in_vault(connection, "user123")
        
        assert result is True
        mock_client.set_secret.assert_called_once()
    
    @patch('open_webui.utils.vault.get_vault_client')
    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    def test_get_connection_success(self, mock_get_client):
        """Test successful connection retrieval."""
        mock_client = MagicMock()
        # New schema stores fields directly under the secret
        mock_client.get_secret.return_value = {"test_key": "test_value"}
        mock_get_client.return_value = mock_client
        
        result = get_agent_connection_from_vault("test_key", "user123", agent_id="agent123")
        
        assert result == "test_value"
        mock_client.get_secret.assert_called_once()
    
    @patch('open_webui.utils.vault.get_vault_client')
    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    def test_delete_connection_success(self, mock_get_client):
        """Test successful connection deletion."""
        mock_client = MagicMock()
        # Provide existing secret with the target field so deletion path is exercised
        mock_client.get_secret.return_value = {"test_key": "test_value"}
        mock_client.delete_secret.return_value = True
        mock_get_client.return_value = mock_client
        
        result = delete_agent_connection_from_vault("test_key", "user123", agent_id="agent123")
        
        assert result is True
        mock_client.delete_secret.assert_called_once()


def _client_as(user_id: str, role: str = "user") -> TestClient:
    """The router mounted in a test app, signed in as the given user (FastAPI dependency override)."""
    from fastapi import FastAPI
    from open_webui.routers import agent_connections

    app = FastAPI()
    app.include_router(agent_connections.router)
    user = MagicMock()
    user.id, user.role = user_id, role
    app.dependency_overrides[agent_connections.get_verified_user] = lambda: user
    return TestClient(app)


class TestAgentConnectionsAPI:
    """Agent Connections API endpoints (Vault calls mocked)."""

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.store_agent_connection_in_vault', return_value=True)
    def test_create_connection_success(self, mock_store):
        response = _client_as("user123").post("/", json={
            "key_name": "api_key", "key_value": "secret_value", "agent_id": "agent123", "is_common": False})
        assert response.status_code == 200
        body = response.json()
        assert body["key_id"] == "user123_api_key_agent123"
        assert (body["key_name"], body["agent_id"], body["is_common"]) == ("api_key", "agent123", False)
        stored, user_id = mock_store.call_args.args
        assert stored["value"] == "secret_value" and user_id == "user123"

    def test_create_connection_missing_data(self):
        response = _client_as("user123").post("/", json={"key_name": "api_key", "agent_id": "agent123", "is_common": False})
        assert response.status_code in (400, 422)   # key_value is required

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_agent_connection_from_vault', return_value="secret_value")
    def test_get_connection_success(self, mock_get):
        response = _client_as("user123").get("/user123_api_key_agent123")
        assert response.status_code == 200
        assert response.json()["key_value"] == "secret_value"

    def test_get_connection_access_denied(self):
        response = _client_as("user456").get("/user123_api_key_agent123")   # belongs to user123
        assert response.status_code == 403
        assert "Access denied" in response.json()["detail"]

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.delete_agent_connection_from_vault', return_value=True)
    def test_delete_connection_success(self, mock_delete):
        response = _client_as("user123").delete("/user123_api_key_agent123")
        assert response.status_code == 200
        assert response.json()["status"] == "success"
        assert mock_delete.call_args.kwargs["agent_id"] == "agent123"


class TestForgedVaultUserHeader:
    """X-LTAI-Vault-User must not let a regular user reach another user's Vault path."""

    FORGED = {"X-LTAI-Vault-User": "victim"}

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_agent_connection_from_vault', return_value="own_value")
    def test_get_ignores_forged_header(self, mock_get):
        response = _client_as("attacker").get("/attacker_SOMEKEY_common", headers=self.FORGED)
        assert response.status_code == 200
        assert mock_get.call_args.kwargs["user_id"] == "attacker"

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.store_agent_connection_in_vault', return_value=True)
    @patch('open_webui.routers.agent_connections.get_agent_connection_from_vault', return_value="old")
    def test_put_ignores_forged_header(self, mock_get, mock_store):
        response = _client_as("attacker").put(
            "/attacker_SOMEKEY_common", json={"key_value": "new"}, headers=self.FORGED)
        assert response.status_code == 200
        assert mock_store.call_args.args[1] == "attacker"

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.delete_agent_connection_from_vault', return_value=True)
    def test_delete_ignores_forged_header(self, mock_delete):
        response = _client_as("attacker").delete("/attacker_SOMEKEY_common", headers=self.FORGED)
        assert response.status_code == 200
        assert mock_delete.call_args.kwargs["user_id"] == "attacker"

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.store_agent_connection_in_vault', return_value=True)
    def test_create_ignores_forged_header(self, mock_store):
        response = _client_as("attacker").post("/", json={
            "key_name": "k", "key_value": "v", "is_common": True}, headers=self.FORGED)
        assert response.status_code == 200
        assert mock_store.call_args.args[1] == "attacker"

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_vault_client')
    def test_list_ignores_forged_header(self, mock_get_client):
        vault = MagicMock()
        vault.connect.return_value = True
        vault.client.secrets.kv.v1.list_secrets.return_value = {"data": {"keys": []}}
        mock_get_client.return_value = vault
        response = _client_as("attacker").get("/", headers=self.FORGED)
        assert response.status_code == 200
        assert vault.client.secrets.kv.v1.list_secrets.call_args.kwargs["path"] == "users/attacker"

    def test_other_users_key_id_still_denied(self):
        response = _client_as("attacker").get("/victim_SOMEKEY_common", headers=self.FORGED)
        assert response.status_code == 403

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_agent_connection_from_vault', return_value="v")
    def test_admin_may_use_header(self, mock_get):
        response = _client_as("admin1", role="admin").get("/admin1_SOMEKEY_common", headers=self.FORGED)
        assert response.status_code == 200
        assert mock_get.call_args.kwargs["user_id"] == "victim"

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_agent_connection_from_vault', return_value="v")
    def test_admin_without_header_uses_key_owner(self, mock_get):
        response = _client_as("admin1", role="admin").get("/someuser_SOMEKEY_common")
        assert response.status_code == 200
        assert mock_get.call_args.kwargs["user_id"] == "someuser"


class TestMixedCaseAgentScope:
    """Vault paths are case-sensitive: a connection saved for 'APITestAgent' must be
    listed, read and deleted under 'APITestAgent', not 'apitestagent'."""

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.get_vault_client')
    def test_list_keeps_vault_casing(self, mock_get_client):
        vault = MagicMock()
        vault.connect.return_value = True
        vault.client.secrets.kv.v1.list_secrets.return_value = {"data": {"keys": ["APITestAgent", "COMMON"]}}
        vault.client.secrets.kv.v1.read_secret.side_effect = lambda path, mount_point: {
            "data": {"DELETEME": "x"} if path.endswith("APITestAgent") else {"SHARED": "y"}}
        mock_get_client.return_value = vault
        body = _client_as("u1").get("/").json()
        by_name = {c["key_name"]: c for c in body}
        assert by_name["DELETEME"]["key_id"] == "u1_DELETEME_APITestAgent"
        assert by_name["DELETEME"]["agent_id"] == "APITestAgent"
        assert by_name["SHARED"]["key_id"] == "u1_SHARED_common" and by_name["SHARED"]["is_common"]

    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    @patch('open_webui.routers.agent_connections.delete_agent_connection_from_vault', return_value=True)
    def test_delete_uses_vault_casing(self, mock_delete):
        response = _client_as("u1").delete("/u1_DELETEME_APITestAgent")
        assert response.status_code == 200
        assert mock_delete.call_args.kwargs["agent_id"] == "APITestAgent"
        assert mock_delete.call_args.kwargs["is_common"] is False


class TestIntegration:
    """Integration tests for the complete flow."""
    
    @patch('open_webui.utils.vault.VaultClient')
    @patch('open_webui.utils.vault.ENABLE_VAULT_INTEGRATION', True)
    def test_full_connection_lifecycle(self, mock_vault_client_class):
        """Test creating, getting, and deleting a connection."""
        mock_client = MagicMock()
        mock_vault_client_class.return_value = mock_client
        mock_client.connect.return_value = True
        
        # Test storage
        connection = {
            "name": "test_key",
            "value": "test_value",
            "is_common": False,
            "agent_id": "agent123"
        }
        
        # Mock successful storage
        mock_client.set_secret.return_value = True
        result = store_agent_connection_in_vault(connection, "user123")
        assert result is True
        
        # Mock successful retrieval (field-based)
        mock_client.get_secret.return_value = {"test_key": "test_value"}
        retrieved_value = get_agent_connection_from_vault(
            "test_key", "user123", agent_id="agent123"
        )
        assert retrieved_value == "test_value"
        
        # Mock successful deletion
        mock_client.get_secret.return_value = {"test_key": "test_value"}
        mock_client.delete_secret.return_value = True
        result = delete_agent_connection_from_vault(
            "test_key", "user123", agent_id="agent123"
        )
        assert result is True


if __name__ == "__main__":
    pytest.main([__file__]) 