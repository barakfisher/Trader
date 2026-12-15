"""What the code and the schema, and the two languages, must agree on (phase E)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from app.agents.tools import TOOLS
from app.assistant.tools import TOOLS_BY_NAME as ASSISTANT_TOOLS
from app.fundamentals.store import STATUSES

SERVICE = Path(__file__).resolve().parents[1]
MIGRATION = SERVICE / "alembic" / "versions" / "0095_company_fundamentals.py"
SHARED_TYPES = SERVICE.parents[1] / "packages" / "shared" / "src" / "types.ts"


def test_the_statuses_are_the_migrations() -> None:
    spec = importlib.util.spec_from_file_location("m0095", MIGRATION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.STATUSES == STATUSES


def test_every_agent_tool_has_a_name_the_screens_render() -> None:
    block = re.search(r"SCAN_TOOLS = \[(.*?)\] as const", SHARED_TYPES.read_text(), re.DOTALL)
    assert block is not None
    shared = set(re.findall(r"'([a-z_]+)'", block.group(1)))
    assert {tool.spec.name for tool in TOOLS} == shared


def test_the_assistant_reads_statements_too() -> None:
    assert "get_fundamentals" in ASSISTANT_TOOLS
