"""
lowtouch.ai: File Context is on unless a model turns it off.

Upstream 0.13 leaves it off for browser chats with native function calling and lets the
model read files with Open WebUI's built-in file tools. Our agents (agentomatic) don't use
those tools, so with it off they never saw an uploaded file's text ("I'm unable to access
the PDF"). With it on, the file text goes into the request, as before 0.13.
"""

import pytest

from open_webui.utils.tools import get_attached_knowledge, is_file_context_enabled


def model(capabilities=None):
    """An agentomatic model as Open WebUI lists it: usually no capabilities saved."""
    m = {'id': 'AuraVault:0.3', 'info': {'meta': {}}}
    if capabilities is not None:
        m['info']['meta']['capabilities'] = capabilities
    return m


BROWSER_NATIVE = {'session_id': 'sock-1', 'params': {}}  # a normal browser chat on 0.13
BROWSER_LEGACY = {'session_id': 'sock-1', 'params': {'function_calling': 'legacy'}}
API_CALL = {'params': {}}  # /api/chat/completions without a browser session


@pytest.mark.parametrize('metadata', [BROWSER_NATIVE, BROWSER_LEGACY, API_CALL], ids=['browser-native', 'browser-legacy', 'api'])
def test_on_by_default(metadata):
    assert is_file_context_enabled(model(), metadata) is True


@pytest.mark.parametrize('metadata', [BROWSER_NATIVE, BROWSER_LEGACY, API_CALL], ids=['browser-native', 'browser-legacy', 'api'])
def test_on_when_capabilities_saved_without_file_context(metadata):
    # A model edited in the admin UI before this setting existed
    assert is_file_context_enabled(model({'file_upload': True, 'vision': True}), metadata) is True


@pytest.mark.parametrize('metadata', [BROWSER_NATIVE, BROWSER_LEGACY, API_CALL], ids=['browser-native', 'browser-legacy', 'api'])
def test_admin_can_turn_it_off(metadata):
    assert is_file_context_enabled(model({'file_context': False}), metadata) is False


def test_explicitly_on():
    assert is_file_context_enabled(model({'file_context': True}), BROWSER_NATIVE) is True


def test_model_without_info():
    assert is_file_context_enabled({'id': 'x'}, BROWSER_NATIVE) is True


def test_attached_collections_go_through_file_context_not_knowledge_tools():
    """With File Context on, an attached collection is retrieved into the prompt; it is not
    turned into a knowledge-tool source (that path is only for File Context off)."""
    metadata = {**BROWSER_NATIVE, 'files': [{'type': 'collection', 'id': 'kb-1', 'name': 'Docs'}]}
    assert get_attached_knowledge(model(), metadata) == []
    off = get_attached_knowledge(model({'file_context': False}), metadata)
    assert [k['id'] for k in off] == ['kb-1']
