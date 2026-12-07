from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

BASE_DIR = Path(__file__).resolve().parent.parent

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    
    # Storage
    data_dir: Path = BASE_DIR / "data_store"
    screenshots_dir: Path = BASE_DIR / "screenshots"
    database_url: str = f"sqlite:///{BASE_DIR / 'data_store' / 'autotrade.db'}"
    
    # Trading & Risk Controls (Safe neutral defaults until configured via .env)
    trading_mode: str = "READ_ONLY"  # READ_ONLY, DEMO, LIVE
    execution_enabled: bool = False
    base_capital_thb: float = 3000.0
    max_leverage: float = 5.0  # Max notional position value / Capital <= 5.0
    risk_per_trade_percent: float = 2.0
    max_daily_loss_percent: float = 5.0
    min_risk_reward_ratio: float = 1.5
    allow_overnight: bool = True
    allow_weekend: bool = True
    
    # Market Data
    data_source: str = "MOCK"  # MOCK or WEBULL_OPENAPI
    webull_app_key: str = ""
    webull_app_secret: str = ""
    webull_api_endpoint: str = "https://api.webull.com"
    
    # MetaTrader 5
    mt5_path: str = r"C:\Program Files\MetaTrader 5 EXNESS\terminal64.exe"
    mt5_login: int = 0
    mt5_password: str = ""
    mt5_server: str = "Exness-MT5Trial1"

    # AI Trader Account & Lot Configuration (Mode 2)
    mt5_demo_login: int = 0
    mt5_cent_login: int = 0
    xau_demo_lot: float = 0.01
    xau_cent_lot: float = 0.12
    xau_cent_symbol: str = "XAUUSDc"
    btc_demo_lot: float = 0.01
    xau_max_spread_usd: float = 0.40
    btc_max_spread_usd: float = 18.0

    # Strategy Versioning & Telemetry (Phase 1)
    strategy_version: str = "v20261207-2"  # Format: vYYYYMMDD-n
    enable_trade_telemetry: bool = True

    # Risk-Based Lot Sizing Hard Gate (Phase 2)
    enable_risk_based_lot_sizing: bool = True
    xau_target_risk_pct: float = 2.00  # Adjusted from 2.81% to 2.00% for better drawdown control
    xau_max_lot: float = 0.24  # 2x legacy Cent lot (0.12); Demo remains capped at xau_demo_lot (0.01)

    # Quantitative Market Regime Filter (Phase 3 — Advisory; backtest proved hard chop-blocking cuts profitable Golden Zone bounces)
    enable_regime_filter: bool = True
    regime_enforcement: str = "off"  # "off" | "filter_chop" | "block_chop"
    regime_trend_adx_min: float = 25.0
    regime_trend_chop_max: float = 50.0
    regime_chop_adx_max: float = 20.0
    regime_chop_index_min: float = 61.8

    # Limit-First Execution, Session & Exit Tuning (v20261207-2 — 4000-bar MT5 BE Sweep Validated)
    xau_be_trigger_r: float = 1.00           # Auto Break-Even trigger (tuned back to 1.00R from 1.25R; 4000-bar backtest showed 1.00R cuts full SL hits & MaxDD)
    xau_profit_wakeup_r: float = 1.25        # Radar wakeup milestone while holding position for partial/trail decisions
    xau_trend_max_rr: float = 2.50           # Allow up to 2.5R TP target during TREND regime (backtest: PF 0.75 -> 0.99)
    xau_asian_filter_enabled: bool = True    # Require Golden Zone / H1 RR on M15/H1 zones during Asian/Off-hours (backtest: MaxDD 6.96R -> 5.00R)

    # Post-+1R Trade Management Telemetry & AI Tools (Phase 4)
    enable_open_position_mfe_tracking: bool = True
    enable_post_1r_tools: bool = True
    trail_sl_min_buffer_usd: float = 0.15

settings = Settings()
STRATEGY_VERSION: str = settings.strategy_version

# Ensure directories exist
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.screenshots_dir.mkdir(parents=True, exist_ok=True)
