"""Сид показ-стенда не открывает базу, пока его явно не включили."""

from __future__ import annotations

import sys

import pytest

from scripts import seed_demo_miniapp


async def _refuse_seed(*_args, **_kwargs) -> None:
    raise AssertionError("база не должна открываться")


def test_seed_refuses_without_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIAPP_DEMO_SEED", raising=False)
    monkeypatch.setattr(sys, "argv", ["seed_demo_miniapp"])
    monkeypatch.setattr(seed_demo_miniapp, "seed", _refuse_seed)

    with pytest.raises(SystemExit) as caught:
        seed_demo_miniapp.main()

    assert caught.value.code not in (0, None)


@pytest.mark.parametrize("raw", ["", "true", "yes", "0"])
def test_seed_rejects_anything_but_one(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("MINIAPP_DEMO_SEED", raw)
    monkeypatch.setattr(sys, "argv", ["seed_demo_miniapp"])
    monkeypatch.setattr(seed_demo_miniapp, "seed", _refuse_seed)
    with pytest.raises(SystemExit):
        seed_demo_miniapp.main()


def test_seed_runs_when_opt_in_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIAPP_DEMO_SEED", "1")
    monkeypatch.setattr(sys, "argv", ["seed_demo_miniapp"])
    called: dict[str, bool] = {}

    async def fake(reset: bool) -> None:
        called["reset"] = reset

    monkeypatch.setattr(seed_demo_miniapp, "seed", fake)

    seed_demo_miniapp.main()

    assert called == {"reset": False}
