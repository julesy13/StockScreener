import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module            # noqa: E402
import history                      # noqa: E402
import screens                      # noqa: E402
from fake_yahoo import FakeYahoo, install   # noqa: E402


@pytest.fixture(autouse=True)
def own_files(tmp_path, monkeypatch):
    """Tests never touch the real history, screens or watchlists."""
    monkeypatch.setattr(history, "DB_FILE", str(tmp_path / "history.db"))
    monkeypatch.setattr(screens, "SCREENS_FILE", str(tmp_path / "screens.json"))
    monkeypatch.setattr(app_module, "WATCHLISTS_FILE", str(tmp_path / "watchlists.json"))
    monkeypatch.setattr(app_module, "load_tickers", lambda: ["AAA", "BBB"])


@pytest.fixture
def app(monkeypatch):
    for cache in ("_hist_cache", "_fund_cache", "_change_analyst"):
        monkeypatch.setattr(app_module, cache, {})
    return app_module


@pytest.fixture
def yahoo(app, monkeypatch):
    fake = FakeYahoo()
    install(app, fake, monkeypatch.setattr)
    return fake
