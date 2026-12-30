"""R1 — stored rule records. Break counts are computed on read, never stored."""

from __future__ import annotations

from sqlalchemy import inspect
from tests.agent_rules_support import agent_rule_model, require
from tests.repo_paths import OWN_CHECKOUT_ROOT


def test_agent_rules_table_exists(isolated_db):
    names = inspect(isolated_db).get_table_names()
    assert "agent_rules" in names, "migration has not created agent_rules"


def test_agent_rule_is_exported_from_models_domain():
    domain = require("loregarden.models.domain")
    assert hasattr(domain, "AgentRule"), "models.domain does not export AgentRule"


def test_agent_rule_lives_in_agent_rules_tables_not_tables_py():
    tables_py = (OWN_CHECKOUT_ROOT / "server/loregarden/models/domain/tables.py").read_text()
    assert "class AgentRule" not in tables_py
    assert tables_py.count("\n") == 1416, (
        "tables.py line count changed; the model belongs in agent_rules_tables.py"
    )
    AgentRule = agent_rule_model()
    assert AgentRule.__tablename__ == "agent_rules"


def test_agent_rules_stores_no_break_count_column(isolated_db):
    names = inspect(isolated_db).get_table_names()
    assert "agent_rules" in names, "migration has not created agent_rules"
    columns = {col["name"] for col in inspect(isolated_db).get_columns("agent_rules")}
    forbidden = {"break_count", "broken_count", "broken", "n_of_m", "cached_breaks"}
    assert columns.isdisjoint(forbidden), f"break counts must not be stored: {columns & forbidden}"
    for field in (
        "id",
        "every_agent",
        "agent_slug",
        "source_kind",
        "text",
        "stopped_by",
        "matcher_json",
        "reviewer_only",
        "guard_key",
        "created_at",
    ):
        assert field in columns, f"agent_rules is missing {field}"
