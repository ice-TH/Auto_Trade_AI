"""Tests for AI Trader settings CLI (`src/execution/ai_trader_settings_cli.py`)."""

import json
from pathlib import Path

import pytest

from src.execution.ai_trader_settings_cli import (
    get_settings_snapshot,
    main,
    run_preflight_check,
    update_env_values,
)


def test_update_env_values_creates_and_updates_env(tmp_path: Path) -> None:
    example = tmp_path / ".env.example"
    example.write_text(
        "# Sample\nMT5_LOGIN=\nXAU_DEMO_LOT=0.01\nXAU_CENT_LOT=0.12\n",
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"

    res = update_env_values(
        {"XAU_DEMO_LOT": "0.02", "BTC_DEMO_LOT": "0.03"},
        env_path=env_file,
        example_path=example,
    )

    assert res["updated_keys"] == ["BTC_DEMO_LOT", "XAU_DEMO_LOT"]
    content = env_file.read_text(encoding="utf-8")
    assert "XAU_DEMO_LOT=0.02" in content
    assert "XAU_CENT_LOT=0.12" in content
    assert "BTC_DEMO_LOT=0.03" in content

    snap = get_settings_snapshot(connect_mt5=False, env_path=env_file)
    assert snap["env_file"]["exists"] is True
    assert snap["needs_setup"] is False
    assert snap["current_settings"]["XAU_DEMO_LOT"] == 0.02
    assert snap["current_settings"]["BTC_DEMO_LOT"] == 0.03


def test_update_env_values_rejects_unknown_key(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported setting key"):
        update_env_values({"UNKNOWN_SECRET_KEY": "123"}, env_path=tmp_path / ".env")


def test_cli_show_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["show", "--no-mt5"])
    assert rc == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert "current_settings" in data
    assert "XAU_DEMO_LOT" in data["current_settings"]
    assert "XAU_CENT_LOT" in data["current_settings"]
    assert "BTC_DEMO_LOT" in data["current_settings"]


def test_preflight_flags_missing_env_and_passes_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_env = tmp_path / ".env"
    res_missing = run_preflight_check(asset="XAU", connect_mt5=False, env_path=missing_env)
    codes_missing = {issue["code"] for issue in res_missing["issues"]}
    assert res_missing["ready"] is False
    assert "ENV_MISSING" in codes_missing

    # Configured .env with mocked connected Demo MT5 terminal passes preflight
    missing_env.write_text(
        "TRADING_MODE=DEMO\nEXECUTION_ENABLED=true\nMT5_DEMO_LOGIN=999001\nMT5_CENT_LOGIN=0\n",
        encoding="utf-8",
    )
    from src.execution import ai_trader_settings_cli as mod

    monkeypatch.setattr(mod, "MT5_AVAILABLE", True)
    monkeypatch.setattr(mod.mt5_client, "connect", lambda: {"connected": True})
    monkeypatch.setattr(
        mod.mt5_client,
        "account_info",
        {
            "login": 999001,
            "server": "Exness-MT5Trial1",
            "currency": "USD",
            "balance": 1000.0,
            "is_demo": True,
            "trade_allowed": True,
        },
    )

    res_ok = run_preflight_check(asset="XAU", connect_mt5=True, env_path=missing_env)
    assert res_ok["ready"] is True
    assert res_ok["issues"] == []

    # Real/Cent account not matching MT5_CENT_LOGIN is flagged
    monkeypatch.setattr(
        mod.mt5_client,
        "account_info",
        {
            "login": 888777,
            "server": "Exness-MT5Real1",
            "currency": "USC",
            "balance": 5000.0,
            "is_demo": False,
            "trade_allowed": True,
        },
    )
    res_cent = run_preflight_check(asset="XAU", connect_mt5=True, env_path=missing_env)
    assert res_cent["ready"] is False
    assert "CENT_ACCOUNT_NOT_WHITELISTED" in {i["code"] for i in res_cent["issues"]}
