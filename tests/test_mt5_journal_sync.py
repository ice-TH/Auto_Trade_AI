from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.execution import mt5_journal_sync
from src.execution.order_registry import classify_setup
from src.storage.models import Base, JournalTradeModel, PortfolioModel


def test_sync_includes_deposits_older_than_days_back():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()

    port = PortfolioModel(
        id="port_cent",
        name="Cent",
        account_login="160219615",
        initial_capital=1000.0,
        currency="USC",
        risk_per_trade_percent=1.0,
    )
    db.add(port)
    db.commit()

    old_deposit = SimpleNamespace(type=2, symbol="", profit=1500.0, entry=0)
    new_deposit = SimpleNamespace(type=2, symbol="", profit=2000.0, entry=0)

    def fake_history_deals_get(date_from, date_to):
        # Simulate MT5 returning only recent deposit for 30-day window,
        # and both deposits when queried from inception (2015-01-01).
        if date_from <= datetime(2016, 1, 1):
            return [old_deposit, new_deposit]
        return [new_deposit]

    fake_mt5 = SimpleNamespace(
        initialize=lambda: True,
        account_info=lambda: SimpleNamespace(login=160219615, currency="USC", balance=3500.0),
        history_deals_get=fake_history_deals_get,
    )

    with patch.object(mt5_journal_sync, "mt5", fake_mt5):
        res = mt5_journal_sync.sync_mt5_deals_to_portfolio("port_cent", db, days_back=30)

    db.refresh(port)
    assert res["status"] == "SUCCESS"
    assert port.initial_capital == 3500.0
    db.close()


def test_sync_repairs_setup_from_entry_deal_and_version_changelog():
    assert classify_setup("AITrader LMT [2.0R] v4", None) == "AI Trader LMT v4"
    assert classify_setup("AITrader LMT [2.0R]", datetime(2026, 12, 1, 5, 45, tzinfo=timezone.utc)) == "AI Trader LMT v3*"

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()

    port = PortfolioModel(
        id="port_cent",
        name="Cent",
        account_login="160219615",
        initial_capital=3500.0,
        currency="USC",
        risk_per_trade_percent=1.0,
    )
    db.add(port)
    existing = JournalTradeModel(
        portfolio_id="port_cent",
        trade_no=1,
        trade_date=datetime(2026, 12, 1, 5, 44, tzinfo=timezone.utc),
        symbol="XAUUSD",
        direction="SELL",
        risk_usd=35.0,
        total_pnl=-60.2,
        r_multiple=-1.72,
        setup="MT5 Execution",
        outcome="L",
        comment="Exit: [sl 3626.75] | SL: 0.0 | TP: 0.0",
        mt5_ticket=999001,
    )
    db.add(existing)
    db.commit()

    entry_ts = int(datetime(2026, 12, 1, 5, 40, tzinfo=timezone.utc).timestamp())
    close_ts = int(datetime(2026, 12, 1, 5, 44, tzinfo=timezone.utc).timestamp())
    entry_deal = SimpleNamespace(
        ticket=999000, position_id=888000, order=888000,
        symbol="XAUUSDc", entry=0, type=1, price=3622.0, volume=0.12,
        profit=0.0, swap=0.0, commission=0.0, time=entry_ts,
        comment="AITrader LMT [2.0R]",
    )
    close_deal = SimpleNamespace(
        ticket=999001, position_id=888000, order=888001,
        symbol="XAUUSDc", entry=1, type=0, price=3626.75, volume=0.12,
        profit=-60.2, swap=0.0, commission=0.0, time=close_ts,
        comment="[sl 3626.75000]",
    )
    closing_order = SimpleNamespace(sl=0.0, tp=0.0, comment="[sl 3626.75000]", type=1)

    fake_mt5 = SimpleNamespace(
        initialize=lambda: True,
        account_info=lambda: SimpleNamespace(login=160219615, currency="USC", balance=3500.0),
        history_deals_get=lambda d1, d2: [entry_deal, close_deal],
        history_orders_get=lambda ticket=None: [closing_order],
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        order_calc_profit=lambda *a: None,
    )

    with patch.object(mt5_journal_sync, "mt5", fake_mt5), patch.object(mt5_journal_sync, "load_audit", return_value={}):
        res = mt5_journal_sync.sync_mt5_deals_to_portfolio("port_cent", db, days_back=7)

    db.refresh(existing)
    assert res["status"] == "SUCCESS"
    assert existing.setup == "AI Trader LMT v3*"
    db.close()
