"""Pytest session fixtures so tests pass cleanly on fresh clones without a local `.env`."""

import pytest

from config.settings import settings


@pytest.fixture(autouse=True, scope="session")
def _ensure_test_account_defaults():
    """Populate mock account IDs in-memory during pytest when running without local `.env`."""
    orig_demo = settings.mt5_demo_login
    orig_cent = settings.mt5_cent_login
    if settings.mt5_demo_login == 0:
        settings.mt5_demo_login = 434552387
    if settings.mt5_cent_login == 0:
        settings.mt5_cent_login = 160219615
    try:
        yield
    finally:
        settings.mt5_demo_login = orig_demo
        settings.mt5_cent_login = orig_cent
