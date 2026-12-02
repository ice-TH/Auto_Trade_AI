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
    
    # Trading & Risk Controls (Defaults based on user agreement)
    trading_mode: str = "LIVE"  # READ_ONLY, DEMO, LIVE
    execution_enabled: bool = True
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
    mt5_demo_login: int = 434552387
    mt5_cent_login: int = 160219615
    xau_demo_lot: float = 0.01
    xau_cent_lot: float = 0.12
    xau_cent_symbol: str = "XAUUSDc"
    btc_demo_lot: float = 0.01
    xau_max_spread_usd: float = 0.40
    btc_max_spread_usd: float = 18.0

    # Strategy Versioning & Telemetry (Phase 1)
    strategy_version: str = "v20261202-3"  # Format: vYYYYMMDD-n
    enable_trade_telemetry: bool = True

    # Risk-Based Lot Sizing Hard Gate (Phase 2)
    enable_risk_based_lot_sizing: bool = True
    xau_target_risk_pct: float = 2.00  # Adjusted from 2.81% to 2.00% for better drawdown control
    xau_max_lot: float = 0.24  # 2x legacy Cent lot (0.12); Demo remains capped at xau_demo_lot (0.01)

    # Quantitative Market Regime Filter (Phase 3 — Advisory Only, unvalidated initial defaults)
    enable_regime_filter: bool = True
    regime_enforcement: str = "off"  # "off" = advisory only (never blocks orders)
    regime_trend_adx_min: float = 25.0
    regime_trend_chop_max: float = 50.0
    regime_chop_adx_max: float = 20.0
    regime_chop_index_min: float = 61.8

    # Post-+1R Trade Management Telemetry & AI Tools (Phase 4 — Auto BE +1.0R unchanged, tools manual/AI-only)
    enable_open_position_mfe_tracking: bool = True
    enable_post_1r_tools: bool = True
    trail_sl_min_buffer_usd: float = 0.15

settings = Settings()
STRATEGY_VERSION: str = settings.strategy_version

# Ensure directories exist
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.screenshots_dir.mkdir(parents=True, exist_ok=True)
