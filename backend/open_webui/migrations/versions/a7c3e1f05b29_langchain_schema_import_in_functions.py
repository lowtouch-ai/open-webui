"""lowtouch.ai: LangChain 1.x message import in stored functions and tools

Functions and tools (Admin Panel -> Functions / Workspace -> Tools) are stored as code in
the database. Some were written for LangChain 0.x and import message classes from
`langchain.schema`, which LangChain 1.x removed (0.13.5's venv has no `langchain` package),
so they fail to load: e.g. image_ocr_with_history,
`from langchain.schema import HumanMessage` -> "No module named 'langchain'".

This rewrites only that import, and only when every imported name is a message class, to
the LangChain 1.x module: `from langchain_core.messages import ...`. The classes are the same
ones LangChain 0.x re-exported, so the rest of the code works unchanged.

Revision ID: a7c3e1f05b29
Revises: 5e7a2c9d4b13
Create Date: 2026-12-15
"""

import re
import time

import sqlalchemy as sa
from alembic import op

revision = 'a7c3e1f05b29'
down_revision = '5e7a2c9d4b13'
branch_labels = None
depends_on = None

MESSAGE_CLASSES = {
    'AIMessage',
    'BaseMessage',
    'ChatMessage',
    'FunctionMessage',
    'HumanMessage',
    'SystemMessage',
    'ToolMessage',
}

# `from langchain.schema import A, B` or `... import (A, B)` on one line
IMPORT_RE = re.compile(r'^(?P<indent>[ \t]*)from[ \t]+langchain\.schema[ \t]+import[ \t]+(?P<names>[^\n#]+?)[ \t]*$', re.M)


def fix_content(content: str) -> str:
    def replace(match: re.Match) -> str:
        names = [n.strip() for n in match.group('names').strip().strip('()').split(',') if n.strip()]
        if not names or any(n.split(' as ')[0].strip() not in MESSAGE_CLASSES for n in names):
            return match.group(0)  # something else from langchain.schema: leave it alone
        return f'{match.group("indent")}from langchain_core.messages import {match.group("names").strip()}'

    return IMPORT_RE.sub(replace, content)


def upgrade() -> None:
    conn = op.get_bind()
    now = int(time.time())
    for name in ('function', 'tool'):
        table = sa.table(name, sa.column('id', sa.Text), sa.column('content', sa.Text), sa.column('updated_at', sa.BigInteger))
        rows = conn.execute(
            sa.select(table.c.id, table.c.content).where(table.c.content.like('%langchain.schema%'))
        ).fetchall()
        for row_id, content in rows:
            fixed = fix_content(content or '')
            if fixed != content:
                conn.execute(table.update().where(table.c.id == row_id).values(content=fixed, updated_at=now))


def downgrade() -> None:
    # The old import doesn't work on LangChain 1.x; nothing to restore.
    pass
