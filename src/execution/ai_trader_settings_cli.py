"""
AI Trader Settings CLI — Inspect and update `.env` configuration for AI Trader Mode.
Used by `/setting-ai-trader` workflow so anyone cloning the repo can view current
settings and interactively configure MT5 account, lot sizes, and risk limits.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import Settings, settings
from src.execution.mt5_client import mt5_client

ENV_PATH = PROJECT_ROOT / ".env"
ENV_EXAMPLE_PATH = PROJECT_ROOT / ".env.example"

ALLOWED_ENV_KEYS = {
    "TRADING_MODE",
    "EXECUTION_ENABLED",
    "DATA_SOURCE",
    "MT5_PATH",
    "MT5_LOGIN",
    "MT5_PASSWORD",
    "MT5_SERVER",
    "MT5_DEMO_LOGIN",
    "MT5_CENT_LOGIN",
    "XAU_DEMO_LOT",
    "XAU_CENT_LOT",
    "XAU_CENT_SYMBOL",
    "BTC_DEMO_LOT",
    "XAU_MAX_SPREAD_USD",
    "BTC_MAX_SPREAD_USD",
    "MIN_RISK_REWARD_RATIO",
    "RISK_PER_TRADE_PERCENT",
    "MAX_DAILY_LOSS_PERCENT",
}


def get_settings_snapshot(connect_mt5: bool = True, env_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return current `.env` status, live MT5 account info, and effective AI Trader settings."""
    target_env = env_path or ENV_PATH
    live_mt5: Dict[str, Any] = {"connected": False}
    if connect_mt5:
        try:
            conn = mt5_client.connect()
            if conn.get("connected"):
                acc = mt5_client.account_info or {}
                live_mt5 = {
                    "connected": True,
                    "login": acc.get("login"),
                    "server": acc.get("server"),
                    "currency": acc.get("currency"),
                    "balance": acc.get("balance"),
                    "is_demo": acc.get("is_demo"),
                }
            else:
                live_mt5 = {"connected": False, "error": conn.get("error")}
        except Exception as exc:
            live_mt5 = {"connected": False, "error": str(exc)}

    active = Settings(_env_file=str(target_env)) if target_env.exists() else settings
    return {
        "env_file": {
            "path": str(target_env),
            "exists": target_env.exists(),
        },
        "live_mt5": live_mt5,
        "current_settings": {
            "TRADING_MODE": active.trading_mode,
            "EXECUTION_ENABLED": active.execution_enabled,
            "DATA_SOURCE": active.data_source,
            "MT5_PATH": active.mt5_path,
            "MT5_LOGIN": active.mt5_login,
            "MT5_PASSWORD": "***" if active.mt5_password else "(empty - uses logged-in MT5 terminal)",
            "MT5_SERVER": active.mt5_server,
            "MT5_DEMO_LOGIN": active.mt5_demo_login,
            "MT5_CENT_LOGIN": active.mt5_cent_login,
            "XAU_DEMO_LOT": active.xau_demo_lot,
            "XAU_CENT_LOT": active.xau_cent_lot,
            "XAU_CENT_SYMBOL": active.xau_cent_symbol,
            "BTC_DEMO_LOT": active.btc_demo_lot,
            "XAU_MAX_SPREAD_USD": active.xau_max_spread_usd,
            "BTC_MAX_SPREAD_USD": active.btc_max_spread_usd,
            "MIN_RISK_REWARD_RATIO": active.min_risk_reward_ratio,
            "RISK_PER_TRADE_PERCENT": active.risk_per_trade_percent,
            "MAX_DAILY_LOSS_PERCENT": active.max_daily_loss_percent,
        },
        "needs_setup": (not target_env.exists()),
    }


def update_env_values(
    updates: Dict[str, str],
    env_path: Optional[Path] = None,
    example_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create or update `.env` safely for allowed AI Trader configuration keys."""
    target_env = env_path or ENV_PATH
    source_example = example_path or ENV_EXAMPLE_PATH

    clean_updates: Dict[str, str] = {}
    for raw_k, raw_v in updates.items():
        key = str(raw_k).strip().upper()
        if key not in ALLOWED_ENV_KEYS:
            raise ValueError(f"Unsupported setting key: {key}")
        clean_updates[key] = str(raw_v).strip()

    if target_env.exists():
        lines = target_env.read_text(encoding="utf-8").splitlines()
    elif source_example.exists():
        lines = source_example.read_text(encoding="utf-8").splitlines()
    else:
        lines = []

    seen = set()
    new_lines: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        k = stripped.split("=", 1)[0].strip().upper()
        if k in clean_updates:
            new_lines.append(f"{k}={clean_updates[k]}")
            seen.add(k)
        else:
            new_lines.append(line)

    for k, v in clean_updates.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")

    target_env.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return {
        "updated_keys": sorted(clean_updates.keys()),
        "env_path": str(target_env),
    }


def _parse_kv_pairs(pairs: List[str]) -> Dict[str, str]:
    parsed: Dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"Invalid KEY=VALUE pair: {item}")
        k, v = item.split("=", 1)
        parsed[k.strip().upper()] = v.strip()
    return parsed


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and configure AI Trader settings (.env)")
    sub = parser.add_subparsers(dest="command", required=True)

    show_p = sub.add_parser("show", help="Show current .env, MT5 connection, and AI Trader settings")
    show_p.add_argument("--no-mt5", action="store_true", help="Skip live MT5 connection check")

    set_p = sub.add_parser("set", help="Set one or more KEY=VALUE pairs in .env")
    set_p.add_argument("--pair", action="append", required=True, help="KEY=VALUE pair (repeatable)")

    args = parser.parse_args(argv)
    if args.command == "show":
        out = get_settings_snapshot(connect_mt5=not args.no_mt5)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.command == "set":
        updates = _parse_kv_pairs(args.pair)
        res = update_env_values(updates)
        snapshot = get_settings_snapshot(connect_mt5=False)
        print(json.dumps({"update": res, "snapshot": snapshot}, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
