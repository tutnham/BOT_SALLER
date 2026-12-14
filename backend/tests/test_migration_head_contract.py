"""Alembic must have a single head; parent-to-head upgrade preserves data."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _script_dir() -> ScriptDirectory:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "app" / "migrations"))
    return ScriptDirectory.from_config(cfg)


def test_single_alembic_head() -> None:
    heads = _script_dir().get_heads()
    assert len(heads) == 1


def test_parent_revision_is_defined() -> None:
    script = _script_dir()
    head = script.get_current_head()
    assert head is not None
    revision = script.get_revision(head)
    assert revision is not None
    assert revision.down_revision is not None


def test_head_matches_expected_revision() -> None:
    """head и EXPECTED_ALEMBIC_REVISION расходятся годами (проверка на 0029 молчала)."""
    from app.db.revision import EXPECTED_ALEMBIC_REVISION

    head = _script_dir().get_current_head()
    assert head == "0044_drop_supplier_rfq_tables"
    assert EXPECTED_ALEMBIC_REVISION == head


def test_miniapp_revisions_follow_0037_without_branching() -> None:
    script = _script_dir()
    assert script.get_heads() == ["0044_drop_supplier_rfq_tables"]
    chain = list(script.iterate_revisions(
        "0040_client_group_reads", "0037_client_group_messages"
    ))
    assert [(revision.revision, revision.down_revision) for revision in chain] == [
        ("0040_client_group_reads", "0039_client_group_assignments"),
        ("0039_client_group_assignments", "0038_miniapp_submissions"),
        ("0038_miniapp_submissions", "0037_client_group_messages"),
    ]


def test_batch_revisions_follow_0021() -> None:
    script = _script_dir()
    rev = script.get_revision("0029_jev_decision_tokens")
    chain: list[str] = []
    while rev is not None:
        chain.append(rev.revision)
        if rev.revision == "0021_iphone_18_markup_rules":
            break
        down = rev.down_revision
        assert isinstance(down, str)
        rev = script.get_revision(down)
    assert chain == [
        "0029_jev_decision_tokens",
        "0028_price_publication",
        "0027_supplier_ai_decisions",
        "0026_deal_purchase_audit",
        "0025_request_price_selections",
        "0024_daily_sku_prices",
        "0023_supplier_rfq_groups",
        "0022_request_batches",
        "0021_iphone_18_markup_rules",
    ]


def test_price_revisions_follow_0029() -> None:
    script = _script_dir()
    rev = script.get_revision("0037_client_group_messages")
    chain: list[str] = []
    while rev is not None:
        chain.append(rev.revision)
        if rev.revision == "0029_jev_decision_tokens":
            break
        down = rev.down_revision
        assert isinstance(down, str)
        rev = script.get_revision(down)
    assert chain == [
        "0037_client_group_messages",
        "0036_supplier_bot_inbox",
        "0035_price_publish_channels",
        "0034_channel_sku_prices",
        "0033_price_draft_review_sources",
        "0032_parsed_sku_key_slugs",
        "0031_parsed_sku_key_canonical",
        "0030_raw_price_post_date",
        "0029_jev_decision_tokens",
    ]
