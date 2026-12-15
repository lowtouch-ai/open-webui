"""Migration a7c3e1f05b29: LangChain 0.x `langchain.schema` message imports -> `langchain_core.messages`."""

import importlib.util
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parents[1] / 'migrations' / 'versions' / 'a7c3e1f05b29_langchain_schema_import_in_functions.py'
_spec = importlib.util.spec_from_file_location('mig_a7c3e1f05b29', _path)
mig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mig)
fix = mig.fix_content


@pytest.mark.parametrize(
    'before,after',
    [
        # image_ocr_with_history (staging)
        ('from langchain.schema import HumanMessage', 'from langchain_core.messages import HumanMessage'),
        ('from langchain.schema import HumanMessage, SystemMessage', 'from langchain_core.messages import HumanMessage, SystemMessage'),
        ('from langchain.schema import (AIMessage, HumanMessage)', 'from langchain_core.messages import (AIMessage, HumanMessage)'),
        ('    from langchain.schema import HumanMessage as HM', '    from langchain_core.messages import HumanMessage as HM'),
    ],
)
def test_message_imports_rewritten(before, after):
    code = f'import asyncio\n{before}\nfrom langchain_ollama import ChatOllama\n'
    assert fix(code) == f'import asyncio\n{after}\nfrom langchain_ollama import ChatOllama\n'


@pytest.mark.parametrize(
    'line',
    [
        'from langchain.schema import Document',  # not a message class
        'from langchain.schema import HumanMessage, Document',  # mixed: leave for a person
        'from langchain.schema.messages import HumanMessage',  # different module
        'from langchain_core.messages import HumanMessage',  # already fine
        '# from langchain.schema import HumanMessage',  # comment
    ],
)
def test_other_lines_unchanged(line):
    code = f'x = 1\n{line}\n'
    assert fix(code) == code


def test_rewritten_code_imports_on_this_stack():
    from langchain_core.messages import HumanMessage  # noqa: F401  (LangChain 1.x, in the 0.13.5 venv)

    code = fix('from langchain.schema import HumanMessage\nmsg = HumanMessage(content="hi")\n')
    scope = {}
    exec(compile(code, 'fn', 'exec'), scope)
    assert scope['msg'].content == 'hi'


def test_revision_chain():
    assert mig.revision == 'a7c3e1f05b29'
    assert mig.down_revision == '5e7a2c9d4b13'
