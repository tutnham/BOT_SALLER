"""Offline contracts for the supplier-bot Alembic revision."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.revision import EXPECTED_ALEMBIC_REVISION

PARSER_ROOT = Path(__file__).resolve().parents[1]
_ENUMS = (
    "supplier_bot_run_state",
    "supplier_bot_action_type",
    "supplier_bot_action_state",
    "supplier_bot_delivery_state",
)


def _alembic_config() -> Config:
    cfg = Config(str(PARSER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PARSER_ROOT / "app" / "migrations"))
    return cfg


def test_expected_revision_matches_alembic_head() -> None:
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert head == EXPECTED_ALEMBIC_REVISION


def test_0009_creates_each_enum_once(capsys: object) -> None:
    command.upgrade(
        _alembic_config(),
        "0008_task_history_limit:0009_supplier_bot_pilot",
        sql=True,
    )
    sql = capsys.readouterr().out  # type: ignore[attr-defined]
    for name in _ENUMS:
        assert sql.count(f"CREATE TYPE {name} ") == 1
    assert "uq_supplier_bot_actions_one_intent" in sql
