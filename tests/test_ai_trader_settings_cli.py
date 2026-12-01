"""Tests for AI Trader settings CLI (`src/execution/ai_trader_settings_cli.py`)."""

import json
from pathlib import Path

import pytest

from src.execution.ai_trader_settings_cli import (
    get_settings_snapshot,
    main,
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
