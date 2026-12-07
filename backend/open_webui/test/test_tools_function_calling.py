"""lowtouch.ai: ENABLE_TOOLS_FUNCTION_CALLING (default off) gates the non-native tool-selection preflight."""

import importlib
import inspect

import pytest


def test_default_is_off(monkeypatch):
    monkeypatch.delenv('ENABLE_TOOLS_FUNCTION_CALLING', raising=False)
    import open_webui.config as config
    assert config.ENABLE_TOOLS_FUNCTION_CALLING is False


def test_task_config_exposes_the_flag_and_it_is_optional():
    from open_webui.routers import tasks
    assert tasks.TASK_CONFIG_KEYS['ENABLE_TOOLS_FUNCTION_CALLING'] == 'task.tools.enable'
    field = tasks.TaskConfigForm.model_fields['ENABLE_TOOLS_FUNCTION_CALLING']
    assert field.is_required() is False and field.default is None   # admin UI saves without it


def test_preflight_is_gated_by_the_flag():
    from open_webui.utils import middleware
    src = inspect.getsource(middleware)
    gate = src.index("elif await Config.get('task.tools.enable'):")
    call = src.index('await chat_completion_tools_handler(', gate)
    assert call - gate < 600   # the handler call sits right under the gate
