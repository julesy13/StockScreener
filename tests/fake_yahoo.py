"""Stand-in for Yahoo with made-up stocks, so tests need no network.

`python tests/fake_yahoo.py` starts the dashboard on this data (for UI work offline).
"""
import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeResponse:
    ok, status_code, text = True, 200, ""

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class FakeYahoo:
    """Same methods as app._YahooSession. Change the attributes to simulate a new day
    or a failure."""
    _s = object()

    def __init__(self, n=2000, market_time=None):
        self.market_time = market_time or time.time()
        self.fail_extras, self.fail_offset = set(), None
        self.screens_sent, self.extras_calls = [], 0
        self.stocks = {}
        for i in range(n):
            self.add(f"T{i:04d}", cap=(n - i) * 1e9, margin=(i % 50), year=(i % 100) - 20)

    def add(self, sym, cap=1e9, margin=10.0, year=5.0, target=120.0, rec="buy", sector="Technology",
            earnings=None, history=()):
        self.stocks[sym] = dict(cap=cap, margin=margin, year=year, target=target, rec=rec, sector=sector,
                                earnings=earnings or time.time() + 40 * 86400, history=list(history))

    def _quote(self, sym):
        s = self.stocks[sym]
        return {"symbol": sym, "shortName": f"{sym} Inc.", "quoteType": "EQUITY",
                "regularMarketPrice": 100.0, "regularMarketChangePercent": s.get("day", 1.0),
                "regularMarketTime": self.market_time, "marketCap": s["cap"], "trailingPE": 20.0,
                "forwardPE": 18.0, "epsTrailingTwelveMonths": 5.0, "averageDailyVolume3Month": 2e6,
                "regularMarketVolume": 2e6, "fiftyTwoWeekHigh": 120.0, "fiftyTwoWeekLow": 60.0,
                "fiftyTwoWeekChangePercent": s["year"], "earningsTimestamp": s["earnings"]}

    def _init(self):
        pass

    def get_quotes(self, symbols):
        out = [self._quote(s) for s in symbols if s in self.stocks]
        if "^GSPC" in symbols:
            out.append({"symbol": "^GSPC", "regularMarketPrice": 7000.0, "marketState": "CLOSED",
                        "regularMarketTime": self.market_time})
        return out

    def post_screener(self, payload):
        self.screens_sent.append(payload)
        off, size = payload["offset"], payload["size"]
        if self.fail_offset is not None and off >= self.fail_offset:
            raise ConnectionError("simulated")
        syms = sorted(self.stocks, key=lambda s: -self.stocks[s]["cap"])
        return FakeResponse({"finance": {"result": [{
            "total": len(syms), "quotes": [self._quote(s) for s in syms[off:off + size]]}]}})

    def get_json(self, url, params=None):
        if "quoteSummary" not in url:
            raise ConnectionError("not simulated")
        sym = url.rsplit("/", 1)[1]
        self.extras_calls += 1
        if sym in self.fail_extras or sym not in self.stocks:
            raise ConnectionError("simulated")
        s = self.stocks[sym]
        return {"quoteSummary": {"result": [{
            "financialData": {"operatingMargins": s["margin"] / 100, "grossMargins": 0.5,
                              "revenueGrowth": 0.2, "freeCashflow": 5e8, "totalDebt": 1e9,
                              "debtToEquity": 40.0, "targetMeanPrice": s["target"],
                              "recommendationKey": s["rec"], "financialCurrency": "USD"},
            "defaultKeyStatistics": {"enterpriseToEbitda": 12.0},
            "summaryProfile": {"sector": s["sector"]},
            "calendarEvents": {"earnings": {"earningsDate": [s["earnings"]]}},
            "upgradeDowngradeHistory": {"history": s["history"]}}]}}


def fake_download(symbols, period="1y", interval="1d", **_kw):
    symbols = [symbols] if isinstance(symbols, str) else list(symbols)
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=252)
    data = {}
    for s in symbols:
        rng = np.random.default_rng(sum(map(ord, s)))
        path = np.cumprod(1 + rng.normal(0, 0.015, len(idx)))
        data[("Close", s)] = path / path[-1] * 100
    return pd.DataFrame(data, index=idx)


def install(app, yahoo, set_attr=setattr):
    set_attr(app, "_yahoo", yahoo)
    set_attr(app.yf, "download", fake_download)


if __name__ == "__main__":
    import app
    fake = FakeYahoo()
    now = time.time()
    for i, sym in enumerate(app.followed_tickers()):
        fake.add(sym, cap=5e10, earnings=now + (i * 3 + 1) * 86400, history=[
            {"epochGradeDate": now - 3600, "firm": "Example Research", "toGrade": "Buy",
             "fromGrade": "Hold" if i % 3 else "Buy", "action": "up" if i % 3 else "main",
             "currentPriceTarget": 130, "priorPriceTarget": 110}] if i % 2 else ())
        fake.stocks[sym]["day"] = (-1) ** i * i * 1.3
    install(app, fake)
    app.app.run(port=int(os.environ.get("PORT", 8050)))
