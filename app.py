import io
import json
import os
import re
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import pandas as pd
import requests
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
from dash import (Dash, dcc, html, dash_table, Input, Output, State,
                  callback_context, no_update, ALL)
from dash.dash_table.Format import Format, Scheme, Sign, Symbol
import yfinance as yf

import history
import screens
from screener import load_tickers
from lessons import LESSONS, LESSON_BY_ID, TRACKS

SCRIPT_DIR      = os.path.dirname(os.path.abspath(__file__))
WATCHLISTS_FILE = os.path.join(SCRIPT_DIR, "watchlists.json")

# ── Design tokens (mirrors assets/style.css) ─────────────────────────────────
BG        = "#f4eae2"     # "Fuji morning" gradient top (cream)
SURFACE   = "#ffffff"
SURFACE_2 = "#f5f6f9"
SURFACE_3 = "#eceff4"
BORDER    = "#e1e5ed"
GRID      = "#eef0f4"
TEXT      = "#1a2133"
MUTED     = "#5b6479"
SUBTLE    = "#868ea2"
ACCENT    = "#3e5079"     # gradient bottom (navy)
GREEN     = "#0a8754"
RED       = "#d6334a"
AMBER     = "#a86200"
FONT      = "Inter, -apple-system, 'Segoe UI', Roboto, system-ui, sans-serif"

# readable on white; first four = S&P 500, Nasdaq, Dow, Russell
CHART_COLORS = [
    "#3e63dd", "#f08c00", "#7048e8", "#0ca678", "#d6336c", "#1098ad",
    "#e8590c", "#5c940d", "#ae3ec9", "#1c7ed6", "#c2255c", "#2b8a3e",
]

# ── Market constants ──────────────────────────────────────────────────────────
MARKET_INDICES = [
    {"symbol": "^GSPC", "name": "S&P 500"},
    {"symbol": "^IXIC", "name": "Nasdaq"},
    {"symbol": "^DJI",  "name": "Dow Jones"},
    {"symbol": "^RUT",  "name": "Russell 2000"},
    {"symbol": "^VIX",  "name": "VIX"},
    {"symbol": "^TNX",  "name": "10-Yr Yield"},
    {"symbol": "CL=F",     "name": "WTI Crude"},
    {"symbol": "GC=F",     "name": "Gold"},
    {"symbol": "BTC-USD",  "name": "Bitcoin"},
    {"symbol": "DX-Y.NYB", "name": "US Dollar"},
]
CHART_INDICES = ["^GSPC", "^IXIC", "^DJI", "^RUT"]

# label, Yahoo screener sector name, SPDR sector ETF
SECTORS = [
    ("Technology",       "Technology",             "XLK"),
    ("Financials",       "Financial Services",     "XLF"),
    ("Health Care",      "Healthcare",             "XLV"),
    ("Communication",    "Communication Services", "XLC"),
    ("Cons. Discretionary", "Consumer Cyclical",   "XLY"),
    ("Industrials",      "Industrials",            "XLI"),
    ("Cons. Staples",    "Consumer Defensive",     "XLP"),
    ("Energy",           "Energy",                 "XLE"),
    ("Utilities",        "Utilities",              "XLU"),
    ("Real Estate",      "Real Estate",            "XLRE"),
    ("Materials",        "Basic Materials",        "XLB"),
]
SECTOR_ETF = {yahoo: etf for _, yahoo, etf in SECTORS}

PERIOD_OPTIONS = [{"label": p, "value": p} for p in ["1D", "1W", "1M", "3M", "6M", "1Y"]]

# ── Yahoo Finance session with crumb auth ─────────────────────────────────────
class _YahooSession:
    def __init__(self):
        self._s     = None
        self._crumb = None
        self._lock  = threading.Lock()
        self._gen   = 0         # number of sign-in attempts so far
        self._fails = 0         # attempts in a row that gave no crumb
        self._tried = 0.0

    def ready(self):
        """Sign in on first use. Tabs and background work start together, so lock it."""
        with self._lock:
            if self._s is None:
                self._sign_in()

    def _sign_in(self):
        self._init()
        self._gen  += 1
        self._tried = time.time()
        self._fails = 0 if self._crumb else self._fails + 1

    def _renew(self, gen: int):
        """New crumb after a 401. Many threads get the 401 together, and too many sign-ins
        make Yahoo block us: one attempt serves all of them. After 3 failures in a row,
        try only once a minute and let the requests fail at once."""
        with self._lock:
            if gen != self._gen:
                return                       # another thread already did it
            wait = self._tried + (5 if self._fails < 3 else 60) - time.time()
            if wait > 0 and self._fails >= 3:
                return
            time.sleep(max(0, wait if self._fails else 0))
            self._sign_in()

    def _init(self):
        s = requests.Session()
        s.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        try:
            s.get("https://finance.yahoo.com/", timeout=10, allow_redirects=True)
        except Exception:
            pass
        try:
            r = s.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=10)
            self._crumb = r.text.strip() if r.status_code == 200 else None
        except Exception:
            self._crumb = None
        self._s = s

    def post_screener(self, payload: dict) -> requests.Response:
        self.ready()
        gen = self._gen
        crumb = self._crumb
        params = {"crumb": crumb, "lang": "en-US", "region": "US"} if crumb else {}
        resp = self._s.post(
            "https://query1.finance.yahoo.com/v1/finance/screener",
            json=payload, params=params, timeout=15,
        )
        if resp.status_code == 401:
            self._renew(gen)
            params = {"crumb": self._crumb, "lang": "en-US", "region": "US"} if self._crumb else {}
            resp = self._s.post(
                "https://query1.finance.yahoo.com/v1/finance/screener",
                json=payload, params=params, timeout=15,
            )
        return resp

    def get_json(self, url: str, params: dict | None = None) -> dict:
        self.ready()
        gen = self._gen
        p, crumb = dict(params or {}), self._crumb
        if crumb:
            p["crumb"] = crumb
        resp = self._s.get(url, params=p, timeout=15)
        if resp.status_code == 401:
            self._renew(gen)
            if self._crumb:
                p["crumb"] = self._crumb
            resp = self._s.get(url, params=p, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def get_quotes(self, symbols: list) -> list:
        out = []
        for i in range(0, len(symbols), 50):
            chunk = symbols[i:i + 50]
            try:
                data = self.get_json("https://query1.finance.yahoo.com/v7/finance/quote",
                                     {"symbols": ",".join(chunk)})
                out.extend(data.get("quoteResponse", {}).get("result", []) or [])
            except Exception as e:
                print(f"Yahoo quote error: {e}")
        return out

_yahoo = _YahooSession()

# ── Yahoo screener ────────────────────────────────────────────────────────────
US_EXCHANGES = ["NMS", "NGM", "NCM", "NYQ"]   # NASDAQ tiers + NYSE


def yahoo_screen(operands: list, max_results: int = 500) -> pd.DataFrame:
    """US stocks matching `operands`, largest first. `.attrs` on the result: "total"
    (matches at Yahoo), "complete" (False if a page failed) and "error" (HTTP code)."""
    complete, error = True, None
    base = [
        {"operator": "EQ", "operands": ["region", "us"]},
        {"operator": "EQ", "operands": ["quoteType", "EQUITY"]},
        {"operator": "OR", "operands": [{"operator": "EQ", "operands": ["exchange", e]}
                                        for e in US_EXCHANGES]},
    ]
    all_quotes, total = [], 0
    batch = 250
    for offset in range(0, max_results, batch):
        payload = {
            "offset": offset,
            "size": min(batch, max_results - offset),
            "sortField": "intradaymarketcap",
            "sortType": "DESC",
            "quoteType": "EQUITY",
            "query": {"operator": "AND", "operands": base + operands},
            "userId": "",
            "userIdType": "guid",
        }
        try:
            resp = _yahoo.post_screener(payload)
            if not resp.ok:
                error = resp.status_code
                print(f"Yahoo screener {resp.status_code}: {resp.text[:300]}", flush=True)
                resp.raise_for_status()
            result = resp.json().get("finance", {}).get("result") or []
            if not result:
                break
            chunk  = result[0]
            quotes = chunk.get("quotes", [])
            total  = chunk.get("total", 0)
            all_quotes.extend(quotes)
            if offset + batch >= total or not quotes:
                break
        except Exception as e:
            print(f"Yahoo screener: {e}")
            complete = False
            break

    if not all_quotes:
        out = pd.DataFrame()
        out.attrs.update(total=total, complete=complete, error=error)
        return out

    # prices move while the pages load, so a stock can appear on two of them
    df = pd.DataFrame(all_quotes).drop_duplicates("symbol").reset_index(drop=True)
    rename = {
        "symbol": "Ticker", "shortName": "Company",
        "regularMarketPrice": "Price", "regularMarketChangePercent": "1D %",
        "marketCap": "Market Cap", "trailingPE": "P/E", "forwardPE": "Fwd P/E",
        "epsTrailingTwelveMonths": "EPS",
        "averageDailyVolume3Month": "Avg Volume", "regularMarketVolume": "Volume",
        "fiftyTwoWeekHigh": "52W High", "fiftyTwoWeekLow": "52W Low",
        "fiftyTwoWeekChangePercent": "1Y %",
        "earningsTimestamp": "Earnings",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    # drop preferred shares / depositary preferreds (e.g. JPM-PC); keep class shares like BRK-B
    df = df[~df["Ticker"].astype(str).str.contains(r"-P[A-Z]*$", regex=True)].reset_index(drop=True)
    if {"Price", "52W High", "52W Low"} <= set(df.columns):
        rng = (df["52W High"] - df["52W Low"]).where(lambda r: r > 0)
        df["52W Pos %"] = (df["Price"] - df["52W Low"]) / rng * 100
    keep = ["Ticker", "Company", "Price", "1D %", "1Y %", "Market Cap", "P/E", "Fwd P/E",
            "EPS", "Avg Volume", "Volume", "52W High", "52W Low", "52W Pos %", "Earnings"]
    out = df[[c for c in keep if c in df.columns]].copy()
    out.attrs.update(total=total, complete=complete, error=error)
    return out


# Filter definitions: id, label, unit, group, Yahoo screener field, scale, local column.
# Fields with a Yahoo field are applied server-side for "All US stocks"; the rest are
# applied locally when the column exists in the results (else watchlist-only).
FILTERS = [
    ("pe",     "P/E (TTM)",       "",   "Valuation",              "peratio.lasttwelvemonths",                      1,   "P/E"),
    ("fpe",    "Forward P/E",     "",   "Valuation",              None,                                            1,   "Fwd P/E"),
    ("peg",    "PEG (5Y)",        "",   "Valuation",              "pegratio_5y",                                   1,   "PEG"),
    ("eps",    "EPS (TTM)",       "$",  "Valuation",              "basicepscontinuingoperations.lasttwelvemonths", 1,   "EPS"),
    ("evebitda", "EV / EBITDA",   "",   "Valuation",              None,                                            1,   "EV/EBITDA"),
    # quarterly growth vs a year ago, the same definition as the displayed column
    ("revgr",  "Revenue growth",  "%",  "Growth & profitability", "quarterlyrevenuegrowth.quarterly",              1,   "Rev Growth %"),
    ("gmargin", "Gross margin",   "%",  "Growth & profitability", None,                                            1,   "Gross Margin %"),
    ("omargin", "Operating margin", "%", "Growth & profitability", None,                                           1,   "Op Margin %"),
    ("margin", "Net margin",      "%",  "Growth & profitability", None,                                            1,   "Profit Margin %"),
    ("fcf",    "Free cash flow",  "$M", "Cash & debt",            None,                                            1e6, "FCF"),
    ("de",     "Debt / equity",   "%",  "Cash & debt",            None,                                            1,   "D/E %"),
    ("mcap",   "Market cap",      "$B", "Size & liquidity",       "intradaymarketcap",                             1e9, "Market Cap"),
    ("vol",    "Avg volume",      "M",  "Size & liquidity",       "avgdailyvol3m",                                 1e6, "Avg Volume"),
    ("w52",    "52-wk range position", "%", "Performance",        None,                                            1,   "52W Pos %"),
    ("p1m",    "1M change",       "%",  "Performance",            None,                                            1,   "1M %"),
    ("p3m",    "3M change",       "%",  "Performance",            None,                                            1,   "3M %"),
    ("p6m",    "6M change",       "%",  "Performance",            None,                                            1,   "6M %"),
    ("p1y",    "1Y change",       "%",  "Performance",            None,                                            1,   "1Y %"),
]
FILTER_IDS = [f[0] for f in FILTERS]
# "All US stocks": Yahoo's screener narrows the universe first, then every range is
# re-checked locally against the numbers shown in the table (Yahoo's own P/E and PEG
# fields use different definitions, so its server-side cut alone lets mismatches in).
FILTER_ALL_MAX  = 10000                 # above the number of listed US stocks: no real limit
# Some values are not in Yahoo's screener results and need one request per stock. Stocks
# that already failed another filter are skipped; this caps the rest so Yahoo does not block us.
FILTER_DEEP_MAX = 1500
FILTER_SHOW_MAX = 750                   # rows that get the display-only columns (margins...)
YAHOO_EXACT    = {"mcap", "vol"}        # server fields that equal the displayed value
PERF_FILTERS   = {"p1m": 21, "p3m": 63, "p6m": 126}

FILTER_PRESETS = {
    "large":    ("Mega caps",  {"mcap": (200, None)}),
    "value":    ("Value",      {"pe": (0, 15), "mcap": (10, None)}),
    "growth":   ("Growth",     {"revgr": (25, None), "mcap": (2, None)}),
    "momentum": ("Momentum",   {"p1y": (40, None), "mcap": (5, None)}),
}


def _to_num(v):
    """Filter box value -> float, or None when blank / not a number."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _clean_ranges(raw_mins: dict, raw_maxs: dict):
    """Parse min/max boxes; a min above its max is swapped rather than matching nothing."""
    mins, maxs = {}, {}
    for fid in FILTER_IDS:
        lo, hi = _to_num(raw_mins.get(fid)), _to_num(raw_maxs.get(fid))
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        mins[fid], maxs[fid] = lo, hi
    return mins, maxs


def _apply_local_filters(df: pd.DataFrame, mins: dict, maxs: dict, only=None):
    """Keep rows whose displayed values fall inside every set range. A row with no
    value for a filtered metric is dropped (it can't be shown to match). `only` limits
    the check to those filter ids."""
    mask, ignored = pd.Series(True, index=df.index), []
    for fid, label, _u, _g, _yfield, scale, col in FILTERS:
        lo, hi = mins.get(fid), maxs.get(fid)
        if (lo is None and hi is None) or (only is not None and fid not in only):
            continue
        if col not in df.columns:
            ignored.append(label)
            continue
        ser = pd.to_numeric(df[col], errors="coerce")
        if lo is not None:
            mask &= ser >= lo * scale
        if hi is not None:
            mask &= ser <= hi * scale
    return df[mask.fillna(False)], ignored


def build_yahoo_operands(mins: dict, maxs: dict) -> list:
    """Server-side pre-filter. Fields whose Yahoo definition differs from the displayed
    one get a widened range, so the exact local check never loses a real match."""
    ops = []
    for fid, _l, _u, _g, yfield, scale, _c in FILTERS:
        if not yfield:
            continue
        lo, hi = mins.get(fid), maxs.get(fid)
        if fid not in YAHOO_EXACT:
            lo = None if lo is None else lo - abs(lo) * 0.35 - 1
            hi = None if hi is None else hi + abs(hi) * 0.35 + 1
        if lo is not None:
            ops.append({"operator": "GT", "operands": [yfield, float(lo) * scale]})
        if hi is not None:
            ops.append({"operator": "LT", "operands": [yfield, float(hi) * scale]})
    return ops


ENRICH_KEYS = ["Sector", "Industry", "Rev Growth %", "Profit Margin %", "Gross Margin %",
               "Op Margin %", "PEG", "EV/EBITDA", "FCF", "Cash", "Debt", "D/E %"]


def _add_extras(df: pd.DataFrame):
    """Add profile and fundamental columns, one request per stock (cached).
    Returns (df, tickers whose request failed)."""
    tickers = df["Ticker"].tolist()
    _yahoo.ready()
    with ThreadPoolExecutor(max_workers=16) as pool:
        extras = list(pool.map(_fetch_fund_extra, tickers))
    df = df.copy()
    for k in ENRICH_KEYS:
        df[k] = [e.get(k) for e in extras]
    return df, {t for t, e in zip(tickers, extras) if not e}


def _add_perf(df: pd.DataFrame):
    """Add 1W-6M performance columns. Returns (df, tickers without a price history)."""
    tickers = df["Ticker"].tolist()
    hists = get_histories_1y(tickers)
    df = df.copy()
    for label, n in (("1W %", 5), ("1M %", 21), ("3M %", 63), ("6M %", 126)):
        df[label] = [_pct_back(hists.get(t), n) for t in tickers]
    return df, {t for t in tickers if t not in hists}


@dataclass
class ScreenResult:
    df: pd.DataFrame
    total: int = 0                      # stocks looked at
    unknown: set = field(default_factory=set)   # candidates that could not be checked
    over_cap: int = 0                   # of those, how many were above FILTER_DEEP_MAX
    ignored: list = field(default_factory=list)
    complete: bool = True               # False: Yahoo did not return the whole list
    error: int | None = None            # HTTP code, if Yahoo refused the request


def run_screen(rules: dict, display: bool = True) -> ScreenResult:
    """Run a screen (see screens.make_rules). `display` also loads columns that no filter
    needs, for the results table."""
    mins, maxs, sectors = rules["mins"], rules["maxs"], rules["sectors"]
    active = [f for f in FILTER_IDS if f in mins or f in maxs]

    if rules["universe"] == "watchlist":
        tickers = rules["tickers"] or load_tickers()
        df = pd.DataFrame(fetch_fundamentals(tickers))
        if df.empty:
            return ScreenResult(df, total=len(tickers), complete=False)
        found = set(df["Ticker"])
        unknown = {t for t in tickers if t not in found or not _fund_cache.get(t)}
        if sectors:
            df = df[df["Sector"].isin(sectors)] if "Sector" in df else df.iloc[0:0]
        df, ignored = _apply_local_filters(df, mins, maxs)
        return ScreenResult(df, total=len(tickers), unknown=unknown - set(df["Ticker"]),
                            ignored=ignored)

    ops = build_yahoo_operands(mins, maxs)
    if sectors:
        ops.append({"operator": "OR", "operands": [{"operator": "EQ", "operands": ["sector", x]}
                                                   for x in sectors]})
    # without filters every US stock matches: list only the largest ones
    raw = yahoo_screen(ops, max_results=FILTER_ALL_MAX if ops or active else FILTER_SHOW_MAX)
    res = ScreenResult(raw, total=raw.attrs["total"], complete=raw.attrs["complete"],
                       error=raw.attrs["error"])
    if raw.empty:
        return res

    # 1. filters on values that came with the list: free, so every candidate is checked
    cheap = [f[0] for f in FILTERS if f[0] in active and f[6] in raw.columns]
    df, _ = _apply_local_filters(raw, mins, maxs, only=cheap)
    # 2. filters that need more requests: only for the stocks that are left
    perf  = [f for f in active if f in PERF_FILTERS]
    extra = [f for f in active if f not in cheap and f not in perf]
    if perf or extra:
        beyond = set(df["Ticker"].iloc[FILTER_DEEP_MAX:])
        res.over_cap, res.unknown = len(beyond), beyond
        df = df.iloc[:FILTER_DEEP_MAX]
    for ids, add in ((perf, _add_perf), (extra, _add_extras)):
        if ids and not df.empty:
            df, failed = add(df)
            res.unknown = res.unknown | failed
            df, ignored = _apply_local_filters(df, mins, maxs, only=ids)
            res.ignored += ignored
    if display and not df.empty:
        head, _ = _add_extras(df.iloc[:FILTER_SHOW_MAX])
        df = pd.concat([head, df.iloc[FILTER_SHOW_MAX:]]) if len(df) > FILTER_SHOW_MAX else head
    res.df = df
    return res

# ── Market snapshot (bulk yf.download) ───────────────────────────────────────
def fetch_market_snapshot():
    all_syms = [x["symbol"] for x in MARKET_INDICES] + [etf for *_, etf in SECTORS]
    hist_df  = pd.DataFrame()
    try:
        raw = yf.download(all_syms, period="1y", progress=False, auto_adjust=True)
        if isinstance(raw.columns, pd.MultiIndex):
            level0 = raw.columns.get_level_values(0).unique()
            key    = "Close" if "Close" in level0 else (level0[0] if len(level0) else None)
            hist_df = raw[key] if key else pd.DataFrame()
        elif "Close" in raw.columns:
            hist_df = raw[["Close"]].rename(columns={"Close": all_syms[0]})
    except Exception as e:
        print(f"Market download error: {e}")

    def chg(ser, n):
        return float((ser.iloc[-1] / ser.iloc[-1 - n] - 1) * 100) if len(ser) > n else None

    rows = {}
    for sym in all_syms:
        try:
            ser = (hist_df[sym].dropna()
                   if (not hist_df.empty and sym in hist_df.columns)
                   else pd.Series(dtype=float))
            if len(ser) == 0:
                rows[sym] = {}
                continue
            rows[sym] = {
                "price": float(ser.iloc[-1]),
                "chg":   float(ser.iloc[-1] - ser.iloc[-2]) if len(ser) >= 2 else None,
                "pct1d": chg(ser, 1), "pct1w": chg(ser, 5),
                "pct1m": chg(ser, 21), "pct3m": chg(ser, 63),
                "spark": [round(float(v), 4) for v in ser.iloc[-63:]],
            }
        except Exception:
            rows[sym] = {}
    return rows, hist_df

# ── Watchlist helpers ─────────────────────────────────────────────────────────
def load_watchlists() -> dict:
    if os.path.exists(WATCHLISTS_FILE):
        try:
            with open(WATCHLISTS_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_watchlists(lists: dict):
    with open(WATCHLISTS_FILE, "w") as f:
        json.dump(lists, f, indent=2)

def watchlist_options(lists: dict) -> list:
    return [{"label": "Default (tickers.txt)", "value": "__default__"}] + \
           [{"label": n, "value": n} for n in lists]

_TICKER_OK = re.compile(r"[A-Z0-9^][A-Z0-9.\-=^]{0,14}")


def _parse_tickers(text) -> list:
    """'aapl, $msft; brk.b' -> ['AAPL', 'MSFT', 'BRK-B'] (Yahoo spells share classes with '-')."""
    out = []
    for tok in re.split(r"[\s,;|/]+", str(text or "").upper()):
        tok = tok.strip().lstrip("$#").rstrip(".")
        tok = re.sub(r"^([A-Z]{1,5})\.([A-C])$", r"\1-\2", tok)
        if tok and _TICKER_OK.fullmatch(tok):
            out.append(tok)
    return list(dict.fromkeys(out))

def _local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "localhost"

LOCAL_IP = _local_ip()
PORT     = int(os.environ.get("PORT", 8050))

# ── Price history cache ──────────────────────────────────────────────────────
HIST_CACHE_TTL = 30 * 60
HIST_CHUNK     = 200          # symbols per bulk download
_hist_lock     = threading.Lock()
_hist_cache: dict = {}        # symbol -> (timestamp, pd.Series of 1Y closes)


def _clean_series(ser: pd.Series) -> pd.Series:
    ser = ser.dropna()
    idx = pd.to_datetime(ser.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    ser.index = idx.normalize()
    return ser


def get_histories_1y(symbols: list) -> dict:
    """1Y daily closes for each symbol, bulk-downloaded and cached."""
    now = time.time()
    out, missing = {}, []
    for s in dict.fromkeys(symbols):
        hit = _hist_cache.get(s)
        if hit and now - hit[0] < HIST_CACHE_TTL:
            out[s] = hit[1]
        else:
            missing.append(s)
    # yf.download is not safe to run twice at the same time, and a background save can
    # overlap with a tab that loads
    for i in range(0, len(missing), HIST_CHUNK):
        chunk = missing[i:i + HIST_CHUNK]
        try:
            with _hist_lock:
                raw = yf.download(chunk, period="1y", progress=False,
                                  auto_adjust=True, threads=16)
            closes = raw["Close"] if "Close" in raw else pd.DataFrame()
            if isinstance(closes, pd.Series):
                closes = closes.to_frame(name=chunk[0])
            for s in chunk:
                if s in closes.columns:
                    ser = _clean_series(closes[s])
                    if len(ser):
                        _hist_cache[s] = (now, ser)
                        out[s] = ser
        except Exception as e:
            print(f"History download error: {e}")
    return out


def _pct_back(ser, n):
    return float((ser.iloc[-1] / ser.iloc[-1 - n] - 1) * 100) if ser is not None and len(ser) > n else None

# ── News / trending data ──────────────────────────────────────────────────────
# Broad market queries; each Yahoo news article carries a `relatedTickers` list,
# so counting tickers across recent articles gives "most talked about" stocks.
NEWS_QUERIES = [
    "stock market", "stocks", "Wall Street", "earnings", "shares",
    "analyst rating", "IPO", "guidance", "Nasdaq", "Dow Jones",
]
NEWS_CACHE_TTL   = 10 * 60
NEWS_MAX_TICKERS = 40
_news_cache = {"ts": 0.0, "articles": []}


def _search_news(query: str) -> list:
    try:
        return yf.Search(query, news_count=50, max_results=0).news or []
    except Exception as e:
        print(f"News search '{query}': {e}")
        return []


def fetch_news_articles(force: bool = False) -> list:
    """All recent articles from the broad queries, de-duplicated. Cached."""
    if not force and _news_cache["articles"] and time.time() - _news_cache["ts"] < NEWS_CACHE_TTL:
        return _news_cache["articles"]
    seen, articles = set(), []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for batch in pool.map(_search_news, NEWS_QUERIES):
            for a in batch:
                key = a.get("uuid") or a.get("link")
                if key and key not in seen:
                    seen.add(key)
                    articles.append(a)
    articles.sort(key=lambda a: a.get("providerPublishTime") or 0, reverse=True)
    if articles:
        _news_cache.update(ts=time.time(), articles=articles)
    return articles


def fetch_yahoo_trending() -> set:
    try:
        data = _yahoo.get_json("https://query1.finance.yahoo.com/v1/finance/trending/US",
                               {"count": 50})
        res = data.get("finance", {}).get("result") or []
        return {q["symbol"] for q in (res[0].get("quotes", []) if res else [])}
    except Exception as e:
        print(f"Yahoo trending error: {e}")
        return set()


def _is_us_stock_symbol(sym: str) -> bool:
    # skip indices (^GSPC), futures/currencies (GC=F, EURUSD=X), foreign listings (WTB.L),
    # crypto (BTC-USD)
    return bool(sym) and not any(c in sym for c in "^=.") and not sym.endswith("-USD")


def build_news_trending(hours: int, force: bool = False):
    """Return (rows, n_articles_in_window) for stocks mentioned in the last `hours`."""
    articles = fetch_news_articles(force=force)
    cutoff = time.time() - hours * 3600
    recent = [a for a in articles if (a.get("providerPublishTime") or 0) >= cutoff]

    counts, heads = {}, {}
    for a in recent:
        for sym in dict.fromkeys(a.get("relatedTickers") or []):
            if not _is_us_stock_symbol(sym):
                continue
            counts[sym] = counts.get(sym, 0) + 1
            heads.setdefault(sym, []).append({
                "title":     a.get("title", ""),
                "publisher": a.get("publisher", ""),
                "link":      a.get("link", ""),
                "time":      a.get("providerPublishTime") or 0,
                "tickers":   [t for t in (a.get("relatedTickers") or []) if _is_us_stock_symbol(t)],
            })
    if not counts:
        return [], len(recent)

    trending   = fetch_yahoo_trending()
    candidates = sorted(counts, key=lambda s: (-counts[s], -(s in trending)))[:NEWS_MAX_TICKERS * 2]
    quotes     = {q["symbol"]: q for q in _yahoo.get_quotes(candidates)}
    stocks     = [s for s in candidates if quotes.get(s, {}).get("quoteType") == "EQUITY"]
    stocks     = stocks[:NEWS_MAX_TICKERS]
    hists      = get_histories_1y(stocks)

    rows = []
    for s in stocks:
        q   = quotes[s]
        ser = hists.get(s)
        rows.append({
            "Ticker":     s,
            "Company":    q.get("shortName") or q.get("longName") or "",
            "Price":      q.get("regularMarketPrice"),
            "1D %":       q.get("regularMarketChangePercent"),
            "1M %":       _pct_back(ser, 21),
            "Market Cap": q.get("marketCap"),
            "Earnings":   q.get("earningsTimestamp"),
            "Mentions":   counts[s],
            "Trending":   s in trending,
            "Spark":      [round(float(v), 4) for v in ser.iloc[-22:]] if ser is not None else [],
            "Headlines":  heads[s],
        })
    rows.sort(key=lambda r: (-r["Mentions"], -r["Trending"], -(r["Market Cap"] or 0)))
    return rows, len(recent)


def _article(a) -> dict:
    return {
        "title":     a.get("title", ""),
        "publisher": a.get("publisher", ""),
        "link":      a.get("link", ""),
        "time":      a.get("providerPublishTime") or 0,
        "tickers":   [t for t in (a.get("relatedTickers") or []) if _is_us_stock_symbol(t)],
    }


_ticker_news_cache: dict = {}     # key -> (timestamp, [articles])


def fetch_ticker_news(sym: str) -> list:
    """Recent headlines for one stock (Yahoo search), cached 10 minutes."""
    hit = _ticker_news_cache.get(sym)
    if hit and time.time() - hit[0] < NEWS_CACHE_TTL:
        return hit[1]
    try:
        news = yf.Search(sym, news_count=15, max_results=0).news or []
    except Exception as e:
        print(f"Ticker news '{sym}': {e}")
        news = []
    arts = [_article(a) for a in news]
    if arts:
        _ticker_news_cache[sym] = (time.time(), arts)
    return arts


ANALYST_NEWS_QUERIES = [
    "analyst upgrade", "analyst downgrade", "price target raised", "price target cut",
    "price target", "initiates coverage", "upgrades stock", "downgrades stock",
    "reiterates rating", "analyst rating", "buy rating", "overweight rating", "outperform",
]
_ANALYST_KW = re.compile(
    r"upgrad|downgrad|price target|\bPT\b|rating|initiat|reiterat|overweight|underweight|"
    r"outperform|underperform|analyst", re.I)


def fetch_analyst_headlines() -> list:
    """Recent analyst-action headlines (rating changes, price targets, initiations)."""
    hit = _ticker_news_cache.get("__analyst__")
    if hit and time.time() - hit[0] < NEWS_CACHE_TTL:
        return hit[1]
    seen, arts = set(), []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch in pool.map(_search_news, ANALYST_NEWS_QUERIES):
            for a in batch:
                if (a.get("link") and a["link"] not in seen
                        and _ANALYST_KW.search(a.get("title", ""))):
                    seen.add(a["link"])
                    arts.append(_article(a))
    arts.sort(key=lambda h: h["time"], reverse=True)
    if arts:
        _ticker_news_cache["__analyst__"] = (time.time(), arts)
    return arts


# ── Top News: the day's biggest market stories ───────────────────────────────
# Wider macro queries on top of NEWS_QUERIES; articles that cover the same event
# are grouped into one "story" and stories are ranked by how widely they're covered.
BRIEF_QUERIES = [
    "stock market today", "markets wrap", "S&P 500", "Federal Reserve", "interest rates",
    "inflation", "jobs report", "economy", "recession", "Treasury yields", "tariffs",
    "trade war", "oil prices", "gold price", "bitcoin", "earnings report", "earnings beat",
    "guidance cut", "merger", "acquisition", "AI stocks", "chip stocks", "layoffs",
    "bank stocks", "consumer spending", "housing market", "China economy", "geopolitics",
]
BRIEF_MAJOR = {"Bloomberg", "Reuters", "The Wall Street Journal", "CNBC", "Yahoo Finance",
               "Barrons.com", "Financial Times", "Associated Press Finance", "MarketWatch",
               "Fortune", "Investopedia", "The Information"}
BRIEF_TOPICS = [   # first match wins, so the more specific topics come first
    ("Fed & Rates",  r"\bfed\b|federal reserve|powell|rate cut|rate hike|interest rate|"
                     r"treasur|yield|bond|fomc|central bank"),
    ("Economy",      r"inflation|\bcpi\b|\bpce\b|jobs report|payroll|unemployment|jobless|"
                     r"\bgdp\b|recession|economy|economic|consumer (spending|confidence|sentiment)|"
                     r"retail sales|housing|mortgage|manufacturing"),
    ("Policy & Trade", r"tariff|trade (war|deal)|sanction|white house|trump|congress|senate|"
                     r"regulat|antitrust|\bsec\b|shutdown|election|lawsuit|ftc|doj"),
    ("Energy & Commodities", r"\boil\b|crude|opec|natural gas|\bgold\b(?! rush)|silver|copper|commodit|energy"),
    ("Crypto",       r"bitcoin|crypto|\bether(eum)?\b|\bbtc\b|stablecoin|blockchain"),
    ("Deals",        r"merger|acqui|buyout|takeover|\bdeal\b|\bipo\b|spin.?off|stake"),
    ("Earnings",     r"earnings|revenue|profit|quarter|\bq[1-4]\b|guidance|outlook|forecast|"
                     r"results|beat|miss"),
    ("Markets",      r"\bdow\b|nasdaq|s&p|wall street|rally|sell.?off|correction|bear market|"
                     r"bull market|futures|volatil|\bvix\b|stocks? (fall|drop|rise|climb|slide|plunge)"),
    ("Tech & AI",    r"\bai\b|artificial intelligence|chip|semiconductor|nvidia|software|cloud|"
                     r"data center|openai"),
]
BRIEF_TOPIC_NAMES = [t for t, _ in BRIEF_TOPICS] + ["Other"]
_BRIEF_TOPIC_RX   = [(t, re.compile(rx, re.I)) for t, rx in BRIEF_TOPICS]
BRIEF_PULSE = [("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq"), ("^DJI", "Dow"), ("^RUT", "Russell"),
               ("^VIX", "VIX"), ("^TNX", "10-Yr"), ("CL=F", "Oil"), ("GC=F", "Gold"),
               ("BTC-USD", "Bitcoin")]
_BRIEF_STOP = set("""a an the and or of to in on for with at by from as is are was were be be
    been it its this that these those after before over under into amid about than more most
    new says said say could would will may might can just now why how what who when where
    here there up down out off not no stock stocks shares share market markets today week
    year years report reports first latest big top key amp vs""".split())
_brief_cache: dict = {"ts": 0.0, "articles": []}
# evergreen listicles and personal-finance pieces aren't "news"; they still count
# toward ticker mentions but never become stories
_BRIEF_EVERGREEN = re.compile(
    r"\b(stocks?|picks?|names|etfs?) (to|that) (watch|buy|own|consider|hold|sell|double)|"
    r"^(top|best|our pick|\d+ )|\btop \d+\b|\b\d+ (\w+ ){0,3}(stocks|etfs|dividend)\b|"
    r"should you (buy|forget|sell)|time to buy|buy and hold|penny stocks|millionaire|retire|"
    r"annuit|medicare|social security|looks cheap|may still be cheap|undervalued|"
    r"\bis it a buy\b|\bbuy now\b|forever", re.I)


def _brief_tokens(title: str) -> set:
    words = re.findall(r"[a-z0-9&$%.']+", title.lower())
    return {w.strip(".'") for w in words if len(w) > 2 and w not in _BRIEF_STOP}


def _brief_topic(title: str) -> str:
    for name, rx in _BRIEF_TOPIC_RX:
        if rx.search(title):
            return name
    return "Other"


def fetch_brief_articles(force: bool = False) -> list:
    """Broad + macro articles, de-duplicated and newest first. Cached 10 minutes."""
    if not force and _brief_cache["articles"] and time.time() - _brief_cache["ts"] < NEWS_CACHE_TTL:
        return _brief_cache["articles"]
    seen, arts = set(), []
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(_search_news, BRIEF_QUERIES))
    for batch in [fetch_news_articles(force=force)] + batches:
        for a in batch:
            key = a.get("link") or a.get("uuid")
            if key and key not in seen and a.get("title"):
                seen.add(key)
                arts.append({**_article(a), "symbols": list(a.get("relatedTickers") or [])})
    arts.sort(key=lambda h: h["time"], reverse=True)
    if arts:
        _brief_cache.update(ts=time.time(), articles=arts)
    return arts


def _cluster_stories(arts: list) -> list:
    """Greedy grouping of articles that share most of their headline words."""
    stories = []
    for a in sorted(arts, key=lambda h: h["time"]):      # oldest first: seed = first report
        toks = _brief_tokens(a["title"])
        tks  = set(a["tickers"])
        best, best_sim = None, 0.0
        for s in stories:
            inter = len(toks & s["tokens"])
            sim   = inter / (len(toks | s["tokens"]) or 1)
            if tks and tks & s["tickers"] and inter >= 2:
                sim += 0.2                                # same company + same words
            if sim > best_sim:
                best, best_sim = s, sim
        if best is not None and best_sim >= 0.34:
            best["articles"].append(a)
            best["tokens"] |= toks
            best["tickers"] |= tks
        else:
            stories.append({"articles": [a], "tokens": set(toks), "tickers": set(tks),
                            "seed": set(toks)})

    # second pass: fold follow-up angles on the same company into the main story
    # (e.g. five separate "Anthropic IPO ..." threads become one)
    def _top_ticker(s):
        c: dict = {}
        for h in s["articles"]:
            for t in h["tickers"]:
                c[t] = c.get(t, 0) + 1
        return max(c, key=c.get) if c else None

    merged = []
    for s in sorted(stories, key=lambda s: -len(s["articles"])):
        top = _top_ticker(s)
        # compare the two first headlines only, so one big story can't snowball
        # and swallow everything that mentions the same ticker
        host = next((m for m in merged if top and m["top"] == top
                     and len(s["seed"] & m["seed"]) >= 2), None)
        if host:
            host["articles"] += s["articles"]
            host["tokens"]   |= s["tokens"]
        else:
            merged.append({**s, "top": top})
    return merged


def build_top_news(hours: int, force: bool = False) -> dict:
    """Ranked stories, topic counts, most-mentioned tickers and a market pulse."""
    now    = time.time()
    arts   = [a for a in fetch_brief_articles(force=force) if a["time"] >= now - hours * 3600]
    out    = {"hours": hours, "n_articles": len(arts), "stories": [], "topics": {},
              "tickers": [], "pulse": [], "ts": now}
    if not arts:
        return out

    stories = []
    for s in _cluster_stories([a for a in arts if not _BRIEF_EVERGREEN.search(a["title"])]):
        items  = sorted(s["articles"], key=lambda h: (h["publisher"] not in BRIEF_MAJOR, -h["time"]))
        lead   = items[0]
        pubs   = list(dict.fromkeys(h["publisher"] for h in items if h["publisher"]))
        latest = max(h["time"] for h in items)
        age_h  = (now - latest) / 3600
        tk_count: dict = {}
        for h in items:
            for t in h["tickers"]:
                tk_count[t] = tk_count.get(t, 0) + 1
        # breadth of coverage counts more than one outlet's pile of near-duplicates
        score = (min(len(items), 2 * len(pubs)) + 2.5 * len(pubs)
                 + 1.5 * any(p in BRIEF_MAJOR for p in pubs)
                 + max(0.0, 2 - age_h / 12))
        stories.append({
            "title":     lead["title"], "link": lead["link"], "publisher": lead["publisher"],
            "time":      latest, "first": min(h["time"] for h in items),
            "topic":     next((t for t in (_brief_topic(h["title"]) for h in items[:3])
                               if t != "Other"), "Other"),
            "n":         len(items), "publishers": pubs,
            "tickers":   sorted(tk_count, key=lambda t: -tk_count[t])[:6],
            "related":   [{"title": h["title"], "link": h["link"], "publisher": h["publisher"],
                           "time": h["time"]} for h in items[1:5]],
            "score":     round(score, 2),
        })
    stories.sort(key=lambda s: (-s["score"], -s["time"]))
    stories = stories[:60]
    for s in stories:
        out["topics"][s["topic"]] = out["topics"].get(s["topic"], 0) + 1

    mentions: dict = {}
    for a in arts:
        for t in dict.fromkeys(a["tickers"]):
            mentions[t] = mentions.get(t, 0) + 1
    top_syms = sorted(mentions, key=lambda t: -mentions[t])[:30]
    pulse_syms = [s for s, _ in BRIEF_PULSE]
    story_syms = {t for s in stories[:25] for t in s["tickers"]}
    quotes = {q["symbol"]: q for q in _yahoo.get_quotes(
        list(dict.fromkeys(pulse_syms + top_syms + sorted(story_syms))))}

    def _q(sym):
        q = quotes.get(sym) or {}
        return q.get("regularMarketPrice"), q.get("regularMarketChangePercent")

    out["pulse"] = [{"symbol": s, "name": n, "price": _q(s)[0], "change": _q(s)[1]}
                    for s, n in BRIEF_PULSE]
    out["tickers"] = [
        {"symbol": t, "name": (quotes.get(t) or {}).get("shortName") or "", "mentions": mentions[t],
         "price": _q(t)[0], "change": _q(t)[1]}
        for t in top_syms if (quotes.get(t) or {}).get("quoteType") in ("EQUITY", "ETF")
    ][:15]
    out["changes"] = {t: _q(t)[1] for t in story_syms if _ok(_q(t)[1])}
    out["stories"] = stories
    return out

# ── Analyst coverage data ─────────────────────────────────────────────────────
# Source: Yahoo Finance quoteSummary (no key) — dated upgrade/downgrade/price-target
# history per stock, current rating distribution and consensus targets.
# (MarketBeat, Benzinga, TipRanks and Seeking Alpha sit behind bot challenges.)
ANALYST_CACHE_FILE = os.path.join(SCRIPT_DIR, "analyst_cache.json")
ANALYST_TTL        = 6 * 3600
ANALYST_UNIVERSE   = 200          # largest US stocks by market cap
ANALYST_MAX_ROWS   = 60
ANALYST_WINDOWS    = {"1W": 7, "1M": 30, "3M": 91, "6M": 182, "1Y": 365}
ANALYST_ACTIONS    = {"up": "Upgrade", "down": "Downgrade", "init": "Initiates",
                      "main": "Maintains", "reit": "Reiterates"}
RATING_LABELS      = {"strong_buy": "Strong Buy", "buy": "Buy", "hold": "Hold",
                      "underperform": "Underperform", "sell": "Sell", "none": ""}

_analyst      = {"ts": 0.0, "records": []}
_analyst_lock = threading.Lock()


def _raw(v):
    return v.get("raw") if isinstance(v, dict) else v


def _fetch_analyst_one(sym: str) -> dict | None:
    try:
        d = _yahoo.get_json(
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}",
            {"modules": "upgradeDowngradeHistory,recommendationTrend,financialData"})
        res = (d.get("quoteSummary", {}).get("result") or [None])[0]
    except Exception as e:
        print(f"Analyst data '{sym}': {e}")
        return None
    if not res:
        return None
    cutoff = time.time() - 370 * 86400
    hist = [{
        "t":     h.get("epochGradeDate") or 0,
        "firm":  h.get("firm", ""),
        "to":    h.get("toGrade", ""),
        "from":  h.get("fromGrade", ""),
        "action": h.get("action", ""),
        "ptAct": h.get("priceTargetAction", ""),
        "pt":    _raw(h.get("currentPriceTarget")) or None,
        "ptOld": _raw(h.get("priorPriceTarget")) or None,
    } for h in (res.get("upgradeDowngradeHistory") or {}).get("history", [])
        if (h.get("epochGradeDate") or 0) >= cutoff]
    trend = next((t for t in (res.get("recommendationTrend") or {}).get("trend", [])
                  if t.get("period") == "0m"), {})
    fd = res.get("financialData") or {}
    return {
        "Ticker":   sym,
        "history":  sorted(hist, key=lambda h: h["t"], reverse=True),
        "ratings":  [trend.get(k, 0) or 0 for k in ("strongBuy", "buy", "hold", "sell", "strongSell")],
        "target":   _raw(fd.get("targetMeanPrice")),
        "targetHi": _raw(fd.get("targetHighPrice")),
        "targetLo": _raw(fd.get("targetLowPrice")),
        "recKey":   fd.get("recommendationKey") or "none",
        "recMean":  _raw(fd.get("recommendationMean")),
        "analysts": _raw(fd.get("numberOfAnalystOpinions")),
    }


def load_analyst_data(force: bool = False) -> list:
    """Analyst records for the universe; memory → disk cache → Yahoo (~30-60s)."""
    with _analyst_lock:
        now = time.time()
        if not force and _analyst["records"] and now - _analyst["ts"] < ANALYST_TTL:
            return _analyst["records"]
        if not force and os.path.exists(ANALYST_CACHE_FILE):
            try:
                with open(ANALYST_CACHE_FILE) as f:
                    disk = json.load(f)
                if now - disk.get("ts", 0) < ANALYST_TTL and disk.get("records"):
                    _analyst.update(ts=disk["ts"], records=disk["records"])
                    return _analyst["records"]
            except Exception:
                pass

        universe = yahoo_screen([], max_results=ANALYST_UNIVERSE)
        if universe.empty:
            return _analyst["records"]
        info = {r["Ticker"]: r for r in universe.to_dict("records")}
        # also cover stocks currently trending in the news, if loaded
        extra = [s for s in {t for a in _news_cache["articles"][:300]
                             for t in (a.get("relatedTickers") or [])}
                 if _is_us_stock_symbol(s) and s not in info]
        for q in (_yahoo.get_quotes(extra) if extra else []):
            if q.get("quoteType") == "EQUITY":
                info[q["symbol"]] = {"Ticker": q["symbol"],
                                     "Company": q.get("shortName") or q.get("longName") or "",
                                     "Price": q.get("regularMarketPrice"),
                                     "1D %": q.get("regularMarketChangePercent"),
                                     "Market Cap": q.get("marketCap"),
                                     "Earnings": q.get("earningsTimestamp")}
        _yahoo.ready()
        with ThreadPoolExecutor(max_workers=12) as pool:
            fetched = list(pool.map(_fetch_analyst_one, list(info)))
        records = []
        for rec in fetched:
            if not rec:
                continue
            base = info[rec["Ticker"]]
            rec.update({k: base.get(k) for k in ("Company", "Price", "1D %", "Market Cap", "Earnings")})
            for k, v in list(rec.items()):
                if isinstance(v, float) and v != v:
                    rec[k] = None
            records.append(rec)
        if records:
            _analyst.update(ts=time.time(), records=records)
            try:
                with open(ANALYST_CACHE_FILE, "w") as f:
                    json.dump({"ts": _analyst["ts"], "records": records}, f)
            except Exception as e:
                print(f"Analyst cache write: {e}")
        return _analyst["records"]


# ── Fast batched fundamentals (quotes + quoteSummary + history) ──────────────
FUND_TTL = 30 * 60
_fund_cache: dict = {}            # symbol -> (timestamp, extras dict)


def _pct_or_none(v):
    return v * 100 if isinstance(v, (int, float)) and v == v else None


FX_TTL = 6 * 3600
_fx_cache: dict = {}              # currency -> (timestamp, USD per unit)


def fx_to_usd(cur) -> float | None:
    """USD value of one unit of `cur` (Yahoo FX quote, cached). 1.0 for USD, None if unknown.
    Foreign filers (TSM, SK Hynix ADRs...) report statements in their home currency."""
    if not cur or cur == "USD":
        return 1.0
    hit = _fx_cache.get(cur)
    if hit and time.time() - hit[0] < FX_TTL:
        return hit[1]
    pair, div = (("GBPUSD=X", 100) if cur == "GBp" else ("ILSUSD=X", 100) if cur == "ILA"
                 else (f"{cur}USD=X", 1))
    q = _yahoo.get_quotes([pair])
    rate = (q[0].get("regularMarketPrice") if q else None)
    rate = rate / div if _ok(rate) and rate > 0 else None
    if rate:
        _fx_cache[cur] = (time.time(), rate)
    return rate


FUND_MONEY_KEYS = ("FCF", "Cash", "Debt")      # financialData values in the filing currency


def _fetch_fund_extra(sym: str) -> dict:
    hit = _fund_cache.get(sym)
    if hit and time.time() - hit[0] < FUND_TTL:
        return hit[1]
    try:
        d = _yahoo.get_json(
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}",
            {"modules": "financialData,defaultKeyStatistics,summaryProfile,calendarEvents"})
        r = (d.get("quoteSummary", {}).get("result") or [None])[0] or {}
    except Exception as e:
        print(f"Fundamentals '{sym}': {e}")
        return {}
    fd, ks = r.get("financialData") or {}, r.get("defaultKeyStatistics") or {}
    sp, ce = r.get("summaryProfile") or {}, r.get("calendarEvents") or {}
    dates = [_raw(x) for x in (ce.get("earnings") or {}).get("earningsDate", []) if _raw(x)]
    gm = _raw(fd.get("grossMargins"))
    out = {
        "Sector":          sp.get("sector"),
        "Industry":        sp.get("industry"),
        "Rev Growth %":    _pct_or_none(_raw(fd.get("revenueGrowth"))),
        "Profit Margin %": _pct_or_none(_raw(fd.get("profitMargins"))),
        # banks and insurers have no gross margin; Yahoo reports them as exactly 0
        "Gross Margin %":  _pct_or_none(gm) if gm else None,
        "Op Margin %":     _pct_or_none(_raw(fd.get("operatingMargins"))),
        "FCF":             _raw(fd.get("freeCashflow")),
        "Cash":            _raw(fd.get("totalCash")),
        "Debt":            _raw(fd.get("totalDebt")),
        "D/E %":           _raw(fd.get("debtToEquity")),      # already in percent
        "Target":          _raw(fd.get("targetMeanPrice")),
        "Target Low":      _raw(fd.get("targetLowPrice")),
        "Target High":     _raw(fd.get("targetHighPrice")),
        "recKey":          fd.get("recommendationKey") or "none",
        "Analysts":        _raw(fd.get("numberOfAnalystOpinions")),
        "PEG":             _raw(ks.get("pegRatio")),
        "EV/EBITDA":       _raw(ks.get("enterpriseToEbitda")),
        "Beta":            _raw(ks.get("beta")),
        "Short %":         _pct_or_none(_raw(ks.get("shortPercentOfFloat"))),
        "Inst %":          _pct_or_none(_raw(ks.get("heldPercentInstitutions"))),
        "Earnings":        min(dates) if dates else None,
        "Fin Currency":    fd.get("financialCurrency") or "USD",
    }
    if out["Fin Currency"] != "USD":
        rate = fx_to_usd(out["Fin Currency"])
        for k in FUND_MONEY_KEYS:
            out[k] = out[k] * rate if rate and _ok(out[k]) else None
        # Yahoo divides a USD enterprise value by home-currency EBITDA for these
        out["EV/EBITDA"] = None
    _fund_cache[sym] = (time.time(), out)
    return out


def _pct_full(ser):
    """Change over the whole (≈1Y) series."""
    return float((ser.iloc[-1] / ser.iloc[0] - 1) * 100) if ser is not None and len(ser) > 200 else None


def fetch_fundamentals(symbols: list) -> list:
    """Screener rows for `symbols` in ~2-4s: one batched quote call, parallel
    quoteSummary calls and one bulk price-history download."""
    symbols = list(dict.fromkeys(s for s in symbols if s))
    if not symbols:
        return []
    quotes = {q["symbol"]: q for q in _yahoo.get_quotes(symbols)}
    _yahoo.ready()
    with ThreadPoolExecutor(max_workers=8) as pool:
        extras = dict(zip(symbols, pool.map(_fetch_fund_extra, symbols)))
    hists = get_histories_1y(symbols)
    rows = []
    for s in symbols:
        q = quotes.get(s)
        if not q or q.get("regularMarketPrice") is None:
            continue
        ex, ser = extras.get(s) or {}, hists.get(s)
        price = q["regularMarketPrice"]
        hi, lo = q.get("fiftyTwoWeekHigh"), q.get("fiftyTwoWeekLow")
        tgt = ex.get("Target")
        rows.append({
            "Ticker":   s,
            "Company":  q.get("shortName") or q.get("longName") or "",
            "Price":    price,
            "1D %":     q.get("regularMarketChangePercent"),
            "1W %":     _pct_back(ser, 5),  "1M %": _pct_back(ser, 21),
            "3M %":     _pct_back(ser, 63), "6M %": _pct_back(ser, 126),
            "1Y %":     _pct_full(ser),
            "Market Cap": q.get("marketCap"),
            "P/E":      q.get("trailingPE"),
            "Fwd P/E":  q.get("forwardPE"),
            "EPS":      q.get("epsTrailingTwelveMonths"),
            "52W High": hi, "52W Low": lo,
            "52W Pos %": (price - lo) / (hi - lo) * 100 if hi and lo and hi > lo else None,
            "Avg Volume": q.get("averageDailyVolume3Month"),
            "Volume":   q.get("regularMarketVolume"),
            "Upside %": (tgt / price - 1) * 100 if tgt and price else None,
            "Rating":   RATING_LABELS.get(ex.get("recKey") or "none", ""),
            "Spark":    [round(float(v), 4) for v in ser.iloc[-22:]] if ser is not None else [],
            **{k: v for k, v in ex.items()},
        })
    return rows


# ── Thematic baskets (built around the AI-infrastructure watchlist) ──────────
THEMES = [
    ("ai-compute", "AI Compute & Semis", "GPUs, custom silicon, networking chips and chip equipment",
     ["NVDA", "AMD", "AVGO", "MRVL", "TSM", "ARM", "ASML", "QCOM", "AMAT", "LRCX", "KLAC",
      "ALAB", "CRDO"]),
    ("memory", "Memory & Storage", "HBM, DRAM, NAND and storage systems for AI servers",
     ["MU", "SNDK", "WDC", "STX", "P", "NTAP"]),     # P = Everpure (ex-Pure Storage)
    ("power", "AI Power & Nuclear", "Generation, fuel cells and nuclear supply for data centers",
     ["CEG", "VST", "OKLO", "SMR", "TLN", "NRG", "CCJ", "BWXT", "LEU", "NNE", "BE"]),
    ("grid", "Grid & Electrification", "Turbines, switchgear, cooling, grid buildout",
     ["GEV", "POWL", "ETN", "VRT", "PWR", "HUBB", "EME", "MTZ", "NVT", "MOD", "AMSC"]),
    ("quantum", "Quantum Computing", "Quantum pure-plays plus IBM",
     ["IONQ", "RGTI", "QBTS", "QUBT", "IBM"]),
    ("cloud", "Hyperscalers & Cloud", "The AI capex spenders and GPU neoclouds",
     ["AMZN", "GOOGL", "MSFT", "META", "ORCL", "CRWV", "NBIS"]),
    ("autonomy", "Autonomy & Robotics", "Self-driving, surgical, delivery and warehouse robots",
     ["TSLA", "ISRG", "SYM", "AUR", "MBLY", "SERV"]),
    ("automation", "Industrial Automation", "Factory controls, motion, machine vision and cobots",
     ["ROK", "EMR", "HON", "AME", "CGNX", "TER", "ZBRA", "PTC"]),
    ("manufacturing", "US Manufacturing", "Machinery, components and steel behind the reshoring buildout",
     ["CAT", "DE", "PH", "ITW", "DOV", "CMI", "NUE", "FAST"]),
]
THEME_BY_ID = {t[0]: t for t in THEMES}


def _basket_index(hists: dict, members: list):
    """Equal-weight daily-rebalanced index (start = 100) from member closes."""
    df = pd.DataFrame({m: hists[m] for m in members if m in hists})
    if df.empty:
        return None
    rets = df.sort_index().pct_change().mean(axis=1, skipna=True).fillna(0)
    return (1 + rets).cumprod() * 100


def _ytd_change(ser):
    if ser is None or not len(ser):
        return None
    this_year = ser[ser.index.year == ser.index[-1].year]
    prior = ser[ser.index < this_year.index[0]] if len(this_year) else ser
    base = prior.iloc[-1] if len(prior) else ser.iloc[0]
    return float((ser.iloc[-1] / base - 1) * 100)


def _parse_avg_rating(s):
    """Yahoo 'averageAnalystRating' like '2.1 - Buy' -> (2.1, 'Buy')."""
    try:
        num, label = str(s).split(" - ", 1)
        return float(num), label.strip()
    except Exception:
        return None, ""


def build_themes():
    """Basket metrics + constituent rows for every theme."""
    members = sorted({m for *_x, ms in THEMES for m in ms})
    hists   = get_histories_1y(members + ["^GSPC"])
    quotes  = {q["symbol"]: q for q in _yahoo.get_quotes(members)}
    spx     = hists.get("^GSPC")
    themes, series = [], {}
    for tid, name, desc, ms in THEMES:
        idx = _basket_index(hists, ms)
        if idx is None:
            continue
        series[tid] = idx
        perf = {k: _pct_back(idx, n) for k, n in (("1D", 1), ("1W", 5), ("1M", 21), ("3M", 63))}
        perf["YTD"] = _ytd_change(idx)
        perf["1Y"]  = float((idx.iloc[-1] / idx.iloc[0] - 1) * 100)
        m1 = {m: _pct_back(hists.get(m), 21) for m in ms}
        ranked = sorted((m for m in ms if m1[m] is not None), key=lambda m: m1[m])
        themes.append({
            "id": tid, "name": name, "desc": desc, "members": ms, **perf,
            "spark": [round(float(v), 3) for v in idx.iloc[-63:]],
            "best": ranked[-1] if ranked else None, "worst": ranked[0] if ranked else None,
            "mine": [m for m in ms if m in _my_tickers()],
        })
    spx_perf = {k: _pct_back(spx, n) for k, n in (("1D", 1), ("1W", 5), ("1M", 21), ("3M", 63))}
    spx_perf["YTD"] = _ytd_change(spx)
    spx_perf["1Y"]  = _pct_full(spx)
    stocks = {}
    for m in members:
        q, ser = quotes.get(m) or {}, hists.get(m)
        if not q:
            continue
        mean, label = _parse_avg_rating(q.get("averageAnalystRating"))
        stocks[m] = {
            "Ticker": m, "Company": q.get("shortName") or q.get("longName") or "",
            "Price": q.get("regularMarketPrice"), "1D %": q.get("regularMarketChangePercent"),
            "1M %": _pct_back(ser, 21), "YTD %": _ytd_change(ser),
            "Market Cap": q.get("marketCap"), "Earnings": q.get("earningsTimestamp"),
            "Rating": label, "RatingMean": mean,
            "Spark": [round(float(v), 4) for v in ser.iloc[-22:]] if ser is not None else [],
        }
    return themes, series, spx, spx_perf, stocks


def fetch_movers(scr_id: str, n: int = 8, min_cap: float = 2e9) -> list:
    """Yahoo predefined screens: day_gainers, day_losers, most_actives."""
    try:
        j = _yahoo.get_json("https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved",
                            {"scrIds": scr_id, "count": 50})
        quotes = j["finance"]["result"][0]["quotes"]
    except Exception as e:
        print(f"Movers '{scr_id}': {e}")
        return []
    out = [q for q in quotes if (q.get("marketCap") or 0) >= min_cap
           and _is_us_stock_symbol(q.get("symbol", ""))]
    return [{"Ticker": q["symbol"], "Company": q.get("shortName") or "",
             "Price": q.get("regularMarketPrice"), "1D %": q.get("regularMarketChangePercent"),
             "Volume": q.get("regularMarketVolume")} for q in out[:n]]


# ── What Changed: followed stocks and saved screens, compared over time ──────
CHANGE_WINDOWS = {"1D": 1, "1W": 7, "1M": 30}      # label -> calendar days back
EARNINGS_AHEAD = 14                                # days
CHANGE_ANALYST_TTL = 3600
ANALYST_STALE_DAYS = 14
_change_analyst: dict = {}                         # symbol -> (timestamp, analyst record)
_capture_lock = threading.Lock()


def followed_tickers() -> list:
    """tickers.txt plus every saved watchlist."""
    lists = load_watchlists()
    return list(dict.fromkeys(load_tickers() + [t for ts in lists.values() for t in ts]))


def _session_now() -> str | None:
    """Date of the latest US trading session, from the S&P 500 quote. Yahoo knows the
    holidays, a weekday check on this PC does not."""
    q = _yahoo.get_quotes(["^GSPC"])
    t = q[0].get("regularMarketTime") if q else None
    return history.session_day(t) if t else None


def _record_screen(day: str, name: str, rules: dict) -> bool:
    res = run_screen(rules, display=False)
    if not res.complete:             # a partial list would report false changes
        print(f"History: screen '{name}' not saved, Yahoo returned a partial list")
        return False
    matches = res.df.to_dict("records")
    history.save_screen_run(day, time.time(), name, screens.fingerprint(rules), matches, res.unknown)
    return True


def _record_new_screen(name: str, rules: dict):
    try:
        day = _session_now()
        if day:
            with _capture_lock:
                _record_screen(day, name, rules)
    except Exception as e:
        print(f"History: screen '{name}': {e}")


def capture_history(force: bool = False) -> str | None:
    """Save today's values of followed stocks and saved screens. Returns an error text,
    or None when all is saved (or already up to date)."""
    with _capture_lock:
        day = _session_now()
        if not day:
            return "Yahoo did not answer"
        if not force and not history.needs_capture(history.last_capture(), day, time.time()):
            return None
        rows = fetch_fundamentals(followed_tickers())
        if not rows:
            return "Yahoo returned no quotes"
        failed = []
        for name, rules in screens.load_screens().items():
            try:
                if not _record_screen(day, name, rules):
                    failed.append(name)
            except Exception as e:       # one bad screen must not stop the others
                print(f"History: screen '{name}': {e}")
                failed.append(name)
        collect_analyst_actions(followed_tickers())
        history.save_snapshot(day, time.time(), rows)
        return f"Could not run: {', '.join(failed)}" if failed else None


def history_loop():
    """Runs in the background for as long as the app is open."""
    failures = 0
    while True:
        try:
            # after a failed save, try again a few times even if the session is closed
            err = capture_history(force=0 < failures <= 3)
        except Exception as e:
            err = str(e)
        failures = failures + 1 if err else 0
        if err:
            print(f"History: {err}")
        time.sleep(15 * 60)


def _analyst_cached(sym: str) -> dict | None:
    hit = _change_analyst.get(sym)
    if hit and time.time() - hit[0] < CHANGE_ANALYST_TTL:
        return hit[1]
    rec = _fetch_analyst_one(sym)
    if rec:
        _change_analyst[sym] = (time.time(), rec)
    return rec


def collect_analyst_actions(tickers: list) -> int:
    """Add the latest analyst actions to the history. Returns how many stocks failed."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        recs = list(pool.map(_analyst_cached, tickers))
    want = set(tickers)
    # the Analysts tab may hold a newer copy for some of them
    also = [r for r in _analyst["records"] if r["Ticker"] in want]
    history.add_analyst_actions([r for r in recs if r] + also)
    return sum(r is None for r in recs)


def _base_close(ser, days_back: int):
    """(date, close) to measure a move from: the close before the latest session for one
    day, else the last close at least `days_back` days before it."""
    if ser is None or len(ser) < 2:
        return None
    old = ser.iloc[:-1]
    if days_back > 1:
        old = old[old.index <= ser.index[-1] - pd.Timedelta(days=days_back)]
    return (old.index[-1], float(old.iloc[-1])) if len(old) else None


def build_changes(window: str) -> dict:
    """Everything the What Changed page shows, ready for JSON."""
    back    = CHANGE_WINDOWS[window]
    tickers = followed_tickers()
    rows    = fetch_fundamentals(tickers)
    hists   = get_histories_1y(tickers)
    names   = {r["Ticker"]: r["Company"] for r in rows}
    num     = lambda v: float(v) if _ok(v) else None

    # price moves come from the price history, so they work before any snapshot exists
    bases = {t: _base_close(hists.get(t), back) for t in tickers}
    moves = []
    for r in rows:
        base = bases[r["Ticker"]]
        chg = r["1D %"] if back == 1 else (r["Price"] / base[1] - 1) * 100 if base else None
        if _ok(chg):
            moves.append({"ticker": r["Ticker"], "company": r["Company"], "price": num(r["Price"]),
                          "change": float(chg)})
    moves.sort(key=lambda m: -abs(m["change"]))

    # analyst actions carry their own date; count from the close the moves start at
    starts = [b[0] for b in bases.values() if b]
    since  = history.at_market_time(max(starts).strftime("%Y-%m-%d"), "16:00") if starts else None
    no_analyst = collect_analyst_actions(tickers)
    known   = history.analyst_actions(tickers, 0)
    newest  = known[0]["t"] if known else 0
    actions = [a for a in known if since and a["t"] >= since]
    # Yahoo's dated analyst feed can stop for weeks: then "none" does not mean "no changes"
    stale = newest if newest and time.time() - newest > ANALYST_STALE_DAYS * 86400 else None
    # rating changes first, then new coverage, then target changes; newest first in each
    rank = {"up": 0, "down": 0, "init": 1}
    actions = [a for a in actions if a["action"] in rank or (a["ptOld"] and a["pt"] != a["ptOld"])]
    actions.sort(key=lambda a: (rank.get(a["action"], 2), -a["t"]))

    today = pd.Timestamp.now().normalize()
    days  = lambda ts: (pd.Timestamp.fromtimestamp(ts).normalize() - today).days
    earnings = [{"ticker": r["Ticker"], "company": r["Company"], "ts": r["Earnings"],
                 "days": days(r["Earnings"])} for r in rows
                if _ok(r.get("Earnings")) and 0 <= days(r["Earnings"]) <= EARNINGS_AHEAD]
    earnings.sort(key=lambda e: e["ts"])

    scr = []
    for name, rules in sorted(screens.load_screens().items(), key=lambda kv: kv[0].lower()):
        scr.append({"name": name, "rules": screens.describe(rules, FILTERS),
                    "diff": history.screen_diff(name, screens.fingerprint(rules), back)})
    return {"n": len(tickers), "loaded": len(rows), "names": names, "moves": moves,
            "actions": actions, "analyst_stale": stale, "no_analyst": no_analyst, "earnings": earnings, "screens": scr,
            "consensus": history.consensus_changes(tickers, back)}


# ── Deep dive: company profile, history, leadership, financials ──────────────
WIKI_HEADERS = {"User-Agent": "StockScreener/1.0 (personal research dashboard)"}
DIVE_TTL = 6 * 3600
_dive_cache: dict = {}            # symbol -> (timestamp, data dict)


def _wiki_company(company: str, ticker: str) -> dict:
    """Wikipedia intro + History section for a company (best effort)."""
    try:
        s = requests.get("https://en.wikipedia.org/w/api.php", headers=WIKI_HEADERS, timeout=10,
                         params={"action": "query", "list": "search", "format": "json",
                                 "srsearch": f"{company} company", "srlimit": 5}).json()
        hits = [h["title"] for h in s.get("query", {}).get("search", [])]
    except Exception as e:
        print(f"Wikipedia search '{company}': {e}")
        return {}
    # accept a hit only if it shares a distinctive word with the company name
    stop = {"inc", "corp", "corporation", "company", "co", "ltd", "plc", "holdings", "group",
            "the", "class", "common", "stock", "technologies", "technology", "sa", "nv", "ag"}
    words = {w for w in re.findall(r"[a-z0-9]+", company.lower()) if w not in stop and len(w) > 1}
    title = next((h for h in hits if words & set(re.findall(r"[a-z0-9]+", h.lower()))), None)
    if not title:
        return {}
    try:
        pp = requests.get("https://en.wikipedia.org/w/api.php", headers=WIKI_HEADERS, timeout=10,
                          params={"action": "query", "prop": "extracts", "explaintext": 1,
                                  "exsectionformat": "wiki", "titles": title, "redirects": 1,
                                  "format": "json"}).json()
        page = next(iter(pp["query"]["pages"].values()))
    except Exception as e:
        print(f"Wikipedia page '{title}': {e}")
        return {}
    text = page.get("extract", "") or ""
    parts = re.split(r"\n(==+ [^=]+? ==+)\n", "\n" + text)
    intro = parts[0].strip()
    history, i = [], 1
    while i < len(parts) - 1:
        head, body = parts[i], parts[i + 1]
        level = len(head) - len(head.lstrip("="))
        name = head.strip("= ").strip()
        if level == 2 and name.lower() in ("history", "corporate history", "background"):
            history.append(body.strip())
            j = i + 2       # include its subsections
            while j < len(parts) - 1 and len(parts[j]) - len(parts[j].lstrip("=")) > 2:
                history.append(f"## {parts[j].strip('= ').strip()}\n{parts[j + 1].strip()}")
                j += 2
            break
        i += 2
    if not history:     # no History section: use the first few content sections instead
        skip = {"references", "external links", "see also", "notes", "further reading",
                "bibliography", "sources"}
        i = 1
        while i < len(parts) - 1 and len(history) < 4:
            name = parts[i].strip("= ").strip()
            if name.lower() in skip:
                break
            if parts[i + 1].strip():
                history.append(f"## {name}\n{parts[i + 1].strip()}")
            i += 2
    return {"title": page.get("title", title), "intro": intro,
            "history": "\n\n".join(h for h in history if h),
            "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(page.get("title", title).replace(" ", "_"))}


def _stmt_series(df, rows: list, max_cols: int):
    """Statement frame (line items × periods) -> oldest→newest dict of lists."""
    if df is None or getattr(df, "empty", True):
        return None
    df = df.loc[:, sorted(df.columns)]
    if "Total Revenue" in df.index:
        df = df.loc[:, df.loc["Total Revenue"].notna()]
    df = df.iloc[:, -max_cols:]
    out = {"periods": [pd.Timestamp(c).strftime("%Y-%m-%d") for c in df.columns]}
    for r in rows:
        if r in df.index:
            out[r] = [None if v != v else float(v) for v in df.loc[r].tolist()]
    return out


INCOME_ROWS = ["Total Revenue", "Gross Profit", "Operating Income", "Net Income",
               "Diluted EPS", "Research And Development"]
CASH_ROWS   = ["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow",
               "Repurchase Of Capital Stock", "Cash Dividends Paid"]


STMT_TTL = 6 * 3600
_stmt_cache: dict = {}            # symbol -> (timestamp, {a_income, q_income, a_cash, q_cash})


def fetch_statements(sym: str) -> dict:
    """Annual/quarterly income and cash-flow series for one company, cached 6h."""
    sym = sym.upper().strip()
    hit = _stmt_cache.get(sym)
    if hit and time.time() - hit[0] < STMT_TTL:
        return hit[1]
    tk, out = yf.Ticker(sym), {}
    for key, attr, rows, n in (("q_income", "quarterly_income_stmt", INCOME_ROWS, 8),
                               ("a_income", "income_stmt", INCOME_ROWS, 5),
                               ("a_cash", "cashflow", CASH_ROWS, 5),
                               ("q_cash", "quarterly_cashflow", CASH_ROWS, 8)):
        try:
            out[key] = _stmt_series(getattr(tk, attr), rows, n)
        except Exception as e:
            print(f"Statements {attr} '{sym}': {e}")
    # statements come in the filing currency; show everything in USD (today's rate)
    cur = _fetch_fund_extra(sym).get("Fin Currency") or "USD"
    if cur != "USD":
        rate = fx_to_usd(cur)
        for key in ("q_income", "a_income", "a_cash", "q_cash"):
            st = out.get(key)
            if not st:
                continue
            out[key] = {k: (v if k == "periods" else
                            [x * rate if rate and _ok(x) else None for x in v])
                        for k, v in st.items()}
        out["fx"] = {"currency": cur, "rate": rate}
    if any(v for k, v in out.items() if k != "fx"):
        _stmt_cache[sym] = (time.time(), out)
    return out


def build_deep_dive(sym: str) -> dict | None:
    sym = sym.upper().strip()
    hit = _dive_cache.get(sym)
    if hit and time.time() - hit[0] < DIVE_TTL:
        return hit[1]
    quotes = _yahoo.get_quotes([sym])
    q = quotes[0] if quotes else None
    if not q or q.get("regularMarketPrice") is None:
        return None
    company = q.get("longName") or q.get("shortName") or sym

    def summary():
        try:
            d = _yahoo.get_json(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}",
                                {"modules": "assetProfile,secFilings,earningsHistory,earningsTrend"})
            return (d.get("quoteSummary", {}).get("result") or [None])[0] or {}
        except Exception as e:
            print(f"Deep dive summary '{sym}': {e}")
            return {}

    def statements():
        return fetch_statements(sym)

    def officers():
        for attempt in range(2):        # yfinance's crumb occasionally 401s once
            try:
                offs = yf.Ticker(sym).info.get("companyOfficers") or []
                if offs:
                    return offs
            except Exception:
                pass
            time.sleep(0.8)
        return []

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_sum, f_st = pool.submit(summary), pool.submit(statements)
        f_off, f_wiki = pool.submit(officers), pool.submit(_wiki_company, company, sym)
        f_fund = pool.submit(fetch_fundamentals, [sym])
        res, stmts, offs, wiki = f_sum.result(), f_st.result(), f_off.result(), f_wiki.result()
        fund = (f_fund.result() or [{}])[0]

    ap = res.get("assetProfile") or {}
    offs = offs or ap.get("companyOfficers") or []
    # Yahoo gives officer pay without a currency; for foreign filers it is ambiguous, so hide it
    pay_ok = not (stmts or {}).get("fx")
    filings = [{"type": f.get("type"), "date": f.get("date"), "title": f.get("title"),
                "url": f.get("edgarUrl")}
               for f in (res.get("secFilings") or {}).get("filings", [])]
    eh = [{"quarter": _raw(h.get("quarter")), "actual": _raw(h.get("epsActual")),
           "estimate": _raw(h.get("epsEstimate")), "surprise": _pct_or_none(_raw(h.get("surprisePercent")))}
          for h in (res.get("earningsHistory") or {}).get("history", [])]
    trend = [{"period": t.get("period"), "end": t.get("endDate"),
              "eps": _raw((t.get("earningsEstimate") or {}).get("avg")),
              "rev": _raw((t.get("revenueEstimate") or {}).get("avg")),
              "growth": _pct_or_none(_raw(t.get("growth")))}
             for t in (res.get("earningsTrend") or {}).get("trend", [])
             if t.get("period") in ("0q", "+1q", "0y", "+1y")]
    data = {
        "ticker": sym, "company": company,
        "price": q.get("regularMarketPrice"), "change": q.get("regularMarketChangePercent"),
        "marketCap": q.get("marketCap"),
        "summary": ap.get("longBusinessSummary", ""),
        "sector": ap.get("sector"), "industry": ap.get("industry"),
        "hq": ", ".join(x for x in (ap.get("city"), ap.get("state"), ap.get("country")) if x),
        "employees": ap.get("fullTimeEmployees"), "website": ap.get("website"),
        "ir": ap.get("irWebsite"),
        "officers": [{"name": re.sub(r"\s+", " ", o.get("name", "")).strip(), "title": o.get("title", ""),
                      "age": o.get("age"),
                      "pay": _raw(o.get("totalPay")) if pay_ok else None}
                     for o in offs[:10]],
        "filings": filings, "eps_history": eh, "eps_trend": trend,
        "wiki": wiki, "fund": fund, **stmts,
    }
    _dive_cache[sym] = (time.time(), data)
    return data


# ── Weekly picks: 10 companies to research each week ─────────────────────────
PICKS_FILE    = os.path.join(SCRIPT_DIR, "weekly_picks.json")
PICK_BUCKETS  = [("themes", "From your themes", 4), ("quality", "Quality growth", 3),
                 ("attention", "Rising attention", 3)]
PICK_COOLDOWN = 8                  # weeks before a company can be picked again
_picks_lock   = threading.Lock()


def _week_key(ts=None):
    """ISO week label like '2026-W47' (sorts chronologically as a string)."""
    d = pd.Timestamp.fromtimestamp(ts) if ts else pd.Timestamp.now()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _load_picks_file() -> dict:
    try:
        with open(PICKS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _pct_rank(values: dict) -> dict:
    """Percentile rank (0-1) of each key's value; missing values -> 0.5."""
    valid = sorted(v for v in values.values() if _ok(v))
    if not valid:
        return {k: 0.5 for k in values}
    n = len(valid)
    return {k: (sum(x <= v for x in valid) / n if _ok(v) else 0.5) for k, v in values.items()}


def build_weekly_picks(force: bool = False) -> dict:
    """This week's 10 picks; generated once per ISO week and saved to disk."""
    with _picks_lock:
        week = _week_key()
        store = _load_picks_file()
        if not force and week in store and store[week].get("picks"):
            return store[week]

        recent = {p["ticker"] for wk, v in store.items()
                  if wk != week and wk >= _week_key(time.time() - PICK_COOLDOWN * 7 * 86400)
                  for p in v.get("picks", [])}
        mine = set(_my_tickers())
        theme_of = {m: name for _id, name, _d, ms in THEMES for m in ms}

        # analyst attention over the last 30 days
        records = load_analyst_data()
        cutoff = time.time() - 30 * 86400
        attn, upgr = {}, {}
        for rec in records:
            acts = [h for h in rec["history"] if h["t"] >= cutoff]
            ups = sum(a["action"] == "up" for a in acts)
            downs = sum(a["action"] == "down" for a in acts)
            attn[rec["Ticker"]] = len(acts) + 2 * ups - 2 * downs
            upgr[rec["Ticker"]] = (ups, downs, len(acts))
        top_attn = sorted(attn, key=lambda s: -attn[s])[:150]
        pool = [s for s in dict.fromkeys(list(theme_of) + top_attn)
                if s not in mine and s not in recent and _is_us_stock_symbol(s)]
        rows = {r["Ticker"]: r for r in fetch_fundamentals(pool)}
        if not rows:
            return store.get(week, {"week": week, "picks": []})

        f = lambda col: _pct_rank({s: r.get(col) for s, r in rows.items()})
        growth, gm, om = f("Rev Growth %"), f("Gross Margin %"), f("Op Margin %")
        mom, ups = f("3M %"), f("Upside %")
        att = _pct_rank({s: attn.get(s) for s in rows})
        fcf = {s: 1.0 if _ok(r.get("FCF")) and r["FCF"] > 0 else 0.0 for s, r in rows.items()}
        quality = {s: (gm[s] + om[s] + fcf[s]) / 3 for s in rows}

        scores = {
            "themes":    {s: .30 * growth[s] + .25 * quality[s] + .20 * mom[s] + .15 * att[s] + .10 * ups[s]
                          for s in rows if s in theme_of},
            "quality":   {s: .45 * growth[s] + .45 * quality[s] + .10 * ups[s]
                          for s, r in rows.items()
                          if _ok(r.get("Rev Growth %")) and r["Rev Growth %"] > 10
                          and _ok(r.get("Op Margin %")) and r["Op Margin %"] > 0 and fcf[s]},
            "attention": {s: .60 * att[s] + .25 * mom[s] + .15 * ups[s]
                          for s in rows if attn.get(s, 0) > 0},
        }

        def reason(s, bucket):
            r, bits = rows[s], []
            if bucket == "themes":
                bits.append(f"In {theme_of[s]}")
            if _ok(r.get("Rev Growth %")):
                bits.append(f"revenue {r['Rev Growth %']:+.0f}% YoY")
            if bucket == "quality" and _ok(r.get("Op Margin %")):
                bits.append(f"{r['Op Margin %']:.0f}% op margin")
            u, d, n = upgr.get(s, (0, 0, 0))
            if bucket == "attention" and n:
                bits.append(f"{n} analyst actions in 30d" + (f" ({u} upgrades)" if u else ""))
            if _ok(r.get("3M %")) and bucket != "quality":
                bits.append(f"{r['3M %']:+.0f}% over 3M")
            if _ok(r.get("Upside %")):
                bits.append(f"{r['Upside %']:+.0f}% to target")
            return " · ".join(bits[:4])

        picks, used, per_sector = [], set(), {}
        for bucket, label, n in PICK_BUCKETS:
            for s in sorted(scores[bucket], key=lambda s: -scores[bucket][s]):
                if sum(p["bucket"] == bucket for p in picks) >= n:
                    break
                sec = rows[s].get("Sector") or "?"
                if s in used or per_sector.get(sec, 0) >= 3:
                    continue
                used.add(s)
                per_sector[sec] = per_sector.get(sec, 0) + 1
                picks.append({"ticker": s, "company": rows[s].get("Company", ""),
                              "bucket": bucket, "label": label,
                              "score": round(scores[bucket][s], 3), "reason": reason(s, bucket),
                              "sector": rows[s].get("Sector")})
        entry = {"week": week, "generated": time.time(), "picks": picks}
        store[week] = entry
        # keep the last ~6 months of history
        store = dict(sorted(store.items())[-26:])
        try:
            with open(PICKS_FILE, "w") as fh:
                json.dump(store, fh, indent=1)
        except Exception as e:
            print(f"Picks write: {e}")
        return entry


# ── Learn: lesson schedule, live examples and quizzes ────────────────────────
LEARN_CADENCE_DAYS = 2


def _learn_slot(ts=None) -> int:
    """Rotation slot: changes every LEARN_CADENCE_DAYS days."""
    d = pd.Timestamp.fromtimestamp(ts) if ts else pd.Timestamp.now()
    return d.toordinal() // LEARN_CADENCE_DAYS


def scheduled_lesson(slot=None) -> dict:
    return LESSONS[(slot if slot is not None else _learn_slot()) % len(LESSONS)]


def learn_rows() -> list:
    """Watchlist fundamentals plus derived metrics used by lesson examples."""
    tickers = load_tickers()
    rows = fetch_fundamentals(tickers)
    hists = get_histories_1y(tickers + ["^GSPC"])
    spx_1y = _pct_full(hists.get("^GSPC"))
    for r in rows:
        mc, cash, debt, fcf = r.get("Market Cap"), r.get("Cash"), r.get("Debt"), r.get("FCF")
        r["Net Cash"] = cash - debt if _ok(cash) and _ok(debt) else None
        r["EV"] = mc + debt - cash if _ok(mc) and _ok(cash) and _ok(debt) else None
        r["FCF Yield %"] = fcf / mc * 100 if _ok(fcf) and _ok(mc) and mc else None
        g, om = r.get("Rev Growth %"), r.get("Op Margin %")
        r["Rule of 40"] = g + om if _ok(g) and _ok(om) and abs(om) < 500 else None
        ser = hists.get(r["Ticker"])
        for win in (50, 200):
            ma = ser.rolling(win).mean().iloc[-1] if ser is not None and len(ser) >= win else None
            r[f"vs {win}D %"] = (ser.iloc[-1] / ma - 1) * 100 if _ok(ma) and ma else None
        r["vs S&P 1Y"] = r["1Y %"] - spx_1y if _ok(r.get("1Y %")) and _ok(spx_1y) else None
    return rows


def _shuffle_question(q: dict, salt: str) -> dict:
    """Stable per-question option shuffle (the library lists the answer first)."""
    import random
    import zlib
    order = list(range(len(q["options"])))
    random.Random(zlib.crc32((q["q"] + salt).encode())).shuffle(order)
    return {"q": q["q"], "options": [q["options"][i] for i in order],
            "answer": order.index(q["answer"]), "why": q["why"]}


def _live_question(lesson: dict, rows: list, salt: str) -> dict | None:
    """'Which of your stocks has the highest X right now?' from live data."""
    ex = lesson.get("example")
    if not ex:
        return None
    import random
    import zlib
    m = ex["metric"]
    vals = [(r["Ticker"], r.get(m)) for r in rows
            if isinstance(r.get(m), (int, float)) and _ok(r.get(m))
            and (not ex.get("positive_only") or r[m] > 0)]
    if len(vals) < 3:
        return None
    rng = random.Random(zlib.crc32((lesson["id"] + salt).encode()))
    pick = rng.sample(vals, min(4, len(vals)))
    best = max(pick, key=lambda kv: kv[1])
    fmt = lambda v: _fmt_metric(m, v)
    return {"q": f"Live data: which of these stocks in your watchlist has the highest {ex['label']} right now?",
            "options": [t for t, _ in pick], "answer": [t for t, _ in pick].index(best[0]),
            "why": " · ".join(f"{t} {fmt(v)}" for t, v in sorted(pick, key=lambda kv: -kv[1])),
            "live": True}


def build_quiz(mode: str, lesson_id: str | None, done: list, salt: str) -> dict:
    import random
    import zlib
    if mode == "review":
        rng = random.Random(zlib.crc32(salt.encode()))
        done_ids = [i for i in (done or []) if i in LESSON_BY_ID]
        studied = [(lid, q) for lid in done_ids for q in LESSON_BY_ID[lid]["quiz"]]
        others = [(l["id"], q) for l in LESSONS if l["id"] not in done_ids for q in l["quiz"]]
        chosen = rng.sample(studied, min(5, len(studied)))
        if len(chosen) < 5:            # top up from the rest of the library
            chosen += rng.sample(others, min(5 - len(chosen), len(others)))
        qs = [{**_shuffle_question(q, salt), "lesson": lid} for lid, q in chosen]
        n_studied = sum(lid in done_ids for lid, _ in chosen)
        title = (f"Mixed review · {len(qs)} questions"
                 + (f" ({n_studied} from lessons you’ve completed)" if n_studied else " from across the library"))
        return {"mode": "review", "lesson": None, "title": title, "questions": qs, "salt": salt}
    lesson = LESSON_BY_ID[lesson_id]
    qs = [{**_shuffle_question(q, salt), "lesson": lesson_id} for q in lesson["quiz"]]
    try:
        live = _live_question(lesson, learn_rows(), salt)
    except Exception as e:
        print(f"Live question: {e}")
        live = None
    if live:
        qs.append({**live, "lesson": lesson_id})
    return {"mode": "lesson", "lesson": lesson_id, "title": f"Quiz · {lesson['title']}",
            "questions": qs, "salt": salt}


def analyst_window(records: list, window: str, sort: str, headlines: list | None = None):
    """Rank stocks by analyst attention within the window: dated rating/price-target
    actions (Yahoo) plus analyst-related headlines. Returns (rows, totals)."""
    cutoff = time.time() - ANALYST_WINDOWS.get(window, 30) * 86400
    heads_by = {}
    for h in headlines or []:
        if h["time"] >= cutoff:
            for t in dict.fromkeys(h["tickers"]):
                heads_by.setdefault(t, []).append(h)
    rows = []
    tot = {"actions": 0, "up": 0, "down": 0, "init": 0, "stocks": 0, "heads": 0}
    for rec in records:
        acts  = [h for h in rec["history"] if h["t"] >= cutoff]
        heads = heads_by.get(rec["Ticker"], [])
        if not acts and not heads:
            continue
        tot["heads"] += len(heads)
        ups   = sum(a["action"] == "up" for a in acts)
        downs = sum(a["action"] == "down" for a in acts)
        inits = sum(a["action"] == "init" for a in acts)
        tot["actions"] += len(acts); tot["up"] += ups; tot["down"] += downs
        tot["init"] += inits; tot["stocks"] += 1
        price, target = rec.get("Price"), rec.get("target")
        rows.append({
            **{k: rec.get(k) for k in ("Ticker", "Company", "Price", "1D %", "Market Cap", "Earnings",
                                       "ratings", "target", "targetHi", "targetLo",
                                       "recKey", "recMean", "analysts")},
            "actions": acts, "n": len(acts), "ups": ups, "downs": downs, "inits": inits,
            "heads": len(heads), "score": len(acts) + len(heads),
            "firms": len({a["firm"] for a in acts}),
            "ptUp":   sum(a["ptAct"] == "Raises" for a in acts),
            "ptDown": sum(a["ptAct"] == "Lowers" for a in acts),
            "upside": (target / price - 1) * 100 if _ok(price) and _ok(target) and price else None,
        })
    keys = {
        "coverage":   lambda r: (-r["score"], -r["firms"]),
        "upgrades":   lambda r: (-r["ups"], -(r["ups"] - r["downs"]), -r["score"]),
        "downgrades": lambda r: (-r["downs"], -(r["downs"] - r["ups"]), -r["score"]),
        "upside":     lambda r: (-(r["upside"] if r["upside"] is not None else -1e9), -r["score"]),
    }
    rows.sort(key=keys.get(sort, keys["coverage"]))
    return rows[:ANALYST_MAX_ROWS], tot

# ── Market map data (FinViz-style heatmap) ───────────────────────────────────
SP500_FILE = os.path.join(SCRIPT_DIR, "sp500_cache.json")
SP500_URL  = ("https://raw.githubusercontent.com/datasets/"
              "s-and-p-500-companies/main/data/constituents.csv")
SP500_TTL  = 7 * 86400
MAP_TTL    = 5 * 60

GICS_LABEL = {
    "Information Technology": "Technology", "Financials": "Financials",
    "Health Care": "Health Care", "Communication Services": "Communication",
    "Consumer Discretionary": "Cons. Discretionary", "Industrials": "Industrials",
    "Consumer Staples": "Cons. Staples", "Energy": "Energy", "Utilities": "Utilities",
    "Real Estate": "Real Estate", "Materials": "Materials",
}
YAHOO_SECTOR_LABEL = {yahoo: label for label, yahoo, _ in SECTORS}

# value, trading days back (None = live/intraday), color scale ±%, label
MAP_PERIODS = [
    ("1H", None, 1,  "past hour"),
    ("1D", None, 3,  "today"),
    ("1W", 5,    6,  "past week"),
    ("2W", 10,   8,  "past 2 weeks"),
    ("1M", 21,   10, "past month"),
    ("3M", 63,   15, "past 3 months"),
    ("6M", 126,  20, "past 6 months"),
    ("1Y", 252,  30, "past year"),
]
MAP_SPAN  = {p: s for p, _, s, _ in MAP_PERIODS}
MAP_LABEL = {p: l for p, _, _, l in MAP_PERIODS}

_sp500 = {"ts": 0.0, "rows": {}}
_sp500_lock = threading.Lock()
_map_cache: dict = {}             # key -> (timestamp, DataFrame)
_map_lock = threading.Lock()
_h1_cache: dict = {}              # symbol -> (timestamp, % change over the last hour)


def load_sp500() -> dict:
    """S&P 500 members -> {name, sector, industry}; memory → disk (7d) → GitHub CSV."""
    with _sp500_lock:
        if _sp500["rows"] and time.time() - _sp500["ts"] < SP500_TTL:
            return _sp500["rows"]
        disk = None
        if os.path.exists(SP500_FILE):
            try:
                with open(SP500_FILE) as f:
                    disk = json.load(f)
                if time.time() - disk.get("ts", 0) < SP500_TTL:
                    _sp500.update(ts=disk["ts"], rows=disk["rows"])
                    return _sp500["rows"]
            except Exception:
                disk = None
        try:
            df = pd.read_csv(SP500_URL)
            rows = {
                str(r["Symbol"]).strip().replace(".", "-"): {
                    "name":     r["Security"],
                    "sector":   GICS_LABEL.get(r["GICS Sector"], r["GICS Sector"]),
                    "industry": r["GICS Sub-Industry"],
                } for r in df.to_dict("records")}
            _sp500.update(ts=time.time(), rows=rows)
            with open(SP500_FILE, "w") as f:
                json.dump(_sp500, f)
        except Exception as e:
            print(f"S&P 500 list: {e}")
            if disk:                                  # stale beats nothing
                _sp500.update(ts=time.time() - SP500_TTL + 3600, rows=disk["rows"])
        return _sp500["rows"]


def get_hour_changes(symbols: list) -> dict:
    """% change over the last 60 minutes of trading (5-minute bars), cached 5 min."""
    now = time.time()
    out, missing = {}, []
    for s in symbols:
        hit = _h1_cache.get(s)
        if hit and now - hit[0] < MAP_TTL:
            out[s] = hit[1]
        else:
            missing.append(s)
    if missing:
        try:
            raw = yf.download(missing, period="2d", interval="5m", progress=False,
                              auto_adjust=True, threads=True)
            closes = raw["Close"] if "Close" in raw else pd.DataFrame()
            if isinstance(closes, pd.Series):
                closes = closes.to_frame(name=missing[0])
            for s in missing:
                if s not in closes.columns:
                    continue
                ser = closes[s].dropna()
                if len(ser) < 2:
                    continue
                past = ser[ser.index <= ser.index[-1] - pd.Timedelta(minutes=60)]
                if past.empty:
                    continue
                pct = float((ser.iloc[-1] / past.iloc[-1] - 1) * 100)
                _h1_cache[s] = (now, pct)
                out[s] = pct
        except Exception as e:
            print(f"Intraday download error: {e}")
    return out


def _map_meta(symbols: list) -> dict:
    """Name/sector/industry for each symbol: S&P table first, Yahoo profile otherwise."""
    sp = load_sp500()
    meta = {s: sp[s] for s in symbols if s in sp}
    rest = [s for s in symbols if s not in meta]
    if rest:
        _yahoo.ready()
        with ThreadPoolExecutor(max_workers=8) as pool:
            extras = dict(zip(rest, pool.map(_fetch_fund_extra, rest)))
        for s in rest:
            ex = extras.get(s) or {}
            sec = ex.get("Sector")
            meta[s] = {"name": None,
                       "sector": YAHOO_SECTOR_LABEL.get(sec, sec) or "Other",
                       "industry": ex.get("Industry") or "Other"}
    return meta


def build_map_frame(universe: str, force: bool = False) -> pd.DataFrame:
    """One row per stock with sector, industry, cap and % change for every daily period."""
    symbols = list(load_sp500()) if universe == "sp500" else list(dict.fromkeys(load_tickers()))
    key = (universe, tuple(symbols) if universe != "sp500" else None)
    with _map_lock:
        hit = _map_cache.get(key)
        if hit and not force and time.time() - hit[0] < MAP_TTL:
            return hit[1]
        if not symbols:
            return pd.DataFrame()
        meta   = _map_meta(symbols)
        quotes = {q["symbol"]: q for q in _yahoo.get_quotes(symbols)}
        if force:
            for s in symbols:
                _hist_cache.pop(s, None)
        hists = get_histories_1y(symbols)
        rows = []
        for s in symbols:
            q, ser, m = quotes.get(s) or {}, hists.get(s), meta.get(s) or {}
            price = q.get("regularMarketPrice")
            if price is None and ser is None:
                continue
            row = {
                "Ticker": s,
                "Company": q.get("shortName") or q.get("longName") or m.get("name") or s,
                "Sector": m.get("sector") or "Other",
                "Industry": m.get("industry") or "Other",
                "Price": price if price is not None else float(ser.iloc[-1]),
                "Market Cap": q.get("marketCap"),
                "1D %": q.get("regularMarketChangePercent", _pct_back(ser, 1)),
            }
            for p, n, _s, _l in MAP_PERIODS:
                if n is None:
                    continue
                if ser is not None and len(ser) > 200 and n >= len(ser):
                    n = len(ser) - 1                     # 1Y on a series a day short
                row[f"{p} %"] = _pct_back(ser, n)
            rows.append(row)
        df = pd.DataFrame(rows)
        _map_cache[key] = (time.time(), df)
        return df


# ── Format helpers ────────────────────────────────────────────────────────────
def _ok(v):
    return v is not None and not (isinstance(v, float) and v != v)

def _pct(v, d=2):
    if not _ok(v):
        return "—"
    return f"{0:.{d}f}%" if round(v, d) == 0 else f"{v:+.{d}f}%"     # no "-0.0%"

def _price(v):
    return f"${v:,.2f}" if _ok(v) else "—"

def _num(v, d=1):
    return f"{v:,.{d}f}" if _ok(v) else "—"

def _large(v):
    if not _ok(v): return "—"
    if v < 0: return "−" + _large(-v)
    if v >= 1e12: return f"${v/1e12:.2f}T"
    if v >= 1e9:  return f"${v/1e9:.1f}B"
    if v >= 1e6:  return f"${v/1e6:.0f}M"
    return f"${v:,.0f}"

def _tone(v):
    if not _ok(v) or abs(v) < 0.005:
        return "flat"
    return "up" if v > 0 else "down"

def _time_ago(ts: float) -> str:
    mins = max(0, int((time.time() - ts) / 60))
    if mins < 60:
        return f"{mins}m ago"
    if mins < 48 * 60:
        return f"{mins // 60}h ago"
    return f"{mins // 1440}d ago"

def _earnings_in(ts):
    """Days until an upcoming earnings date, or None."""
    if not _ok(ts) or not ts:
        return None
    days = (ts - time.time()) / 86400
    return int(days) if days > -1 else None

def _earnings_stat(ts):
    d = _earnings_in(ts)
    if d is None:
        return None
    when = time.strftime("%b %d", time.localtime(ts)).replace(" 0", " ")
    return ("Earnings", f"{when} ({d}d)" if d > 0 else f"{when} (today)",
            "amber" if d <= 14 else "")

def _fmt_idx(price, sym):
    if not _ok(price): return "—"
    if sym == "^TNX":  return f"{price:.3f}%"
    return f"{price:,.2f}"

# ── UI primitives ─────────────────────────────────────────────────────────────
def _cx(*parts):
    return " ".join(p for p in parts if p)

def _kids(*items):
    return [i for i in items if i is not None]

def _btn(label, id_, kind=""):
    return html.Button(label, id=id_, n_clicks=0, className=_cx("btn", kind))

def _page_head(title, sub, actions=None):
    return html.Div([
        html.Div([html.H1(title, className="page-title"), html.Div(sub, className="page-sub")]),
        html.Div(actions or [], className="page-actions"),
    ], className="page-head")

def _panel(children, title=None, sub=None, right=None, className="", **kw):
    # note: Dash components with no children are falsy, so test against None
    head = None
    if title is not None or right is not None:
        head = html.Div([
            html.Div(_kids(html.Div(title, className="panel-title") if title is not None else None,
                           html.Div(sub, className="panel-sub") if sub is not None else None)),
            html.Div(right) if right is not None else None,
        ], className="panel-head")
    body = children if isinstance(children, list) else [children]
    return html.Div(_kids(head, *body), className=_cx("panel", className), **kw)

def _field(label, control, hint=None, className="", id=None):
    kw = {"id": id} if id else {}
    return html.Div(_kids(html.Div(label, className="field-label"), control,
                          html.Div(hint, className="field-hint") if hint else None),
                    className=_cx("field", className), **kw)

PERSIST = dict(persistence=True, persistence_type="local")   # remember user choices


def _seg(id_, options, value):
    return dcc.RadioItems(id=id_, options=options, value=value, inline=True, className="seg",
                          **PERSIST)

def _empty(msg, warn=False):
    return html.Div(msg, className=_cx("empty", "empty-warn" if warn else ""))

def _chip(v):
    return html.Span(_pct(v), className=f"chip chip-{_tone(v)}")

def _spark_src(values, w=76, h=28, stretch=False):
    vals = [float(v) for v in (values or []) if _ok(v)]
    if len(vals) < 2:
        return None
    lo, hi = min(vals), max(vals)
    rng  = (hi - lo) or 1
    step = w / (len(vals) - 1)
    pts  = [(i * step, h - 2 - (v - lo) / rng * (h - 4)) for i, v in enumerate(vals)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f"0,{h} " + line + f" {w},{h}"
    color = GREEN if vals[-1] >= vals[0] else RED
    par = " preserveAspectRatio='none'" if stretch else ""
    svg = (f"<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}' "
           f"viewBox='0 0 {w} {h}'{par}>"
           f"<polygon points='{area}' fill='{color}' fill-opacity='0.10'/>"
           f"<polyline points='{line}' fill='none' stroke='{color}' stroke-width='1.6' "
           f"stroke-linejoin='round' stroke-linecap='round' vector-effect='non-scaling-stroke'/></svg>")
    return "data:image/svg+xml;utf8," + urllib.parse.quote(svg)

def _quote_card(ticker, id_type, sel_color=None, *, company="", price=None, change=None,
                spark=None, stats=(), note=None, badge=None, extra=None, earnings=None):
    """Unified clickable stock card used by every tab. `earnings` (epoch) adds an
    'ER 5d' badge when a report is due within two weeks."""
    src = _spark_src(spark)
    badges = []
    ed = _earnings_in(earnings)
    if ed is not None and ed <= 14:
        badges.append(html.Span("ER today" if ed == 0 else f"ER {ed}d", className="badge badge-hot",
                                title="Earnings " + time.strftime("%b %d", time.localtime(earnings))))
    if badge:
        badges.append(html.Span(badge, className="badge badge-hot"))
    star = (html.Span("★", className="qcard-star", title="In your watchlist (tickers.txt)")
            if ticker in _my_tickers() else None)
    return html.Div(
        id={"type": id_type, "ticker": ticker},
        n_clicks=0, tabIndex="0", role="button",
        className=_cx("qcard", "is-selected" if sel_color else ""),
        style={"--sel-color": sel_color} if sel_color else {},
        children=_kids(
            html.Div(className="qcard-swatch"),
            html.Div([
                html.Div(_kids(html.Span(ticker, className="qcard-sym"), star), className="qcard-symrow"),
                html.Img(src=src, className="qcard-spark") if src else None,
            ], className="qcard-top"),
            html.Div(company or "\u00a0", className="qcard-name", title=company),
            html.Div([html.Span(_price(price), className="qcard-price"), _chip(change)],
                     className="qcard-pricerow"),
            extra,
            html.Div([html.Span([html.Span(k, className="stat-k"),
                                 html.Span(v, className=_cx("stat-v", cls))])
                      for k, v, cls in stats] +
                     ([html.Span(badges, className="qcard-badges")] if badges else []),
                     className="qcard-stats") if (stats or badges) else None,
            html.Div(note, className="qcard-note", title=note) if note else None,
        ),
    )

_my_tickers_cache = {"ts": 0.0, "set": frozenset()}


def _my_tickers():
    """The user's core watchlist (tickers.txt), re-read at most once a minute."""
    if time.time() - _my_tickers_cache["ts"] > 60:
        try:
            _my_tickers_cache.update(ts=time.time(), set=frozenset(load_tickers()))
        except Exception:
            _my_tickers_cache["ts"] = time.time()
    return _my_tickers_cache["set"]


def _sel_color(ticker, selected):
    return CHART_COLORS[selected.index(ticker) % len(CHART_COLORS)] if ticker in selected else None


def _headline_items(pool: list, sel=(), limit=40):
    sel = set(sel or [])
    items = [
        html.A([
            html.Div(h["title"], className="news-title"),
            html.Div([
                html.Span(h["publisher"]), html.Span("·"), html.Span(_time_ago(h["time"])),
                *[html.Span(t, className=_cx("news-tk", "is-sel" if t in sel else ""))
                  for t in sorted(h["tickers"], key=lambda t: t not in sel)[:6]],
            ], className="news-meta"),
        ], href=h["link"], target="_blank", rel="noopener noreferrer", className="news-item")
        for h in pool[:limit]
    ]
    return items or _empty("No headlines")

# ── Deep dive UI pieces ───────────────────────────────────────────────────────
def _period_label(p: str, annual: bool) -> str:
    d = pd.Timestamp(p)
    return f"FY{d.year}" if annual else f"{d.strftime('%b')} '{d.strftime('%y')}"


def _margin_pct(num, den):
    return num / den * 100 if _ok(num) and _ok(den) and den else None


def _drivers(d: dict) -> list:
    """Plain-language 'what's driving results' bullets from the numbers."""
    out = []
    ai, ac = d.get("a_income") or {}, d.get("a_cash") or {}
    per = ai.get("periods", [])
    rev = ai.get("Total Revenue", [])
    pairs = [(p, v) for p, v in zip(per, rev) if _ok(v) and v > 0]
    if len(pairs) >= 2:
        (p0, v0), (p1, v1) = pairs[0], pairs[-1]
        yrs = max(1, len(pairs) - 1)
        cagr = ((v1 / v0) ** (1 / yrs) - 1) * 100
        out.append(("up" if cagr > 0 else "down",
                    f"Revenue went from {_large(v0)} (FY{p0[:4]}) to {_large(v1)} (FY{p1[:4]}) — "
                    f"{cagr:+.0f}% a year" + (f", {v1 / v0:.1f}× in {yrs} years." if v1 / v0 >= 2 else ".")))
    elif rev and not any(_ok(v) and v > 0 for v in rev):
        out.append(("flat", "Pre-revenue: no sales reported yet — the investment case rests on "
                            "technology, licensing and its commercial roadmap."))

    def first_last_margin(row):
        ms = [_margin_pct(n, r) for n, r in zip(ai.get(row, []), rev)]
        ms = [(p, m) for p, m in zip(per, ms) if m is not None and abs(m) < 1000]
        return (ms[0], ms[-1]) if len(ms) >= 2 else (None, ms[-1] if ms else None)

    first, last = first_last_margin("Gross Profit")
    if first and last and abs(last[1] - first[1]) >= 2:
        verb = "expanded" if last[1] > first[1] else "compressed"
        out.append(("up" if verb == "expanded" else "down",
                    f"Gross margin {verb} from {first[1]:.0f}% (FY{first[0][:4]}) "
                    f"to {last[1]:.0f}% (FY{last[0][:4]})."))
    _f, last = first_last_margin("Operating Income")
    if last:
        out.append(("up" if last[1] > 0 else "down",
                    f"Operating margin of {last[1]:.0f}% in FY{last[0][:4]}." if last[1] > 0 else
                    f"Still loss-making at the operating line ({last[1]:.0f}% margin in FY{last[0][:4]})."))
    rd, r_last = (ai.get("Research And Development") or [None])[-1], (rev or [None])[-1]
    rd_pct = _margin_pct(rd, r_last)
    if rd_pct and 3 <= rd_pct < 1000:
        out.append(("flat", f"Reinvests {rd_pct:.0f}% of revenue in R&D."))
    fcf = [v for v in ac.get("Free Cash Flow", []) if _ok(v)]
    if fcf:
        f_last = fcf[-1]
        pct = _margin_pct(f_last, r_last)
        out.append(("up" if f_last > 0 else "down",
                    f"Generated {_large(f_last)} of free cash flow last fiscal year"
                    + (f" ({pct:.0f}% of revenue)." if pct and 0 < pct < 200 else ".")
                    if f_last > 0 else f"Burned {_large(-f_last)} of free cash flow last fiscal year."))
    bb = [v for v in ac.get("Repurchase Of Capital Stock", []) if _ok(v)]
    if bb and bb[-1] < -1e8:
        out.append(("up", f"Returned {_large(-bb[-1])} to shareholders through buybacks last year."))
    eh = [h for h in d.get("eps_history", []) if _ok(h.get("actual")) and _ok(h.get("estimate"))]
    if eh:
        beats = sum(h["actual"] >= h["estimate"] for h in eh)
        surp = [h["surprise"] for h in eh if _ok(h.get("surprise"))]
        out.append(("up" if beats >= len(eh) / 2 else "down",
                    f"Beat EPS estimates in {beats} of the last {len(eh)} quarters"
                    + (f" (average surprise {sum(surp) / len(surp):+.1f}%)." if surp else ".")))
    nxt = next((t for t in d.get("eps_trend", []) if t["period"] == "+1y"), None)
    cur = next((t for t in d.get("eps_trend", []) if t["period"] == "0y"), None)
    if nxt and _ok(nxt.get("eps")) and nxt["eps"] < 0:
        # growth % is misleading for losses — state the expected loss instead
        out.append(("down", f"Analysts expect a loss of ${-nxt['eps']:.2f}/share next fiscal year"
                            + (f" (vs ${-cur['eps']:.2f} this year)." if cur and _ok(cur.get("eps"))
                               and cur["eps"] < 0 else ".")))
    elif nxt and _ok(nxt.get("growth")):
        out.append(("up" if nxt["growth"] > 0 else "down",
                    f"Analysts expect EPS {nxt['growth']:+.0f}% next fiscal year (FY ending {nxt['end'][:7]})."))
    fund = d.get("fund") or {}
    cash, debt = fund.get("Cash"), fund.get("Debt")
    if _ok(cash) and _ok(debt):
        net = cash - debt
        out.append(("up" if net > 0 else "flat",
                    f"Net cash of {_large(net)} on the balance sheet." if net > 0 else
                    f"Net debt of {_large(-net)} on the balance sheet."))
    return out


def _money_scale(*series):
    """Pick a $B/$M unit for chart axes from the largest absolute value."""
    vals = [abs(v) for s in series for v in (s or []) if _ok(v)]
    big = max(vals) if vals else 0
    return (1e9, "B") if big >= 1e9 else (1e6, "M") if big >= 1e6 else (1e3, "K")


def _scaled(vals, div):
    return [v / div if _ok(v) else None for v in (vals or [])]


def _fin_fig(st: dict, annual: bool):
    """Revenue & net income bars with operating-margin line."""
    if not st or not st.get("Total Revenue"):
        return _empty_fig("No income statement data")
    x = [_period_label(p, annual) for p in st["periods"]]
    rev, ni = st.get("Total Revenue", []), st.get("Net Income", [None] * len(x))
    om = [_margin_pct(o, r) for o, r in zip(st.get("Operating Income", [None] * len(x)), rev)]
    om = [m if m is not None and abs(m) < 500 else None for m in om]
    div, unit = _money_scale(rev, ni)
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Bar(x=x, y=_scaled(rev, div), name="Revenue", marker=dict(color=ACCENT, cornerradius=3),
                         hovertemplate="Revenue  <b>%{customdata}</b><extra></extra>",
                         customdata=[_large(v) for v in rev]), secondary_y=False)
    fig.add_trace(go.Bar(x=x, y=_scaled(ni, div), name="Net income",
                         marker=dict(color=[GREEN if (v or 0) >= 0 else RED for v in ni], cornerradius=3),
                         hovertemplate="Net income  <b>%{customdata}</b><extra></extra>",
                         customdata=[_large(v) if _ok(v) and v >= 0 else
                                     ("−" + _large(-v) if _ok(v) else "—") for v in ni]),
                  secondary_y=False)
    if any(m is not None for m in om):
        fig.add_trace(go.Scatter(x=x, y=om, name="Operating margin", mode="lines+markers",
                                 line=dict(color=AMBER, width=2), marker=dict(size=6),
                                 hovertemplate="Op margin  <b>%{y:.1f}%</b><extra></extra>"),
                      secondary_y=True)
    _style_fig(fig, top=30)
    fig.update_layout(barmode="group", bargap=0.3, hovermode="x unified")
    fig.update_xaxes(showspikes=False, type="category")
    fig.update_yaxes(side="left", tickprefix="$", ticksuffix=unit, tickformat=",.0f",
                     secondary_y=False)
    fig.update_yaxes(side="right", ticksuffix="%", showgrid=False, secondary_y=True,
                     tickfont=dict(size=10.5, color=AMBER))
    return fig


def _eps_fig(d: dict):
    hist = [h for h in d.get("eps_history", []) if _ok(h.get("quarter"))]
    fut  = [t for t in d.get("eps_trend", []) if t["period"] in ("0q", "+1q") and _ok(t.get("eps"))]
    if not hist and not fut:
        return _empty_fig("No EPS data")
    lab = lambda ts: "Q " + pd.Timestamp(ts, unit="s").strftime("%b '%y")
    fig = go.Figure()
    xs = [lab(h["quarter"]) for h in hist]
    fig.add_trace(go.Bar(
        x=xs, y=[h["actual"] for h in hist], name="Reported EPS",
        marker=dict(color=[GREEN if _ok(h["actual"]) and _ok(h["estimate"]) and h["actual"] >= h["estimate"]
                           else RED for h in hist], cornerradius=3),
        customdata=[f"{h['surprise']:+.1f}%" if _ok(h.get("surprise")) else "—" for h in hist],
        hovertemplate="Reported  <b>$%{y:.2f}</b>  surprise %{customdata}<extra></extra>"))
    fig.add_trace(go.Scatter(
        x=xs + ["Est. " + pd.Timestamp(t["end"]).strftime("%b '%y") for t in fut],
        y=[h["estimate"] for h in hist] + [t["eps"] for t in fut],
        name="Consensus estimate", mode="markers",
        marker=dict(symbol="diamond", size=10, color=SURFACE, line=dict(color=TEXT, width=1.5)),
        hovertemplate="Estimate  <b>$%{y:.2f}</b><extra></extra>"))
    if fut:
        fig.add_trace(go.Bar(
            x=["Est. " + pd.Timestamp(t["end"]).strftime("%b '%y") for t in fut], y=[t["eps"] for t in fut],
            name="Next quarters (est.)", marker=dict(color="rgba(62,80,121,0.18)",
                                                     line=dict(color=ACCENT, width=1), cornerradius=3),
            hoverinfo="skip"))
    _style_fig(fig, top=30)
    fig.update_layout(bargap=0.35, hovermode="x unified")
    fig.update_xaxes(showspikes=False, type="category")
    fig.update_yaxes(tickprefix="$", side="left")
    return fig


def _cash_fig(st: dict, annual: bool):
    if not st or not st.get("periods"):
        return _empty_fig("No cash-flow data")
    x = [_period_label(p, annual) for p in st["periods"]]
    div, unit = _money_scale(*(st.get(r) for r in ("Operating Cash Flow", "Capital Expenditure",
                                                    "Free Cash Flow")))
    fig = go.Figure()
    for row, name, color in (("Operating Cash Flow", "Operating cash flow", "#7989a7"),
                             ("Capital Expenditure", "Capex", "#c0b7be")):
        if st.get(row):
            fig.add_trace(go.Bar(x=x, y=_scaled(st[row], div), name=name, marker=dict(color=color, cornerradius=3),
                                 customdata=[_large(abs(v)) if _ok(v) else "—" for v in st[row]],
                                 hovertemplate=f"{name}  <b>%{{customdata}}</b><extra></extra>"))
    if st.get("Free Cash Flow"):
        fig.add_trace(go.Scatter(x=x, y=_scaled(st["Free Cash Flow"], div), name="Free cash flow",
                                 mode="lines+markers", line=dict(color=GREEN, width=2.5),
                                 marker=dict(size=7),
                                 customdata=[(_large(v) if v >= 0 else "−" + _large(-v)) if _ok(v) else "—"
                                             for v in st["Free Cash Flow"]],
                                 hovertemplate="FCF  <b>%{customdata}</b><extra></extra>"))
    _style_fig(fig, top=30)
    fig.update_layout(barmode="group", bargap=0.3, hovermode="x unified")
    fig.update_xaxes(showspikes=False, type="category")
    fig.update_yaxes(tickprefix="$", ticksuffix=unit, tickformat=",.0f", side="left")
    return fig


def _fin_table(st: dict, annual: bool):
    if not st or not st.get("periods"):
        return None
    labels = [_period_label(p, annual) for p in st["periods"]]
    lines = [("Total Revenue", "Revenue"), ("Gross Profit", "Gross profit"),
             ("Operating Income", "Operating income"), ("Net Income", "Net income"),
             ("Research And Development", "R&D"), ("Diluted EPS", "Diluted EPS")]
    head = html.Tr([html.Th("")] + [html.Th(l) for l in labels])
    body = []
    rev = st.get("Total Revenue") or []
    for key, name in lines:
        vals = st.get(key)
        if not vals or not any(_ok(v) for v in vals):
            continue
        fmt = (lambda v: f"${v:.2f}" if _ok(v) else "—") if key == "Diluted EPS" else \
              (lambda v: (_large(v) if v >= 0 else "−" + _large(-v)) if _ok(v) else "—")
        body.append(html.Tr([html.Td(name)] + [html.Td(fmt(v), className=_tone(v) if key == "Net Income" else "")
                                                for v in vals]))
        if key == "Total Revenue" and len(vals) > 1:
            def growth(lag):
                return [((vals[i] / vals[i - lag] - 1) * 100 if i >= lag and _ok(vals[i])
                         and _ok(vals[i - lag]) and vals[i - lag] > 0 else None)
                        for i in range(len(vals))]
            # quarters: sequential growth always, YoY (4 back) once enough history exists
            rows = [("Growth YoY", growth(1))] if annual else [("Growth QoQ", growth(1))]
            if not annual and len(vals) > 4:
                rows.append(("Growth YoY", growth(4)))
            for name_g, g in rows:
                body.append(html.Tr([html.Td("  " + name_g, className="sub")] +
                                    [html.Td(_pct(v, 0) if v is not None and abs(v) < 1e4 else "—",
                                             className=_cx("sub", _tone(v))) for v in g]))
        if key in ("Gross Profit", "Operating Income", "Net Income"):
            m = [_margin_pct(a, b) for a, b in zip(vals, rev)]
            body.append(html.Tr([html.Td("  Margin", className="sub")] +
                                [html.Td(f"{v:.1f}%" if v is not None and abs(v) < 1000 else "n/m"
                                         if v is not None else "—", className="sub") for v in m]))
    return html.Div(html.Table([html.Thead(head), html.Tbody(body)], className="fin-table"),
                    className="fin-table-wrap")


def _history_block(wiki: dict):
    if not wiki or not (wiki.get("intro") or wiki.get("history")):
        return _empty("No encyclopedia entry found for this company")
    def paras(text):
        out = []
        for chunk in [c.strip() for c in text.split("\n") if c.strip()]:
            if chunk.startswith("## "):
                out.append(html.H4(chunk[3:], className="hist-h"))
            else:
                out.append(html.P(chunk))
        return out
    hist = paras(wiki.get("history", ""))
    shown, rest = hist[:5], hist[5:]
    return html.Div(_kids(
        html.Div(paras(wiki.get("intro", "")), className="hist-intro"),
        html.Div(shown, className="hist-body") if shown else None,
        html.Details([html.Summary(f"Read the full history ({len(rest)} more sections & paragraphs)"),
                      html.Div(rest, className="hist-body")], className="hist-more") if rest else None,
        html.Div(["Source: ", html.A(f"Wikipedia — {wiki.get('title')}", href=wiki.get("url"),
                                     target="_blank", rel="noopener noreferrer"),
                  " · text available under CC BY-SA 4.0"], className="field-hint"),
    ), className="history")


def _leaders_block(officers: list, ir=None, website=None):
    if not officers:
        link = ir or website
        return html.Div(_kids(
            html.Div("Yahoo Finance has no leadership list for this company right now.",
                     className="field-hint"),
            html.A("Investor relations site →" if ir else "Company website →", href=link,
                   target="_blank", rel="noopener noreferrer", className="link-accent")
            if link else None,
        ), className="empty-note")
    return html.Div([
        html.Div([
            html.Div([html.Div(o["name"], className="lead-name"),
                      html.Div(o["title"], className="lead-title")]),
            html.Div(_kids(html.Span(f"Age {o['age']}") if o.get("age") else None,
                           html.Span(f"Pay {_large(o['pay'])}") if _ok(o.get("pay")) and o["pay"] else None),
                     className="lead-meta"),
        ], className="lead-row") for o in officers
    ])


def _filings_block(filings: list):
    if not filings:
        return _empty("No filings found")
    periodic = [f for f in filings if (f.get("type") or "").startswith(("10-K", "10-Q", "20-F", "40-F"))]
    other    = [f for f in filings if f not in periodic]
    row = lambda f: html.A([
        html.Span(f.get("type"), className=_cx("chip", "chip-blue" if f in periodic else "chip-flat")),
        html.Span(f.get("title") or "", className="filing-title"),
        html.Span(f.get("date") or "", className="filing-date"),
    ], href=f.get("url"), target="_blank", rel="noopener noreferrer", className="filing-row")
    return html.Div(_kids(
        html.Div("Quarterly & annual reports", className="filter-group-title"),
        html.Div([row(f) for f in periodic[:12]] or [_empty("None listed")]),
        html.Details([html.Summary(f"Other filings ({len(other)})"),
                      html.Div([row(f) for f in other[:25]])], className="hist-more") if other else None,
    ))

# ── Learn UI pieces ───────────────────────────────────────────────────────────
_METRIC_FMT = {
    "money": {"FCF", "Market Cap", "EV", "Cash", "Debt", "Net Cash"},
    "x":     {"P/E", "Fwd P/E", "EV/EBITDA"},
    "num":   {"PEG", "Beta", "Rule of 40"},
    "price": {"EPS", "Target"},
    "text":  {"Rating"},
}
_METRIC_NAMES = {"vs 50D %": "vs 50-day MA", "vs 200D %": "vs 200-day MA", "vs S&P 1Y": "1Y vs S&P",
                 "Rev Growth %": "Revenue growth", "Op Margin %": "Op margin",
                 "Gross Margin %": "Gross margin", "Profit Margin %": "Net margin",
                 "FCF Yield %": "FCF yield", "Short %": "Short float", "Upside %": "PT upside",
                 "Net Cash": "Net cash", "1Y %": "1Y return"}


def _fmt_metric(col, v):
    if not _ok(v) or v is None:
        return "—"
    if col in _METRIC_FMT["text"]:
        return str(v) or "—"
    if col in _METRIC_FMT["money"]:
        return ("−" + _large(-v)) if v < 0 else _large(v)
    if col in _METRIC_FMT["x"]:
        return "n/m" if v <= 0 else f"{v:,.1f}×"
    if col in _METRIC_FMT["num"]:
        return f"{v:,.2f}" if col != "Rule of 40" else f"{v:,.0f}"
    if col in _METRIC_FMT["price"]:
        return f"${v:,.2f}"
    return ("n/m" if abs(v) >= 1000 else
            _pct(v, 1) if col in ("vs 50D %", "vs 200D %", "vs S&P 1Y", "Upside %", "Rev Growth %", "1Y %")
            else f"{v:.1f}%")


def _lesson_example(lesson: dict):
    ex = lesson.get("example")
    if not ex:
        return html.Div("This one is conceptual — try spotting it in the Deep Dive tab’s financials "
                        "for a company you follow.", className="field-hint")
    try:
        rows = learn_rows()
    except Exception as e:
        print(f"Learn rows: {e}")
        rows = []
    m = ex["metric"]
    usable = [r for r in rows if isinstance(r.get(m), (int, float)) and _ok(r.get(m))
              and (not ex.get("positive_only") or r[m] > 0)]
    ranked = sorted(usable, key=lambda r: -r[m]) + [r for r in rows if r not in usable]
    cols = ex["cols"]
    table = html.Div(html.Table([
        html.Thead(html.Tr([html.Th("Stock")] + [html.Th(_METRIC_NAMES.get(c, c),
                                                         className="is-metric" if c == m else "")
                                                 for c in cols])),
        html.Tbody([html.Tr([html.Td([html.B(r["Ticker"]), html.Span(" " + (r.get("Company") or "")[:22],
                                                                     className="stat-k")])] +
                            [html.Td(_fmt_metric(c, r.get(c)),
                                     className=_cx("is-metric" if c == m else "",
                                                   _tone(r.get(c)) if c in ("vs 50D %", "vs 200D %",
                                                                            "vs S&P 1Y", "Upside %",
                                                                            "Net Cash", "FCF") else ""))
                             for c in cols]) for r in ranked]),
    ], className="fin-table"), className="fin-table-wrap")
    insight = None
    if len(usable) >= 2:
        hi, lo = ranked[0], ranked[len(usable) - 1]      # ranked = usable sorted high→low first
        insight = html.Div([
            html.B(hi["Ticker"]), f" has the highest {ex['label']} in your watchlist at ",
            html.B(_fmt_metric(m, hi[m])), f" — {ex['high_means']}. ",
            html.B(lo["Ticker"]), " is lowest at ", html.B(_fmt_metric(m, lo[m])), ".",
            (f" {len(rows) - len(usable)} name(s) show “—” or n/m because the metric doesn’t apply."
             if len(rows) > len(usable) else ""),
        ], className="insight")
    return html.Div(_kids(insight, table))


def _lesson_view(lesson: dict, how: str, done: bool, score):
    badge = {"today": "Today’s lesson", "picked": "Picked from library",
             "surprise": "Surprise pick", "next": "Next lesson"}.get(how, "Lesson")
    return html.Div(_kids(
        html.Div(_kids(
            html.Span(lesson["track"], className="badge badge-blue"),
            html.Span(badge, className="badge badge-hot"),
            html.Span(f"{lesson['minutes']} min read", className="stat-k"),
            html.Span(f"✓ Completed · best quiz {score[0]}/{score[1]}" if done and score else
                      "✓ Completed" if done else None, className="badge badge-green") if done else None,
        ), className="lesson-meta"),
        html.H2(lesson["title"], className="lesson-title"),
        html.P(lesson["summary"], className="lesson-summary"),
        html.Div(lesson["formula"], className="formula") if lesson.get("formula") else None,
        *[html.Div([html.H3(h, className="lesson-h"), html.P(t)], className="lesson-sec")
          for h, t in lesson["sections"]],
        html.Div([html.H3("In practice — your watchlist right now", className="lesson-h"),
                  _lesson_example(lesson)], className="lesson-sec lesson-live"),
        html.Div([html.H3("Watch out for", className="lesson-h"),
                  html.Ul([html.Li(p) for p in lesson["pitfalls"]], className="pitfalls")],
                 className="lesson-sec"),
    ), className="lesson")

# ── Analyst UI pieces ─────────────────────────────────────────────────────────
RATING_COLORS = ["#0b7a4b", "#2fb374", "#aab1c2", "#ec5b6e", "#b4232f"]
RATING_NAMES  = ["Strong buy", "Buy", "Hold", "Sell", "Strong sell"]


def _rating_tone(key):
    return {"strong_buy": "up", "buy": "up", "underperform": "down", "sell": "down"}.get(key, "flat")


def _rating_block(r):
    counts = r.get("ratings") or [0] * 5
    total  = sum(counts)
    label  = RATING_LABELS.get(r.get("recKey") or "none", "")
    up     = r.get("upside")
    if not total and not label:
        return None
    bar = html.Div([
        html.Div(style={"width": f"{c / total * 100:.1f}%", "background": col},
                 title=f"{name}: {c}")
        for c, col, name in zip(counts, RATING_COLORS, RATING_NAMES) if c
    ], className="rbar") if total else None
    return html.Div(_kids(
        html.Div([
            html.Span(label or "No consensus", className=_cx("rating-label", _rating_tone(r.get("recKey")))),
            html.Span(f"{total} analysts" if total else "", className="stat-k"),
            html.Span(["PT ", html.B(_price(r.get("target"))), " ",
                       html.Span(_pct(up, 0 if _ok(up) and abs(up) >= 100 else 1), className=_tone(up))],
                      className="rating-pt", title="Mean analyst price target and upside")
            if _ok(r.get("target")) else None,
        ], className="rating-line"),
        bar,
    ), className="rating")


def _fmt_date(ts):
    return time.strftime("%b %d", time.localtime(ts)).replace(" 0", " ")


def _grade_text(a):
    if a["from"] and a["to"] and a["from"] != a["to"]:
        return f"{a['from']} → {a['to']}"
    return a["to"] or a["from"] or ""


def _pt_text(a):
    pt, old = a.get("pt"), a.get("ptOld")
    if pt and old and abs(pt - old) > 1e-9:
        return f"PT {_price(old)} → {_price(pt)}"
    return f"PT {_price(pt)}" if pt else ""


def _action_note(a):
    parts = [_fmt_date(a["t"]), f"{a['firm']}: {ANALYST_ACTIONS.get(a['action'], a['action'].title())}"]
    g = _grade_text(a)
    if g:
        parts[-1] += f" {g}"
    pt = _pt_text(a)
    return " · ".join(parts + ([pt] if pt else []))


def _action_items(actions: list, show_ticker: bool, limit=50):
    chip = {"up": "chip-up", "down": "chip-down", "init": "chip-blue"}
    items = []
    for a in actions[:limit]:
        kind = a["action"]
        items.append(html.Div([
            html.Div(_kids(
                html.Span(a.get("ticker"), className="news-tk is-sel") if show_ticker else None,
                html.Span(a["firm"], className="act-firm"),
                html.Span(ANALYST_ACTIONS.get(kind, kind.title()),
                          className=_cx("chip", chip.get(kind, "chip-flat"))),
            ), className="act-top"),
            html.Div(_kids(
                html.Span(_grade_text(a)) if _grade_text(a) else None,
                html.Span(_pt_text(a), className=_tone((a.get("pt") or 0) - (a.get("ptOld") or 0))
                          if a.get("ptOld") else "") if _pt_text(a) else None,
                html.Span(_fmt_date(a["t"])),
            ), className="news-meta"),
        ], className="act-item"))
    return items or _empty("No analyst actions in this window")

# ── Charts ────────────────────────────────────────────────────────────────────
RANGE_BUTTONS = [
    dict(count=7, label="1W", step="day",   stepmode="backward"),
    dict(count=1, label="1M", step="month", stepmode="backward"),
    dict(count=3, label="3M", step="month", stepmode="backward"),
    dict(count=6, label="6M", step="month", stepmode="backward"),
    dict(count=1, label="YTD", step="year", stepmode="todate"),
    dict(label="1Y", step="all"),
]


def _style_fig(fig, *, top=34):
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, size=11, color=MUTED),
        margin=dict(l=4, r=4, t=top, b=4),
        hovermode="x unified",
        hoverlabel=dict(bgcolor=SURFACE, bordercolor=BORDER,
                        font=dict(family=FONT, size=12, color=TEXT)),
        legend=dict(orientation="h", x=1, xanchor="right", y=1.0, yanchor="bottom",
                    bgcolor="rgba(0,0,0,0)", font=dict(size=11, color=TEXT)),
    )
    fig.update_xaxes(showgrid=False, linecolor=BORDER, ticks="", zeroline=False,
                     tickfont=dict(size=10.5, color=MUTED),
                     showspikes=True, spikecolor=SUBTLE, spikethickness=1,
                     spikedash="dot", spikemode="across")
    fig.update_yaxes(gridcolor=GRID, zeroline=False, side="right", ticks="",
                     tickfont=dict(size=10.5, color=MUTED))
    return fig


def _empty_fig(msg=""):
    fig = go.Figure()
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=0, r=0, t=0, b=0),
        xaxis=dict(visible=False), yaxis=dict(visible=False),
        annotations=[dict(text=msg, x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False,
                          font=dict(color=SUBTLE, size=13, family=FONT))],
    )
    return fig


def _y_range(lo, hi):
    if lo is None:
        return None
    pad = max((hi - lo) * 0.08, abs(hi) * 0.005, 0.5 if hi - lo < 1 else 0)
    return [lo - pad, hi + pad]


def _compare_figs(series: dict, order: list, xrange=None, default_months=1,
                  with_price=True, names=None, colors=None, bench=None, bench_name="S&P 500"):
    """% change (re-based to the first visible day) and price charts.
    The full series is sent to the browser; the visible window defaults to the
    last `default_months` (or the user's last zoom, `xrange`)."""
    order = [t for t in order if t in series and len(series[t])]
    if not order:
        msg = "No price history"
        return _empty_fig(msg), (_empty_fig(msg) if with_price else None)
    names  = names or {}
    colors = colors or {}
    last  = max(series[t].index[-1] for t in order)
    first = min(series[t].index[0] for t in order)
    if xrange:
        x0, x1 = pd.Timestamp(str(xrange[0])), pd.Timestamp(str(xrange[1]))
    else:
        x0, x1 = last - pd.DateOffset(months=default_months), last
    x0 = max(min(x0, last), first - pd.Timedelta(days=1))

    norm_fig, price_fig = go.Figure(), go.Figure()
    n_lo = n_hi = p_lo = p_hi = None
    single = len(order) == 1
    entries = [(t, series[t], names.get(t, t),
                colors.get(t, CHART_COLORS[i % len(CHART_COLORS)]), False)
               for i, t in enumerate(order)]
    if bench is not None and len(bench):
        bench = bench[bench.index >= first - pd.Timedelta(days=1)]
        if len(bench):
            entries.append(("__bench__", bench, bench_name, MUTED, True))
    for t, ser, name, color, is_bench in entries:
        xs    = ser.index.strftime("%Y-%m-%d").tolist()
        after = ser[ser.index >= x0]
        base  = after.iloc[0] if len(after) else ser.iloc[-1]
        norm  = (ser / base - 1) * 100
        vis   = (ser.index >= x0) & (ser.index <= x1)
        if vis.any():
            nv, pv = norm[vis], ser[vis]
            n_lo = min(n_lo, nv.min()) if n_lo is not None else nv.min()
            n_hi = max(n_hi, nv.max()) if n_hi is not None else nv.max()
            if not is_bench:
                p_lo = min(p_lo, pv.min()) if p_lo is not None else pv.min()
                p_hi = max(p_hi, pv.max()) if p_hi is not None else pv.max()
        if is_bench:
            norm_fig.add_trace(go.Scatter(
                x=xs, y=norm.round(3).tolist(), customdata=ser.round(4).tolist(),
                mode="lines", name=name, line=dict(color=color, width=1.5, dash="dot"),
                hovertemplate=f"{name}  <b>%{{y:+.2f}}%</b><extra></extra>",
            ))
            continue
        norm_fig.add_trace(go.Scatter(
            x=xs, y=norm.round(3).tolist(), customdata=ser.round(4).tolist(),
            mode="lines", name=name, line=dict(color=color, width=2),
            hovertemplate=f"{name}  <b>%{{y:+.2f}}%</b><extra></extra>",
        ))
        price_fig.add_trace(go.Scatter(
            x=xs, y=ser.round(4).tolist(), mode="lines", name=name,
            line=dict(color=color, width=2),
            fill="tozeroy" if single else None,
            fillcolor="rgba(62,99,221,0.07)" if single else None,
            hovertemplate=f"{name}  <b>$%{{y:,.2f}}</b><extra></extra>",
        ))
        if single:      # moving averages for a single-stock view
            for win, col in ((50, "#f08c00"), (200, "#7048e8")):
                ma = ser.rolling(win, min_periods=win).mean()
                if ma.notna().sum() > 1:
                    price_fig.add_trace(go.Scatter(
                        x=xs, y=[None if v != v else round(float(v), 4) for v in ma],
                        mode="lines", name=f"{win}-day MA",
                        line=dict(color=col, width=1.2, dash="dot"),
                        hovertemplate=f"{win}D MA  $%{{y:,.2f}}<extra></extra>",
                    ))

    xr = [x0.strftime("%Y-%m-%d"), x1.strftime("%Y-%m-%d")]
    figs = [(norm_fig, _y_range(n_lo, n_hi))]
    if with_price:
        figs.append((price_fig, _y_range(p_lo, p_hi)))
    for fig, yr in figs:
        _style_fig(fig, top=40)
        fig.update_xaxes(
            type="date", range=xr, autorange=False,
            rangeselector=dict(
                buttons=RANGE_BUTTONS, x=0, xanchor="left", y=1.0, yanchor="bottom",
                bgcolor=SURFACE, activecolor="#dfe5f0", bordercolor=BORDER, borderwidth=1,
                font=dict(color=TEXT, size=11, family=FONT),
            ),
        )
        # x-only zooming; y is refit to the visible window (server + clientside)
        fig.update_yaxes(fixedrange=True, autorange=yr is None, range=yr)
    norm_fig.add_hline(y=0, line_dash="dot", line_color=SUBTLE, line_width=1)
    norm_fig.update_yaxes(ticksuffix="%")
    price_fig.update_yaxes(tickprefix="$")
    return norm_fig, (price_fig if with_price else None)


def _range_bar(lo, hi, val, label_lo, label_hi, mid=None):
    if not (_ok(lo) and _ok(hi) and _ok(val)) or hi <= lo:
        return None
    pos = lambda v: max(0.0, min(100.0, (v - lo) / (hi - lo) * 100))
    return html.Div([
        html.Div([html.Span(f"{label_lo} {_price(lo)}"), html.Span(f"{label_hi} {_price(hi)}")],
                 className="rng-labels"),
        html.Div(_kids(
            html.Div(className="rng-fill", style={"width": f"{pos(val):.1f}%"}),
            html.Div(className="rng-mid", style={"left": f"{pos(mid):.1f}%"},
                     title=f"Mean target {_price(mid)}") if _ok(mid) else None,
            html.Div(className="rng-dot", style={"left": f"{pos(val):.1f}%"},
                     title=f"Price {_price(val)}"),
        ), className="rng-track"),
    ], className="rng")


def _snapshot(sym: str):
    """Key-stats panel for a single selected stock."""
    rows = fetch_fundamentals([sym])
    if not rows:
        return []
    r = rows[0]
    cash, debt = r.get("Cash"), r.get("Debt")
    net_cash = cash - debt if _ok(cash) and _ok(debt) else None
    ed = _earnings_in(r.get("Earnings"))
    stat = lambda k, v, cls="": html.Div([html.Div(k, className="snap-k"),
                                          html.Div(v, className=_cx("snap-v", cls))])
    # margins/growth beyond ±1000% (pre-revenue companies) aren't meaningful
    pctv = lambda v: ("n/m" if abs(v) >= 1000 else _pct(v, 1).lstrip("+")) if _ok(v) else "—"
    signed_large = lambda v: ("−" if v < 0 else "") + _large(abs(v)) if _ok(v) else "—"
    n_an = r.get("Analysts")
    return html.Div(_kids(
        html.Div([html.Span(r["Ticker"], className="snap-sym"),
                  html.Span(r.get("Company", ""), className="snap-name"),
                  html.Span(" · ".join(x for x in (r.get("Sector"), r.get("Industry")) if x),
                            className="snap-ind")], className="snap-head"),
        html.Div(_kids(
            _range_bar(r.get("52W Low"), r.get("52W High"), r.get("Price"), "52W low", "high"),
            _range_bar(r.get("Target Low"), r.get("Target High"), r.get("Price"),
                       "Target low", "high", mid=r.get("Target")),
        ), className="snap-bars"),
        html.Div([
            stat("Market cap", _large(r.get("Market Cap"))),
            stat("EV / EBITDA", _num(r.get("EV/EBITDA")) if _ok(r.get("EV/EBITDA")) and r["EV/EBITDA"] > 0 else "n/m"),
            stat("P/E · Fwd", " · ".join(
                ("n/m" if v <= 0 else _num(v)) if _ok(v) else "—"
                for v in (r.get("P/E"), r.get("Fwd P/E")))),
            stat("PT upside", _pct(r.get("Upside %"), 1), _tone(r.get("Upside %"))),
            stat("Rev growth", pctv(r.get("Rev Growth %")), _tone(r.get("Rev Growth %"))),
            stat("Gross margin", pctv(r.get("Gross Margin %"))),
            stat("Op margin", pctv(r.get("Op Margin %")), _tone(r.get("Op Margin %"))),
            stat("Free cash flow", signed_large(r.get("FCF")), _tone(r.get("FCF"))),
            stat("Net cash", signed_large(net_cash), _tone(net_cash)),
            stat("Beta", _num(r.get("Beta"), 2)),
            stat("Short float", pctv(r.get("Short %")),
                 "amber" if _ok(r.get("Short %")) and r["Short %"] >= 10 else ""),
            stat("Next earnings",
                 time.strftime("%b %d", time.localtime(r["Earnings"])) + f" · {ed}d"
                 if ed is not None else "—", "amber" if ed is not None and ed <= 14 else ""),
        ], className="snap-grid"),
        html.Div(f"{r.get('Rating') or 'Consensus'} from {int(n_an)} analysts · Yahoo Finance"
                 if _ok(n_an) and n_an else "Yahoo Finance", className="field-hint"),
    ), className="snapshot")


CMP_MAX = 3      # companies shown side by side in the compare panel's financials table

# label, value(row), format(value), which is better ("high" / "low" / None), valid(value)
_pct_or_nm = lambda v: ("n/m" if abs(v) >= 1000 else _pct(v, 1).lstrip("+")) if _ok(v) else "—"
_signed_large = lambda v: ("−" if v < 0 else "") + _large(abs(v)) if _ok(v) else "—"
_ratio = lambda v: ("n/m" if v <= 0 else _num(v)) if _ok(v) else "—"
_positive = lambda v: v > 0
_sane_pct = lambda v: abs(v) < 1000
CMP_GROUPS = [
    ("Valuation", [
        ("Market cap",   lambda r: r.get("Market Cap"), _large, None, None),
        ("P/E (TTM)",    lambda r: r.get("P/E"), _ratio, "low", _positive),
        ("Forward P/E",  lambda r: r.get("Fwd P/E"), _ratio, "low", _positive),
        ("EV / EBITDA",  lambda r: r.get("EV/EBITDA"), _ratio, "low", _positive),
        ("PT upside",    lambda r: r.get("Upside %"), lambda v: _pct(v, 1), "high", None),
    ]),
    ("Growth & margins", [
        ("Rev growth",   lambda r: r.get("Rev Growth %"), _pct_or_nm, "high", _sane_pct),
        ("Gross margin", lambda r: r.get("Gross Margin %"), _pct_or_nm, "high", _sane_pct),
        ("Op margin",    lambda r: r.get("Op Margin %"), _pct_or_nm, "high", _sane_pct),
        ("Free cash flow", lambda r: r.get("FCF"), _signed_large, "high", None),
    ]),
    ("Balance sheet & risk", [
        ("Net cash",     lambda r: (r["Cash"] - r["Debt"]) if _ok(r.get("Cash")) and _ok(r.get("Debt"))
                                   else None, _signed_large, "high", None),
        ("Beta",         lambda r: r.get("Beta"), lambda v: _num(v, 2), None, None),
        ("Short float",  lambda r: r.get("Short %"), _pct_or_nm, "low", None),
    ]),
]


def _cmp_best(vals, better, valid):
    """Indexes of the best value(s) in a row; none when fewer than two are comparable
    or all of them tie."""
    ok = [(i, v) for i, v in enumerate(vals) if _ok(v) and (valid is None or valid(v))]
    if better is None or len(ok) < 2:
        return set()
    b = (max if better == "high" else min)(v for _, v in ok)
    best = {i for i, v in ok if v == b}
    return set() if len(best) == len(ok) else best


def _cmp_range(r):
    lo, hi, px = r.get("52W Low"), r.get("52W High"), r.get("Price")
    if not (_ok(lo) and _ok(hi) and _ok(px)) or hi <= lo:
        return "—"
    pos = max(0.0, min(100.0, (px - lo) / (hi - lo) * 100))
    return html.Div([
        html.Div([html.Div(className="cmpx-rng-fill", style={"width": f"{pos:.1f}%"}),
                  html.Div(className="cmpx-rng-dot", style={"left": f"{pos:.1f}%"})],
                 className="cmpx-rng-track", title=f"{_price(lo)} – {_price(hi)}"),
        html.Div(f"{pos:.0f}% of range", className="cmpx-rng-note"),
    ], className="cmpx-rng")


def _compare_table(selected: list):
    """Side-by-side financials for 2-3 picks. Columns follow the pick order and carry
    the same colors as the cards and chart lines; every cell has a data-fk key
    (ticker|row) so assets/motion.js can slide columns as picks come and go."""
    picks = selected[:CMP_MAX]
    by_sym = {r["Ticker"]: r for r in fetch_fundamentals(picks)}
    syms = [s for s in picks if s in by_sym]
    if len(syms) < 2:
        return _snapshot(syms[0]) if syms else []
    rows = [by_sym[s] for s in syms]
    color = {s: CHART_COLORS[selected.index(s) % len(CHART_COLORS)] for s in syms}
    fk = lambda s, key: {"data-fk": f"{s}|{key}"}

    cells = [html.Div(className="cmpx-corner")]
    for s, r in zip(syms, rows):
        cells.append(html.Div([
            html.Div(className="cmpx-swatch", style={"background": color[s]}),
            html.Div(s, className="cmpx-sym"),
            html.Div(r.get("Company", ""), className="cmpx-name", title=r.get("Company", "")),
            html.Div([html.Span(_price(r.get("Price")), className="cmpx-price"), _chip(r.get("1D %"))],
                     className="cmpx-quote"),
        ], className="cmpx-head", **fk(s, "head")))

    def add_row(label, key, contents, classes=None):
        cells.append(html.Div(label, className="cmpx-label"))
        for i, (s, c) in enumerate(zip(syms, contents)):
            cells.append(html.Div(c, className=_cx("cmpx-val", (classes or [""] * len(syms))[i]),
                                  **fk(s, key)))

    for group, metrics in CMP_GROUPS:
        cells.append(html.Div(group, className="cmpx-group"))
        for label, get, fmt, better, valid in metrics:
            vals = [get(r) for r in rows]
            best = _cmp_best(vals, better, valid)
            add_row(label, label,
                    [html.Span(fmt(v) if _ok(v) else "—", className="cmpx-pill") if i in best
                     else (fmt(v) if _ok(v) else "—") for i, v in enumerate(vals)],
                    ["is-best" if i in best else
                     ("amber" if label == "Short float" and _ok(v) and v >= 10 else "")
                     for i, v in enumerate(vals)])

    cells.append(html.Div("Price & analysts", className="cmpx-group"))
    add_row("52-week range", "52w", [_cmp_range(r) for r in rows])
    add_row("Analysts", "analysts", [
        f"{r.get('Rating') or '—'} · {int(r['Analysts'])}" if _ok(r.get("Analysts")) and r["Analysts"]
        else (r.get("Rating") or "—") for r in rows])
    eds = [_earnings_in(r.get("Earnings")) for r in rows]
    add_row("Next earnings", "earnings", [
        time.strftime("%b %d", time.localtime(r["Earnings"])) + f" · {ed}d" if ed is not None else "—"
        for r, ed in zip(rows, eds)],
        ["amber" if ed is not None and ed <= 14 else "" for ed in eds])

    note = "Best in each row highlighted · Yahoo Finance"
    if len(selected) > CMP_MAX:
        note = f"Showing your first {CMP_MAX} of {len(selected)} picks · " + note
    return html.Div([
        html.Div(cells, className="cmpx", style={"--n": len(syms)}),
        html.Div(note, className="field-hint cmpx-note"),
    ], className="cmpx-wrap", **{"data-n": str(len(syms))})


def _compare_snapshot(selected: list):
    """1 pick → its key-stats snapshot; 2+ → the side-by-side financials table."""
    if not selected:
        return []
    return _snapshot(selected[0]) if len(selected) == 1 else _compare_table(selected)


def _compare_outputs(selected, xrange):
    """(normalized fig, price fig, snapshot or comparison) for a compare panel."""
    selected = list(selected or [])
    n, p = _build_compare_charts(selected, xrange)
    return n, p, _compare_snapshot(selected)


def _build_compare_charts(selected: list, xrange=None):
    if not selected:
        return (_empty_fig("Select stocks to compare"),
                _empty_fig("Click any card to chart it"))
    hists = get_histories_1y(list(selected) + ["^GSPC"])
    bench = hists.get("^GSPC") if "^GSPC" not in selected else None
    return _compare_figs(hists, selected, xrange, bench=bench)


def _sector_bars_fig(mdata: dict, key: str):
    items = [(label, (mdata.get(etf) or {}).get(key)) for label, _y, etf in SECTORS]
    items = sorted([i for i in items if _ok(i[1])], key=lambda i: i[1])
    if not items:
        return _empty_fig("Loading…")
    fig = go.Figure(go.Bar(
        x=[v for _, v in items], y=[l for l, _ in items], orientation="h",
        marker=dict(color=[GREEN if v >= 0 else RED for _, v in items], cornerradius=4),
        text=[f"{v:+.2f}%" for _, v in items], textposition="outside", cliponaxis=False,
        textfont=dict(family=FONT, size=11, color=TEXT),
        hovertemplate="%{y}  <b>%{x:+.2f}%</b><extra></extra>",
    ))
    _style_fig(fig, top=4)
    span = max(abs(v) for _, v in items) or 1
    fig.update_layout(hovermode="closest", bargap=0.38, showlegend=False,
                      margin=dict(l=4, r=48, t=4, b=4))
    fig.update_xaxes(showspikes=False, gridcolor=GRID, showgrid=True, ticksuffix="%",
                     range=[-span * 1.25 if items[0][1] < 0 else 0,
                            span * 1.25 if items[-1][1] > 0 else 0],
                     zeroline=True, zerolinecolor=BORDER)
    fig.update_yaxes(side="left", showgrid=False, tickfont=dict(size=12, color=TEXT),
                     ticksuffix="  ")
    return fig


def _treemap_fig(df: pd.DataFrame, period: str):
    pct_col = f"{period} %"
    tdf = df.copy()
    nan = pd.Series(float("nan"), index=tdf.index)
    tdf["_size"]   = pd.to_numeric(tdf.get("Market Cap", nan), errors="coerce").fillna(1e9).clip(lower=1e8)
    tdf["_pct"]    = pd.to_numeric(tdf.get(pct_col, nan), errors="coerce").fillna(0)
    tdf["_sector"] = tdf["Sector"].fillna("Other") if "Sector" in tdf.columns else "Watchlist"
    span = float(tdf["_pct"].abs().max()) or 1.0
    # explicit nodes and colors (same red/grey/green steps as the Market Map): with a
    # colorscale Plotly paints the implicit root dark and ignores root_color, and the
    # labels are pre-formatted because px's aggregated customdata arrives as strings
    ids, labels, parents, values, colors, texts = [], [], [], [], [], []
    for sector, sdf in tdf.groupby("_sector", sort=False):
        avg = _wavg(sdf["_pct"], sdf["_size"])
        ids.append(f"S|{sector}"); labels.append(sector); parents.append(""); values.append(0)
        colors.append(_map_color(avg, span)); texts.append(f"{avg:+.2f}%" if _ok(avg) else "")
        # (zip, not itertuples: namedtuples rename the underscore columns)
        for tk, size, pct in zip(sdf["Ticker"], sdf["_size"], sdf["_pct"]):
            ids.append(f"T|{tk}"); labels.append(tk); parents.append(f"S|{sector}")
            values.append(float(size)); colors.append(_map_color(pct, span))
            texts.append(f"{pct:+.2f}%")
    fig = go.Figure(go.Treemap(
        ids=ids, labels=labels, parents=parents, values=values, branchvalues="remainder",
        text=texts, texttemplate="<b>%{label}</b><br>%{text}",
        hovertemplate="<b>%{label}</b>  %{text}<extra></extra>",
        textfont=dict(size=13, family=FONT, color="#ffffff"),
        marker=dict(colors=colors, line=dict(color=SURFACE, width=2)),
        root_color=SURFACE, tiling=dict(pad=2),
        pathbar=dict(visible=False),          # click the sector header again to zoom out
    ))
    fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", font=dict(family=FONT, color=TEXT),
                      margin=dict(l=0, r=0, t=0, b=0),
                      hoverlabel=dict(bgcolor=SURFACE, bordercolor=BORDER,
                                      font=dict(family=FONT, size=12, color=TEXT)))
    return fig


# FinViz-style red/grey/green steps, from -span to +span
MAP_STOPS = [(-1.0, (246, 53, 56)), (-2/3, (191, 64, 69)), (-1/3, (139, 68, 78)),
             (0.0, (65, 69, 84)), (1/3, (53, 118, 78)), (2/3, (47, 158, 79)),
             (1.0, (48, 204, 90))]
MAP_BG         = SURFACE        # the white card: sector header band and the gaps between tiles
MAP_NA_COLOR   = "#a3aab8"      # no data for the period
MAP_LINE       = MAP_BG
MAP_HILITE     = "#ffb020"      # watchlist outline
MAP_PAD_T      = 17             # header strip height (sector and industry), px


def _map_color(pct, span):
    if not _ok(pct):
        return MAP_NA_COLOR
    x = max(-1.0, min(1.0, pct / span))
    for (x0, c0), (x1, c1) in zip(MAP_STOPS, MAP_STOPS[1:]):
        if x <= x1:
            t = (x - x0) / (x1 - x0)
            return "#%02x%02x%02x" % tuple(round(a + (b - a) * t) for a, b in zip(c0, c1))
    return "#%02x%02x%02x" % MAP_STOPS[-1][1]


def _map_pct_span(v, d=2):
    if not _ok(v):
        return f"<span style='color:{MUTED}'>—</span>"
    color = GREEN if v > 0 else RED if v < 0 else MUTED
    return f"<span style='color:{color}'>{v:+.{d}f}%</span>"


def _wavg(pcts, weights):
    pairs = [(p, w) for p, w in zip(pcts, weights) if _ok(p) and _ok(w) and w > 0]
    tot = sum(w for _, w in pairs)
    return sum(p * w for p, w in pairs) / tot if tot else None


def _map_fig(df: pd.DataFrame, period: str, size_by: str, highlight: set):
    """Sector → industry → stock treemap colored by % change over `period`."""
    col, span = f"{period} %", MAP_SPAN.get(period, 3)
    d = df.copy()
    d["pct_"] = pd.to_numeric(d.get(col), errors="coerce")
    caps = pd.to_numeric(d.get("Market Cap"), errors="coerce")
    d["cap_"] = caps.fillna(caps.median() if caps.notna().any() else 1e9).clip(lower=1e8)
    d["size_"] = 1.0 if size_by == "equal" else d["cap_"]
    total = float(d["size_"].sum()) or 1.0

    (ids, labels, parents, values, colors, texts, hovers, fsizes, fcolors,
     lcolors, lwidths, fweights) = ([] for _ in range(12))

    def add(id_, label, parent, value, color, text, hover, fsize, fcolor="#ffffff",
            lcolor=MAP_LINE, lwidth=1, tmpl="%{customdata}<extra></extra>", weight=400):
        ids.append(id_); labels.append(label); parents.append(parent); values.append(value)
        colors.append(color); texts.append(text); hovers.append(hover); fsizes.append(fsize)
        fcolors.append(fcolor); lcolors.append(lcolor); lwidths.append(lwidth); tmpls.append(tmpl)
        fweights.append(weight)

    tmpls = []
    for sector, sdf in d.groupby("Sector", sort=False):
        s_avg = _wavg(sdf["pct_"], sdf["cap_"])
        up, down = int((sdf["pct_"] > 0).sum()), int((sdf["pct_"] < 0).sum())
        # sector: large uppercase title straight on the card (FinViz layout, theme colors)
        add(f"S|{sector}", sector.upper(), "", 0, MAP_BG, sector.upper(),
            f"<b>{sector}</b>   {_map_pct_span(s_avg)}<br>"
            f"<span style='color:{MUTED}'>{len(sdf)} stocks · {up} up · {down} down · cap-weighted</span>",
            14, TEXT, MAP_LINE, 4, weight=600)
        for industry, idf in sdf.groupby("Industry", sort=False):
            iid = f"I|{sector}|{industry}"
            i_avg = _wavg(idf["pct_"], idf["cap_"])
            # industry: header strip colored by the industry's cap-weighted move
            add(iid, industry.upper(), f"S|{sector}", 0, _map_color(i_avg, span), industry.upper(),
                f"<b>{industry}</b>   {_map_pct_span(i_avg)}<br>"
                f"<span style='color:{MUTED}'>{sector} · {len(idf)} stocks</span>",
                10.5, "#ffffff", MAP_LINE, 2, weight=600)
            for r in idf.sort_values("cap_", ascending=False).itertuples():
                share = r.size_ / total
                pct = r.pct_
                # stock tiles: assets/hovercharts.js draws a 6-month chart card from this
                # data instead of Plotly's text tooltip (hidden via an empty template)
                meta = json.dumps({"n": r.Company if isinstance(r.Company, str) else "",
                                   "p": _price(r.Price),
                                   "c": round(float(pct), 2) if _ok(pct) else None,
                                   "per": MAP_LABEL.get(period, period),
                                   "cap": _large(r.cap_), "ind": industry or ""})
                mine = r.Ticker in highlight
                # bold ticker over a smaller change, size ratio as on FinViz (~0.55 on big
                # tiles, ~0.78 on small). The change is the base font so Plotly's fixed
                # 1.3em line step stays tight; Plotly shrinks the pair to fit and
                # assets/finvizmap.js hides text that would end up unreadable
                fs = max(9, min(40, round((share ** 0.5) * 230)))
                ratio = 0.78 - 0.23 * min(1.0, max(0.0, (fs - 12) / 24))
                tick = f"<span style='font-size:{fs}px'><b>{r.Ticker}</b></span>"
                text = (tick + f"<br><span style='font-weight:500'>{pct:+.2f}%</span>"
                        if _ok(pct) else tick)
                add(f"T|{r.Ticker}", r.Ticker, iid, r.size_, _map_color(pct, span), text,
                    meta, max(7, round(fs * ratio)), "#ffffff",
                    MAP_HILITE if mine else MAP_LINE, 2.5 if mine else 1, tmpl="<extra></extra>")

    fig = go.Figure(go.Treemap(
        ids=ids, labels=labels, parents=parents, values=values,
        branchvalues="remainder", sort=True,
        text=texts, texttemplate="%{text}", textposition="middle center",
        customdata=hovers, hovertemplate=tmpls,
        marker=dict(colors=colors, line=dict(color=lcolors, width=lwidths),
                    pad=dict(t=MAP_PAD_T, l=1, r=1, b=1)),
        textfont=dict(family=FONT, color=fcolors, size=fsizes, weight=fweights),
        tiling=dict(pad=1),
        root_color=MAP_BG,
        pathbar=dict(visible=False),
        maxdepth=-1,
    ))
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font=dict(family=FONT, color=TEXT),
        margin=dict(l=0, r=0, t=0, b=0),
        hoverlabel=dict(bgcolor=SURFACE, bordercolor=BORDER,
                        font=dict(family=FONT, size=12.5, color=TEXT), align="left"),
    )
    return fig


def _map_legend(period):
    span = MAP_SPAN.get(period, 3)
    steps = [-1, -2/3, -1/3, 0, 1/3, 2/3, 1]
    def fmt(x):
        v = round(x * span, 1)
        return "0%" if v == 0 else f"{v:+.1f}".replace(".0", "") + "%"
    return [html.Span(fmt(x), className="map-swatch",
                      style={"background": _map_color(x * span, span)}) for x in steps]

# ── Financials comparison (Filter tab) ───────────────────────────────────────
FIN_METRICS = [
    # id, label, kind ("money" or "pct")
    ("rev", "Revenue",          "money"),
    ("ni",  "Net income",       "money"),
    ("fcf", "Free cash flow",   "money"),
    ("gm",  "Gross margin",     "pct"),
    ("om",  "Operating margin", "pct"),
    ("nm",  "Net margin",       "pct"),
]
FIN_MAX_COMPARE = 8


def _fin_period_key(p: str, annual: bool):
    """Align different fiscal calendars: a period ending in early January counts as
    the prior calendar quarter/year (e.g. NVIDIA's late-January year end → that year)."""
    d = pd.Timestamp(p) - pd.Timedelta(days=45)
    return (d.year, 0) if annual else (d.year, (d.month - 1) // 3 + 1)


def _fin_key_label(k, annual):
    return str(k[0]) if annual else f"Q{k[1]} '{str(k[0])[2:]}"


def _fin_metric_series(st: dict, metric: str, annual: bool) -> dict:
    """{period key: value} for one company and one metric."""
    inc = st.get("a_income" if annual else "q_income") or {}
    cash = st.get("a_cash" if annual else "q_cash") or {}
    if metric == "fcf":
        src, vals = cash, cash.get("Free Cash Flow")
    else:
        src = inc
        rev = inc.get("Total Revenue") or []
        if metric == "rev":
            vals = rev
        elif metric == "ni":
            vals = inc.get("Net Income")
        else:
            num = inc.get({"gm": "Gross Profit", "om": "Operating Income", "nm": "Net Income"}[metric]) or []
            vals = [_margin_pct(n, r) for n, r in zip(num, rev)]
            vals = [v if v is not None and abs(v) < 500 else None for v in vals]
    out = {}
    for p, v in zip(src.get("periods") or [], vals or []):
        if _ok(v):
            out[_fin_period_key(p, annual)] = v
    return out


def _fin_compare_fig(stmts: dict, tickers: list, metric: str, annual: bool):
    kind = next((k for m, _l, k in FIN_METRICS if m == metric), "money")
    label = next((l for m, l, _k in FIN_METRICS if m == metric), metric)
    series = {t: _fin_metric_series(stmts.get(t) or {}, metric, annual) for t in tickers}
    keys = sorted({k for ser in series.values() for k in ser})[-(5 if annual else 8):]
    if not keys:
        return _empty_fig("No statement data for the selected companies")
    div, unit = _money_scale(*[list(s.values()) for s in series.values()]) if kind == "money" else (1, "%")
    x = [_fin_key_label(k, annual) for k in keys]
    fig = go.Figure()
    for i, t in enumerate(tickers):
        ys = [series[t].get(k) for k in keys]
        ys = [None if v is None else v / div for v in ys]
        fig.add_bar(x=x, y=ys, name=t, marker=dict(color=CHART_COLORS[i % len(CHART_COLORS)],
                                                   cornerradius=3),
                    hovertemplate=(f"{t}  <b>%{{y:,.1f}}%</b><extra></extra>" if kind == "pct" else
                                   f"{t}  <b>$%{{y:,.2f}}{unit}</b><extra></extra>"))
    _style_fig(fig, top=30)
    fig.update_layout(barmode="group", bargap=0.25, bargroupgap=0.08, hovermode="closest",
                      title=dict(text=f"{label} · {'annual' if annual else 'quarterly'}"
                                      f"{'' if kind == 'pct' else f' ($' + unit + ')'}",
                                 x=0, y=0.98, font=dict(size=12, color=MUTED)))
    fig.update_xaxes(type="category", showspikes=False)
    fig.update_yaxes(ticksuffix="%" if kind == "pct" else "", tickprefix="" if kind == "pct" else "$",
                     zeroline=True, zerolinecolor=BORDER)
    return fig


def _ttm(st: dict, key: str, stmt: str = "q_income"):
    """Sum of the last four reported quarters, or None if any is missing."""
    vals = ((st.get(stmt) or {}).get(key) or [])[-4:]
    return sum(vals) if len(vals) == 4 and all(_ok(v) for v in vals) else None


def _first_ok(*vals):
    return next((v for v in vals if _ok(v)), None)


# label, getter, formatter, better ("hi" / "lo" / None)
def _fin_rows():
    money = lambda v: _large(v) if _ok(v) and v >= 0 else (f"-{_large(-v)}" if _ok(v) else "—")
    pct = lambda v: f"{v:.1f}%" if _ok(v) else "—"
    signed = lambda v: _pct(v, 1)
    ratio = lambda v: f"{v:.1f}" if _ok(v) else "—"
    net_cash = lambda f, st: (f.get("Cash") - f.get("Debt")
                              if _ok(f.get("Cash")) and _ok(f.get("Debt")) else None)
    return [
        ("Size", None, None, None),
        ("Market cap",       lambda f, st: f.get("Market Cap"),      money,  "hi"),
        ("Revenue (TTM)",    lambda f, st: _ttm(st, "Total Revenue"), money, "hi"),
        ("Net income (TTM)", lambda f, st: _ttm(st, "Net Income"),   money,  "hi"),
        ("Growth & profitability", None, None, None),
        ("Revenue growth (YoY)", lambda f, st: f.get("Rev Growth %"), signed, "hi"),
        ("Gross margin",     lambda f, st: f.get("Gross Margin %"),  pct,    "hi"),
        ("Operating margin", lambda f, st: f.get("Op Margin %"),     pct,    "hi"),
        ("Net margin",       lambda f, st: f.get("Profit Margin %"), pct,    "hi"),
        ("Cash & balance sheet", None, None, None),
        # reported FCF (operating cash flow − capex); Yahoo's "freeCashflow" field is a
        # levered estimate that can differ wildly for heavy spenders
        ("Free cash flow (TTM)", lambda f, st: _first_ok(_ttm(st, "Free Cash Flow", "q_cash"),
                                                         f.get("FCF")), money, "hi"),
        ("Cash",             lambda f, st: f.get("Cash"),            money,  "hi"),
        ("Debt",             lambda f, st: f.get("Debt"),            money,  "lo"),
        ("Net cash",         net_cash,                               money,  "hi"),
        ("Valuation", None, None, None),
        ("P/E",              lambda f, st: f.get("P/E"),             ratio,  "lo"),
        ("Forward P/E",      lambda f, st: f.get("Fwd P/E"),         ratio,  "lo"),
        ("PEG",              lambda f, st: f.get("PEG"),             ratio,  "lo"),
        ("EV/EBITDA",        lambda f, st: f.get("EV/EBITDA"),       ratio,  "lo"),
        ("1Y return",        lambda f, st: f.get("1Y %"),            signed, "hi"),
    ]


def _fin_compare_table(fund: dict, stmts: dict, tickers: list):
    head = html.Tr([html.Th("")] + [
        html.Th([html.Span(className="fin-dot",
                           style={"background": CHART_COLORS[i % len(CHART_COLORS)]}), t])
        for i, t in enumerate(tickers)])
    body = []
    for label, get, fmt, better in _fin_rows():
        if get is None:
            body.append(html.Tr(html.Td(label, colSpan=len(tickers) + 1, className="fin-group")))
            continue
        vals = [get(fund.get(t) or {}, stmts.get(t) or {}) for t in tickers]
        vals = [v if _ok(v) else None for v in vals]
        # valuation multiples only count when positive (a negative P/E isn't "cheap")
        cand = [v for v in vals if v is not None and (better != "lo" or label == "Debt" or v > 0)]
        best = None
        if len(cand) > 1 and better:
            best = max(cand) if better == "hi" else min(cand)
        body.append(html.Tr([html.Td(label)] + [
            html.Td(fmt(v), className=_cx("best" if v is not None and v == best else "",
                                          "neg" if v is not None and v < 0 and fmt is not None
                                          and label not in ("P/E", "Forward P/E", "PEG", "EV/EBITDA")
                                          else ""))
            for v in vals]))
    return html.Div(html.Table([html.Thead(head), html.Tbody(body)],
                               className="fin-table fin-compare"), className="fin-table-wrap")


# ── Tables ────────────────────────────────────────────────────────────────────
# source column -> (header, kind)
COL_SPECS = {
    "Ticker":          ("Symbol",     "ticker"),
    "Company":         ("Name",       "text"),
    "Sector":          ("Sector",     "text"),
    "Price":           ("Price",      "price"),
    "1D %":            ("1D",         "pct"),
    "1W %":            ("1W",         "pct"),
    "1M %":            ("1M",         "pct"),
    "3M %":            ("3M",         "pct"),
    "6M %":            ("6M",         "pct"),
    "1Y %":            ("1Y",         "pct"),
    "Market Cap":      ("Mkt cap",    "cap"),
    "P/E":             ("P/E",        "num"),
    "Fwd P/E":         ("Fwd P/E",    "num"),
    "PEG":             ("PEG",        "num"),
    "EPS":             ("EPS",        "num"),
    "Rev Growth %":    ("Rev growth", "pct"),
    "Profit Margin %": ("Net margin", "pct"),
    "Gross Margin %":  ("Gross margin", "pct"),
    "Op Margin %":     ("Op margin",  "pct"),
    "EV/EBITDA":       ("EV/EBITDA",  "num"),
    "FCF":             ("FCF",        "cap"),
    "D/E %":           ("Debt/equity", "pos"),
    "52W High":        ("52W high",   "price"),
    "52W Low":         ("52W low",    "price"),
    "52W Pos %":       ("52W pos",    "pos"),
    "Avg Volume":      ("Avg vol",    "vol"),
    "Rating":          ("Consensus",  "text"),
    "Target":          ("Target",     "price"),
    "Upside %":        ("PT upside",  "pct"),
    "Short %":         ("Short float", "pos1"),
    "Earnings":        ("Next earnings", "date"),
}
SCREENER_COLS = ["Ticker", "Company", "Price", "1D %", "1W %", "1M %", "3M %", "6M %", "1Y %",
                 "Market Cap", "P/E", "Fwd P/E", "PEG", "Rev Growth %", "Profit Margin %",
                 "Rating", "Target", "Upside %", "Short %", "Earnings", "52W Pos %", "Avg Volume"]
SECTOR_COLS   = ["Ticker", "Company", "Price", "1D %", "1M %", "1Y %", "Market Cap", "P/E",
                 "Fwd P/E", "EPS", "52W High", "52W Low", "52W Pos %", "Avg Volume"]
ALL_US_COLS   = ["Ticker", "Company", "Sector", "Price", "1D %", "1W %", "1M %", "3M %", "6M %",
                 "1Y %", "Market Cap", "P/E", "Fwd P/E", "PEG", "EPS", "Rev Growth %",
                 "Gross Margin %", "Op Margin %", "Profit Margin %", "EV/EBITDA", "FCF", "D/E %",
                 "52W Pos %", "Avg Volume"]
WATCH_FILTER_COLS = SCREENER_COLS + ["Sector", "Gross Margin %", "Op Margin %", "EV/EBITDA",
                                     "FCF", "D/E %"]

_FMT = {
    "price": Format(precision=2, scheme=Scheme.fixed, group=True).symbol(Symbol.yes).symbol_prefix("$"),
    "pct":   Format(precision=2, scheme=Scheme.fixed, sign=Sign.positive).symbol(Symbol.yes).symbol_suffix("%"),
    "pos":   Format(precision=0, scheme=Scheme.fixed).symbol(Symbol.yes).symbol_suffix("%"),
    "pos1":  Format(precision=1, scheme=Scheme.fixed).symbol(Symbol.yes).symbol_suffix("%"),
    "num":   Format(precision=2, scheme=Scheme.fixed, group=True),
    "cap":   Format(precision=1, scheme=Scheme.fixed, group=True).symbol(Symbol.yes)
                 .symbol_prefix("$").symbol_suffix("B"),
    "vol":   Format(precision=1, scheme=Scheme.fixed, group=True).symbol(Symbol.yes).symbol_suffix("M"),
}


def _col_id(src):
    return "c_" + re.sub(r"[^A-Za-z0-9]", "", src)


def _table_columns(srcs):
    cols = []
    for s in srcs:
        name, kind = COL_SPECS[s]
        c = {"name": name, "id": _col_id(s)}
        if kind in _FMT:
            c.update(type="numeric", format=_FMT[kind])
        cols.append(c)
    return cols


def _table_rows(df: pd.DataFrame, srcs) -> list:
    out = []
    for rec in df.to_dict("records"):
        d = {"id": rec.get("Ticker")}
        for s in srcs:
            kind = COL_SPECS[s][1]
            v = rec.get(s)
            if kind in ("ticker", "text"):
                d[_col_id(s)] = str(v) if _ok(v) else ""
                continue
            if kind == "date":
                d[_col_id(s)] = (time.strftime("%Y-%m-%d", time.localtime(v))
                                 if _ok(v) and v > time.time() - 86400 else "")
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                v = None
            if v is not None and v == v and abs(v) != float("inf"):
                v = v / 1e9 if kind == "cap" else v / 1e6 if kind == "vol" else v
                d[_col_id(s)] = round(v, 4)
            else:
                d[_col_id(s)] = None
        out.append(d)
    return out


def _table_props(srcs):
    pct_ids = [_col_id(s) for s in srcs if COL_SPECS[s][1] == "pct"]
    cond = []
    for c in pct_ids:
        cond += [{"if": {"filter_query": f"{{{c}}} > 0", "column_id": c}, "color": GREEN},
                 {"if": {"filter_query": f"{{{c}}} < 0", "column_id": c}, "color": RED}]
    return dict(
        sort_action="native",
        export_format="csv",
        export_headers="display",
        style_as_list_view=True,
        style_table={"overflowX": "auto", "minWidth": "100%"},
        style_cell={
            "backgroundColor": SURFACE, "color": TEXT, "fontFamily": FONT,
            "fontSize": "13px", "padding": "10px 12px", "whiteSpace": "nowrap",
            "border": "none", "borderBottom": f"1px solid {GRID}", "textAlign": "right",
        },
        style_header={
            "backgroundColor": SURFACE, "color": MUTED, "fontWeight": "500",
            "fontSize": "12px", "borderBottom": f"1px solid {BORDER}", "borderTop": "none",
        },
        style_cell_conditional=[
            {"if": {"column_id": _col_id("Ticker")}, "textAlign": "left",
             "fontWeight": "700", "color": TEXT},
            {"if": {"column_id": _col_id("Company")}, "textAlign": "left", "color": MUTED,
             "maxWidth": "220px", "overflow": "hidden", "textOverflow": "ellipsis"},
            {"if": {"column_id": _col_id("Sector")}, "textAlign": "left", "color": MUTED},
        ],
        style_header_conditional=[
            {"if": {"column_id": _col_id(s)}, "textAlign": "left"}
            for s in ("Ticker", "Company", "Sector")
        ],
        style_data_conditional=cond + [
            {"if": {"state": "active"}, "backgroundColor": SURFACE_2, "border": "none",
             "borderBottom": f"1px solid {GRID}"},
            {"if": {"state": "selected"}, "backgroundColor": SURFACE_2, "border": "none",
             "borderBottom": f"1px solid {GRID}"},
        ],
    )


def _make_table(df: pd.DataFrame, srcs, id_=None):
    srcs = [s for s in srcs if s in df.columns]
    kw = {"id": id_} if id_ else {}
    return dash_table.DataTable(
        data=_table_rows(df, srcs), columns=_table_columns(srcs),
        page_action="none", **_table_props(srcs), **kw,
    )

# ── App init ──────────────────────────────────────────────────────────────────
app = Dash(
    __name__,
    external_stylesheets=[
        "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap",
    ],
    update_title=None,          # assets/ux.js shows a progress bar instead of "Updating..."
    meta_tags=[
        {"name": "viewport", "content": "width=device-width, initial-scale=1"},
        {"name": "theme-color", "content": BG},
        {"name": "color-scheme", "content": "light"},
        {"name": "apple-mobile-web-app-capable", "content": "yes"},
        {"name": "apple-mobile-web-app-status-bar-style", "content": "default"},
        {"name": "description", "content": "Personal markets dashboard and stock screener"},
    ],
)
app.title = "Screener"
_FAVICON = urllib.parse.quote(
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
    "<stop offset='0' stop-color='#7989a7'/><stop offset='1' stop-color='#3e5079'/></linearGradient></defs>"
    "<rect width='32' height='32' rx='8' fill='url(#g)'/>"
    "<path d='M7 21l6-6 4 4 8-9' fill='none' stroke='white' stroke-width='3' "
    "stroke-linecap='round' stroke-linejoin='round'/></svg>")
app.index_string = f"""<!DOCTYPE html>
<html lang="en">
<head>
{{%metas%}}
<title>{{%title%}}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{_FAVICON}">
{{%css%}}
</head>
<body>
<!-- "Fuji morning" backdrop: gradient + contour lines, parallax-scrolled by assets/scene.js -->
<div id="bg-scene" aria-hidden="true"><div class="bg-grad"></div><div class="bg-lines"></div></div>
{{%app_entry%}}
<footer>
{{%config%}}
{{%scripts%}}
{{%renderer%}}
</footer>
</body>
</html>"""


# ── Hover chart data (assets/hovercharts.js) ─────────────────────────────────
_hist_fail: dict = {}         # symbol -> time of last failed lookup (avoid hammering Yahoo)


def _history_1y_one(sym: str):
    """1Y daily closes for one symbol. Shares the bulk cache; uses Ticker.history
    (not yf.download) so it is safe to run alongside other callbacks' downloads."""
    now = time.time()
    hit = _hist_cache.get(sym)
    if hit and now - hit[0] < HIST_CACHE_TTL:
        return hit[1]
    if now - _hist_fail.get(sym, 0) < 300:
        return None
    try:
        h = yf.Ticker(sym).history(period="1y", auto_adjust=True)
        ser = _clean_series(h["Close"]) if "Close" in h else None
    except Exception as e:
        print(f"Hover history error {sym}: {e}")
        ser = None
    if ser is None or len(ser) < 2:
        _hist_fail[sym] = now
        return None
    _hist_cache[sym] = (now, ser)
    return ser


@app.server.route("/api/spark/<sym>")
def api_spark(sym):
    from flask import jsonify
    sym = (sym or "").strip().upper()
    if not _TICKER_OK.fullmatch(sym):
        return jsonify(error="bad symbol"), 400
    ser = _history_1y_one(sym)
    if ser is None:
        return jsonify(error="no data"), 404
    ser = ser[ser.index >= ser.index[-1] - pd.DateOffset(months=6)]
    if len(ser) < 2:
        return jsonify(error="no data"), 404
    first, last = float(ser.iloc[0]), float(ser.iloc[-1])
    resp = jsonify(
        sym=sym,
        d=ser.index.strftime("%Y-%m-%d").tolist(),
        c=[round(float(v), 4) for v in ser],
        first=first, last=last, chg=(last / first - 1) * 100 if first else None,
        hi=float(ser.max()), lo=float(ser.min()),
    )
    resp.headers["Cache-Control"] = "private, max-age=600"
    return resp

# ── Markets tab ───────────────────────────────────────────────────────────────
markets_tab = html.Div([
    dcc.Store(id="store-market-data"),
    dcc.Store(id="store-mkt-xrange", data=None),
    _page_head("Markets", "US indices, rates and sector performance", [
        html.Div(id="markets-status", className="status"),
        _btn("Refresh", "btn-markets-refresh"),
    ]),
    html.Div(id="div-market-indices", className="grid-indices",
             children=[html.Div(className="idx-card", style={"height": "170px"})
                       for _ in MARKET_INDICES]),
    html.Div([
        _panel([
            dcc.Graph(id="graph-markets-chart", config={"displayModeBar": False},
                      style={"height": "380px"}, figure=_empty_fig("Loading…")),
        ], title="Index performance", sub="% change from start of view · drag to zoom"),
        _panel([
            dcc.Graph(id="graph-sector-bars", config={"displayModeBar": False},
                      style={"height": "380px"}, figure=_empty_fig("Loading…")),
        ], title="Sector performance", sub="SPDR sector ETFs",
           right=_seg("seg-sector-period",
                      [{"label": "1D", "value": "pct1d"}, {"label": "1W", "value": "pct1w"},
                       {"label": "1M", "value": "pct1m"}, {"label": "3M", "value": "pct3m"}],
                      "pct1d")),
    ], className="grid-2 mb"),
    _panel(html.Div(id="div-movers", className="movers-grid"),
           title="Today’s movers", sub="US stocks over $2B market cap"),
])

# ── Compare panel (sticky charts beside the cards) ────────────────────────────
def _compare_panel(prefix, height=250, extra=None):
    return html.Div(_kids(
        _panel([
            # shown until a card is picked (a clientside callback toggles .has-sel)
            html.Div([
                html.Div(className="cmp-empty-art", children=[html.Span(), html.Span(), html.Span()]),
                html.Div("Nothing selected yet", className="cmp-empty-title"),
                html.Div("Click a card for its snapshot and price chart, or several to compare "
                         "them against the S&P 500.", className="cmp-empty-sub"),
            ], className="cmp-empty"),
            html.Div([
                html.Div(id=f"div-{prefix}snapshot"),
                html.Div("Change from start of view · dotted = S&P 500", className="chart-label"),
                dcc.Graph(id=f"graph-{prefix}normalized", config={"displayModeBar": False}, responsive=True,
                          style={"height": f"{height}px"},
                          figure=_empty_fig("Select stocks to compare")),
                html.Div("Price", className="chart-label", style={"marginTop": "8px"}),
                dcc.Graph(id=f"graph-{prefix}price", config={"displayModeBar": False}, responsive=True,
                          style={"height": f"{height}px"},
                          figure=_empty_fig("Click any card to chart it")),
            ], className="cmp-charts"),
        ], title="Compare", sub="Click cards to add or remove · drag a chart to zoom"),
        extra,
    ), id=f"cmp-{prefix}side", className="explore-side")

# ── Screener tab ──────────────────────────────────────────────────────────────
screener_tab = html.Div([
    dcc.Store(id="store-data"),
    dcc.Store(id="store-scr-run", data=None),    # loading a saved list re-runs the screener
    dcc.Store(id="store-selected", data=[]),
    dcc.Store(id="store-scr-xrange", data=None),

    _page_head("Screener", "Track a watchlist and compare performance", [
        html.Div(id="status-bar", className="status"),
    ]),

    _panel(html.Div([
        _field("Tickers", dcc.Input(id="input-tickers", type="text", className="inp",
                                    placeholder="AAPL MSFT NVDA — leave blank for tickers.txt",
                                    debounce=False, **PERSIST), className="grow"),
        html.Div([html.Div("Watchlist", className="field-label"),
                  dcc.Dropdown(id="dd-watchlist", options=[],    # filled from store-watchlists
                               placeholder="Load a list…", clearable=True)],
                 className="field", style={"width": "220px"}),
        html.Div([html.Div("Save as", className="field-label"),
                  html.Div([dcc.Input(id="input-list-name", type="text", className="inp",
                                      placeholder="List name", style={"width": "150px"}),
                            _btn("Save", "btn-save-list"),
                            _btn("Delete", "btn-delete-list", "btn-danger btn-ghost")],
                           style={"display": "flex", "gap": "6px"})],
                 className="field"),
        _field("Period", _seg("dd-period", PERIOD_OPTIONS, "1M")),
        html.Div([_btn("Clear selection", "btn-clear", "btn-ghost"),
                  _btn("Run screener", "btn-run", "btn-primary")],
                 style={"display": "flex", "gap": "8px"}),
    ], className="toolbar"), className="mb"),
    html.Div(id="list-status", className="status", style={"margin": "-6px 0 12px"}),

    html.Div([
        html.Div(id="div-bubbles", className="card-grid",
                 children=[_empty("Press “Run screener” to load your watchlist")]),
        _compare_panel(""),
    ], className="explore"),

    _panel(html.Div(id="div-metrics-table"), title="Fundamentals",
           sub="Click a column header to sort", className="mb"),
    _panel(dcc.Graph(id="graph-treemap", config={"displayModeBar": False},
                     style={"height": "380px"}, figure=_empty_fig("Run the screener to build the map")),
           title="Market map", sub="Sized by market cap · colored by selected period · click to select"),
])

# ── Filter tab ────────────────────────────────────────────────────────────────
def _filter_item(fid, label, unit, yfield, col):
    return html.Div([
        html.Div(html.Span(label + (f"  ({unit})" if unit else "")), className="field-label"),
        html.Div([
            dcc.Input(id=f"f-{fid}-min", type="number", placeholder="Min", debounce=False, **PERSIST),
            dcc.Input(id=f"f-{fid}-max", type="number", placeholder="Max", debounce=False, **PERSIST),
        ], className="range-row"),
    ], className="filter-item field")


def _filter_groups():
    groups = {}
    for fid, label, unit, group, yfield, _s, col in FILTERS:
        groups.setdefault(group, []).append(_filter_item(fid, label, unit, yfield, col))
    return [html.Div([html.Div(g, className="filter-group-title"), *items],
                     className="filter-group") for g, items in groups.items()]


filter_tab = html.Div([
    dcc.Store(id="store-flt-xrange", data=None),
    dcc.Store(id="store-filter-autorun", data=None),
    _page_head("Stock Filter", "Screen NYSE & NASDAQ stocks by fundamentals and performance"),
    html.Div([
        _panel([
            _field("Universe", _seg("filter-universe",
                                    [{"label": "All US stocks", "value": "all"},
                                     {"label": "Watchlist", "value": "watchlist"}], "all")),
            html.Div(_field("Tickers", dcc.Input(id="filter-input-tickers", type="text",
                                                 className="inp",
                                                 placeholder="Blank = tickers.txt", **PERSIST)),
                     id="filter-tickers-wrap", className="hidden", style={"marginTop": "12px"}),
            html.Div([html.Div("Presets", className="field-label"),
                      html.Div([html.Button(name, id=f"btn-preset-{k}", n_clicks=0, className="pill")
                                for k, (name, _) in FILTER_PRESETS.items()],
                               className="chip-row")],
                     className="field", style={"margin": "14px 0 6px"}),
            html.Div([
                html.Div("Saved screens", className="field-label"),
                dcc.Dropdown(id="dd-screen", options=[], placeholder="Load a screen…", clearable=True),
                html.Div([dcc.Input(id="input-screen-name", type="text", className="inp",
                                    placeholder="Screen name"),
                          _btn("Save", "btn-save-screen"),
                          _btn("Delete", "btn-delete-screen", "btn-danger btn-ghost")],
                         className="screen-save", **{"data-enter": "btn-save-screen"}),
                html.Div(id="screen-status", className="status"),
            ], className="field", style={"margin": "12px 0 6px"}),
            html.Div(className="divider"),
            _field("Sectors", dcc.Dropdown(
                id="f-sectors", multi=True, placeholder="All sectors",
                options=[{"label": label, "value": yahoo} for label, yahoo, _ in SECTORS],
                **PERSIST)),
            html.Div(_filter_groups(), className="filter-groups"),
            html.Div([_btn("Reset", "btn-filter-reset", "btn-ghost"),
                      _btn("Screen", "btn-filter-run", "btn-primary btn-block")],
                     style={"display": "grid", "gridTemplateColumns": "auto 1fr", "gap": "8px",
                            "marginTop": "8px"}),
        ], title="Filters", sub="Press Enter in any box to screen", className="filter-aside",
           **{"data-enter": "btn-filter-run"}),

        html.Div([
            _panel([
                html.Div(id="div-filter-snapshot"),
                html.Div([
                    html.Div([html.Div("Change from start of view · dotted = S&P 500", className="chart-label"),
                              dcc.Graph(id="graph-filter-normalized", config={"displayModeBar": False}, responsive=True,
                                        style={"height": "280px"},
                                        figure=_empty_fig("Select rows to compare"))]),
                    html.Div([html.Div("Price", className="chart-label"),
                              dcc.Graph(id="graph-filter-price", config={"displayModeBar": False}, responsive=True,
                                        style={"height": "280px"},
                                        figure=_empty_fig("Tick a row to chart it"))]),
                ], className="grid-charts"),
            ], title="Compare", sub="Tick rows in the results to chart them",
               right=_btn("Clear selection", "btn-filter-clear", "btn-ghost"), className="mb"),
            _panel([
                html.Div([
                    _seg("seg-fin-metric", [{"label": l, "value": m} for m, l, _k in FIN_METRICS], "rev"),
                    _seg("seg-fin-period", [{"label": "Annual", "value": "a"},
                                            {"label": "Quarterly", "value": "q"}], "a"),
                ], className="fin-controls"),
                dcc.Loading(dcc.Graph(id="graph-filter-fin", config={"displayModeBar": False},
                                      responsive=True, style={"height": "300px"},
                                      figure=_empty_fig("Tick rows in the results to compare their financials")),
                            type="dot", color=ACCENT),
                html.Div(id="div-filter-fin-table"),
            ], title="Financials",
               sub=f"The rows you tick, side by side (up to {FIN_MAX_COMPARE}) · best in each row in green",
               className="mb"),
            _panel([
                dcc.Loading(dash_table.DataTable(
                    id="filter-table", data=[], columns=_table_columns(ALL_US_COLS),
                    row_selectable="multi", selected_rows=[], selected_row_ids=[],
                    page_action="native", page_size=25,
                    **_table_props(list(dict.fromkeys(ALL_US_COLS + WATCH_FILTER_COLS))),
                ), type="dot", color=ACCENT),
            ], title="Results", right=html.Div(id="filter-status", className="status")),
        ]),
    ], className="filter-layout"),
])

# ── What Changed tab ──────────────────────────────────────────────────────────
changes_tab = html.Div([
    dcc.Store(id="store-changes", data=None),
    _page_head("What Changed", "News about the stocks you follow and the screens you saved", [
        dcc.Loading(html.Div(id="changes-status", className="status"), type="dot", color=ACCENT),
        _btn("Refresh", "btn-changes-refresh"),
    ]),
    html.Div([
        _field("Compare with", _seg("seg-chg-window", [
            {"label": "Last session", "value": "1D"}, {"label": "1 week ago", "value": "1W"},
            {"label": "1 month ago", "value": "1M"}], "1D")),
        _field("Big move", _seg("seg-chg-move", [{"label": f"{n}%", "value": n}
                                                 for n in (3, 5, 10)], 5)),
    ], className="toolbar mb"),
    html.Div(id="div-chg-kpis", className="kpi-row mb"),
    html.Div([
        _panel(html.Div(id="div-chg-screens"), title="Saved screens",
               sub="Stocks that started or stopped matching"),
        _panel(html.Div(id="div-chg-moves"), title="Big moves", sub="Stocks you follow"),
        _panel(html.Div(id="div-chg-ratings"), title="Ratings and price targets",
               sub="Stocks you follow · Yahoo can list analyst actions days or weeks late"),
        _panel(html.Div(id="div-chg-earnings"), title="Earnings soon",
               sub=f"Next {EARNINGS_AHEAD} days"),
    ], className="changes-grid"),
])

# ── Sectors tab ───────────────────────────────────────────────────────────────
sectors_tab = html.Div([
    dcc.Store(id="store-sector-name",     data=None),
    dcc.Store(id="store-sector-data",     data=None),
    dcc.Store(id="store-sector-selected", data=[]),
    dcc.Store(id="store-sec-xrange",      data=None),

    _page_head("Sectors", "The 20 largest companies in each sector", [
        html.Div(id="sector-status", className="status"),
        _btn("Clear selection", "btn-sector-clear", "btn-ghost"),
    ]),
    html.Div(
        [html.Button([html.Span(label), html.Span("", className="pill-chg")],
                     id={"type": "sector-btn", "sector": yahoo}, n_clicks=0, className="pill")
         for label, yahoo, _ in SECTORS],
        className="chip-row mb",
    ),
    html.Div([
        dcc.Loading(html.Div(id="div-sector-bubbles", className="card-grid",
                             children=[_empty("Pick a sector above")]),
                    type="dot", color=ACCENT, parent_style={"minWidth": 0}),
        _compare_panel("sector-"),
    ], className="explore"),
    _panel(html.Div(id="div-sector-metrics-table"), title="Fundamentals",
           sub="Click a column header to sort"),
])

# ── News tab ──────────────────────────────────────────────────────────────────
news_tab = html.Div([
    dcc.Store(id="store-news-data",     data=None),
    dcc.Store(id="store-news-selected", data=[]),
    dcc.Store(id="store-news-xrange",   data=None),

    _page_head("In the News", "Stocks most mentioned in financial news", [
        dcc.Loading(html.Div(id="news-status", className="status"),
                    type="dot", color=ACCENT),
        _seg("dd-news-hours", [{"label": "24h", "value": 24}, {"label": "48h", "value": 48}], 48),
        _btn("Clear selection", "btn-news-clear", "btn-ghost"),
        _btn("Refresh", "btn-news-refresh"),
    ]),
    html.Div([
        html.Div(id="div-news-bubbles", className="card-grid",
                 children=[_empty("Loading news…")]),
        _compare_panel("news-", height=215,
                       extra=_panel(html.Div(id="div-news-headlines"), title="Headlines",
                                    id="news-headlines-panel", className="panel-grow")),
    ], className="explore"),
])

# ── Top News tab ──────────────────────────────────────────────────────────────
top_news_tab = html.Div([
    dcc.Store(id="store-top-data", data=None),

    _page_head("Top News",
               "The biggest market stories of the last 24–48 hours, grouped across outlets "
               "and ranked by how widely they’re covered", [
        dcc.Loading(html.Div(id="top-status", className="status"), type="dot", color=ACCENT),
        _seg("seg-top-hours", [{"label": "24h", "value": 24}, {"label": "48h", "value": 48}], 48),
        _btn("Refresh", "btn-top-refresh"),
    ]),
    html.Div(id="div-top-pulse", className="pulse-row"),
    html.Div(id="div-top-kpis", className="kpi-row brief-kpis"),
    html.Div([
        _panel([
            _seg("seg-top-topic", [{"label": t, "value": t} for t in ["All"] + BRIEF_TOPIC_NAMES],
                 "All"),
            html.Div(id="div-top-stories", className="story-list",
                     children=[_empty("Loading news…")]),
        ], title="Top stories", sub="Most-covered first · click a headline to read it"),
        html.Div([
            _panel(html.Div(id="div-top-topics"), title="By topic",
                   sub="Share of the top stories"),
            _panel(html.Div(id="div-top-tickers"), title="Most mentioned",
                   sub="Stocks named most often in the coverage"),
        ], className="brief-side"),
    ], className="brief"),
])

# ── Analyst tab ───────────────────────────────────────────────────────────────
analyst_tab = html.Div([
    dcc.Store(id="store-an-data",     data=None),
    dcc.Store(id="store-an-selected", data=[]),
    dcc.Store(id="store-an-xrange",   data=None),

    _page_head("Analyst Coverage",
               "Stocks drawing the most Wall Street analyst attention — rating changes, "
               "price targets and analyst headlines", [
        dcc.Loading(html.Div(id="an-status", className="status"), type="dot", color=ACCENT),
        _btn("Refresh", "btn-an-refresh"),
    ]),
    html.Div([
        _field("Time window", _seg("seg-an-window",
                                   [{"label": k, "value": k} for k in ANALYST_WINDOWS], "1M")),
        _field("Rank by", _seg("seg-an-sort", [
            {"label": "Most coverage", "value": "coverage"},
            {"label": "Upgrades",      "value": "upgrades"},
            {"label": "Downgrades",    "value": "downgrades"},
            {"label": "Target upside", "value": "upside"},
        ], "coverage")),
        html.Div(_btn("Clear selection", "btn-an-clear", "btn-ghost"), style={"marginLeft": "auto"}),
    ], className="toolbar mb"),
    html.Div(id="div-an-kpis", className="kpi-row mb"),
    html.Div([
        html.Div(id="div-an-bubbles", className="card-grid",
                 children=[_empty("Loading analyst coverage…")]),
        _compare_panel("an-", height=200, extra=_panel(
            html.Div(id="div-an-detail"),
            right=_seg("seg-an-detail", [{"label": "Headlines", "value": "news"},
                                         {"label": "Analyst actions", "value": "actions"}], "news"),
            title=html.Span(id="an-detail-title"), className="panel-grow")),
    ], className="explore"),
])

# ── Themes tab ────────────────────────────────────────────────────────────────
THEME_WINDOWS = ["1D", "1W", "1M", "3M", "YTD", "1Y"]

themes_tab = html.Div([
    dcc.Store(id="store-themes",          data=None),
    dcc.Store(id="store-theme-stocks",    data=None),
    dcc.Store(id="store-theme-name",      data="ai-compute"),
    dcc.Store(id="store-theme-selected",  data=[]),
    dcc.Store(id="store-theme-xrange",    data=None),
    dcc.Store(id="store-themechart-xrange", data=None),

    _page_head("Themes",
               "Equal-weight baskets for the AI-infrastructure trade · ★ = names in your watchlist", [
        dcc.Loading(html.Div(id="theme-status", className="status"), type="dot", color=ACCENT),
        _seg("seg-theme-window", [{"label": w, "value": w} for w in THEME_WINDOWS], "1M"),
        _btn("Refresh", "btn-theme-refresh"),
    ]),
    html.Div(id="div-theme-tiles", className="theme-grid mb",
             children=[html.Div(className="theme-tile", style={"height": "150px"}) for _ in THEMES]),
    _panel(dcc.Graph(id="graph-themes-chart", config={"displayModeBar": False},
                     style={"height": "390px"}, figure=_empty_fig("Loading…")),
           title="Theme performance vs S&P 500",
           sub="Equal-weight, rebalanced daily · % change from start of view · drag to zoom",
           className="mb"),
    html.Div([html.Div(id="theme-members-head", className="section-title"),
              _btn("Clear selection", "btn-theme-clear", "btn-ghost")],
             className="section-head"),
    html.Div([
        html.Div(id="div-theme-bubbles", className="card-grid",
                 children=[_empty("Loading…")]),
        _compare_panel("theme-"),
    ], className="explore"),
])

# ── Map tab ───────────────────────────────────────────────────────────────────
map_tab = html.Div(className="map-page", children=[
    html.Div([
        html.Div([
            html.H1("Market Map", className="map-title"),
            dcc.Loading(html.Div(id="map-status", className="map-summary"),
                        type="dot", color=ACCENT, parent_className="map-summary-wrap"),
        ], className="map-head-left"),
        html.Div([
            _seg("seg-map-period", [{"label": p, "value": p} for p, *_ in MAP_PERIODS], "1D"),
            _seg("seg-map-universe", [{"label": "S&P 500", "value": "sp500"},
                                      {"label": "Watchlist", "value": "watchlist"}], "sp500"),
            _seg("seg-map-size", [{"label": "Market cap", "value": "cap"},
                                  {"label": "Equal", "value": "equal"}], "cap"),
            # state lives in assets/hovercharts.js (localStorage); Alt toggles it too
            html.Button([html.Span(className="tgl-switch"), "6M chart"],
                        id="btn-map-spark", n_clicks=0, className="btn btn-toggle is-on",
                        title="Show a 6-month price chart when hovering a stock (Alt)",
                        **{"aria-pressed": "true"}),
            html.Button("↻", id="btn-map-refresh", n_clicks=0, title="Refresh data",
                        className="btn btn-icon"),
        ], className="map-controls"),
    ], className="map-head"),
    html.Div(dcc.Graph(id="graph-map", config={"displayModeBar": False}, responsive=True,
                       className="map-graph", figure=_empty_fig("Loading the S&P 500 map…")),
             className="map-panel"),
    html.Div([
        html.Div(id="map-foot", className="map-foot"),
        html.Div(id="map-legend", className="map-legend", children=_map_legend("1D")),
    ], className="map-footer"),
])

# ── Deep Dive tab ─────────────────────────────────────────────────────────────
deep_tab = html.Div([
    dcc.Store(id="store-picks",       data=None),
    dcc.Store(id="store-dive-ticker", data=None, storage_type="local"),
    dcc.Store(id="store-dive-data",   data=None),
    dcc.Store(id="store-dive-xrange", data=None),

    _page_head("Deep Dive", "Company history, leadership and financial trends", [
        dcc.Loading(html.Div(id="dive-status", className="status"), type="dot", color=ACCENT),
        html.Div([dcc.Input(id="dive-input", type="text", className="inp", placeholder="Any ticker…",
                            debounce=False, n_submit=0, style={"width": "140px"}),
                  _btn("Dive in", "btn-dive-go", "btn-primary")],
                 style={"display": "flex", "gap": "6px"}),
    ]),

    _panel(html.Div(id="div-picks", className="picks-grid",
                    children=[_empty("Building this week’s picks…")]),
           title="This week’s 10",
           sub=html.Span(id="picks-sub"),
           right=html.Div([dcc.Loading(html.Div(id="picks-status", className="status"),
                                       type="dot", color=ACCENT),
                           _btn("Regenerate", "btn-picks-regen", "btn-ghost")],
                          style={"display": "flex", "gap": "8px", "alignItems": "center"}),
           className="mb"),

    html.Div(id="dive-wrap", className="hidden", children=[
        html.Div(id="dive-header", className="dive-header"),
        html.Div([
            html.Div([
                _panel(html.Div(id="dive-about", className="about"), title="What they do"),
                _panel(html.Div(id="dive-drivers"), title="What’s driving results",
                       sub="Derived from reported financials, earnings history and consensus estimates"),
                _panel([
                    html.Div("Revenue, net income & operating margin", className="chart-label"),
                    dcc.Graph(id="graph-dive-fin", config={"displayModeBar": False}, responsive=True,
                              style={"height": "300px"}, figure=_empty_fig("")),
                    html.Div(id="dive-fin-table"),
                    html.Div([
                        html.Div([html.Div("Earnings per share — reported vs. consensus",
                                           className="chart-label"),
                                  dcc.Graph(id="graph-dive-eps", config={"displayModeBar": False}, responsive=True,
                                            style={"height": "250px"}, figure=_empty_fig(""))]),
                        html.Div([html.Div("Cash flow", className="chart-label"),
                                  dcc.Graph(id="graph-dive-cash", config={"displayModeBar": False}, responsive=True,
                                            style={"height": "250px"}, figure=_empty_fig(""))]),
                    ], className="grid-charts", style={"marginTop": "14px"}),
                ], title="Financial trends",
                   right=_seg("seg-dive-period", [{"label": "Quarterly", "value": "q"},
                                                  {"label": "Annual", "value": "a"}], "a")),
                _panel(html.Div(id="dive-history"), title="History & background"),
            ], className="dive-main"),
            html.Div([
                _panel([html.Div(id="dive-snapshot"),
                        html.Div("Price · 1 year", className="chart-label"),
                        dcc.Graph(id="graph-dive-price", config={"displayModeBar": False}, responsive=True,
                                  style={"height": "250px"}, figure=_empty_fig(""))],
                       title="Snapshot"),
                _panel(html.Div(id="dive-leaders"), title="Leadership"),
                _panel(html.Div(id="dive-filings"), title="SEC filings"),
            ], className="dive-side"),
        ], className="dive-grid"),
    ]),
])

# ── Learn tab ─────────────────────────────────────────────────────────────────
learn_tab = html.Div([
    dcc.Store(id="store-learn-current",  data=None, storage_type="local"),
    dcc.Store(id="store-learn-progress", data={"done": [], "scores": {}, "reviews": []},
              storage_type="local"),
    dcc.Store(id="store-quiz", data=None),

    _page_head("Learn",
               f"A new investing concept every {LEARN_CADENCE_DAYS} days — explained, shown on your "
               "watchlist, then quizzed", [
        html.Div(id="learn-status", className="status"),
        _btn("Surprise me", "btn-learn-surprise", "btn-ghost"),
        _btn("Next lesson →", "btn-learn-next", "btn-primary"),
    ]),
    html.Div([
        html.Div([
            dcc.Loading(_panel(html.Div(id="div-lesson", children=[_empty("Loading lesson…")])),
                        type="dot", color=ACCENT),
            _panel([
                html.Div(id="div-quiz"),
                html.Div([_btn("Check answers", "btn-quiz-check", "btn-primary"),
                          _btn("New mixed review", "btn-learn-review", "btn-ghost"),
                          html.Div(id="div-quiz-result", className="quiz-result")],
                         className="quiz-actions"),
            ], title=html.Span(id="quiz-title"), sub="Pick an answer for each question, then check",
               className="quiz-panel"),
        ], className="learn-main"),
        html.Div([
            _panel(html.Div(id="div-learn-progress"), title="Your progress"),
            _panel(html.Div(id="div-library"), title="Library",
                   sub="Click any lesson to study it now"),
        ], className="learn-side"),
    ], className="learn-grid"),
])

# ── Root layout ───────────────────────────────────────────────────────────────
# label, tab value, URL slug (#slug, and #deep-dive/NVDA for a company), content
TABS = [
    ("Markets",   "tab-markets",  "markets",   markets_tab),
    ("What Changed", "tab-changes", "what-changed", changes_tab),
    ("Map",       "tab-map",      "map",       map_tab),
    ("Top News",  "tab-top-news", "top-news",  top_news_tab),
    ("Themes",    "tab-themes",   "themes",    themes_tab),
    ("Screener",  "tab-screener", "screener",  screener_tab),
    ("Filter",    "tab-filter",   "filter",    filter_tab),
    ("Sectors",   "tab-sectors",  "sectors",   sectors_tab),
    ("News",      "tab-news",     "news",      news_tab),
    ("Analysts",  "tab-analyst",  "analysts",  analyst_tab),
    ("Deep Dive", "tab-deep",     "deep-dive", deep_tab),
    ("Learn",     "tab-learn",    "learn",     learn_tab),
]


def _search_options() -> list:
    """Autocomplete for the global search: watchlist, theme members and the S&P 500."""
    try:
        sp = load_sp500()
    except Exception:
        sp = {}
    names = {s: (sp.get(s) or {}).get("name") or "" for s in sp}
    for s in list(_my_tickers()) + [m for *_x, ms in THEMES for m in ms]:
        names.setdefault(s, "")
    first = list(dict.fromkeys(list(_my_tickers()) + sorted(names)))
    return [html.Option(value=s, label=names.get(s) or s) for s in first]


def _load_screens_safe() -> dict:
    try:
        return screens.load_screens()
    except (OSError, ValueError, TypeError, AttributeError) as e:
        print(f"Saved screens could not be read: {e}")
        return {}


def serve_layout():
    # a function, so saved watchlists and the search list are fresh on every page load
    return html.Div(className="app", children=[
        dcc.Location(id="url", refresh=False),
        dcc.Store(id="store-watchlists", data=load_watchlists()),
        dcc.Store(id="store-screens", data=_load_screens_safe()),
        dcc.Store(id="store-dive-request", data=None),   # ticker sent to Deep Dive from elsewhere
        dcc.Store(id="store-dive-scroll", data=None),
        dcc.Interval(id="interval-markets", interval=5 * 60 * 1000, n_intervals=0),

        html.Header([
            html.Div([html.Div("S", className="brand-mark"),
                      html.Span("Screener", className="brand-name"),
                      html.Span(id="div-market-state", className="mkt-state")], className="brand"),
            html.Div(id="div-ticker-strip", className="ticker-strip"),
            html.Div([
                html.Span("⌕", className="search-icon", **{"aria-hidden": "true"}),
                dcc.Input(id="global-search", type="text", list="ticker-list", n_submit=0,
                          placeholder="Search any ticker…", autoComplete="off",
                          spellCheck=False, debounce=False, className="search-inp"),
                html.Kbd("/", className="search-kbd", title="Press / or Ctrl+K to search"),
                html.Datalist(id="ticker-list", children=_search_options()),
            ], className="search"),
            html.Div([html.Span(className="host-dot"), f"{LOCAL_IP}:{PORT}"], className="host",
                     title="Open this address on your phone (same Wi-Fi)"),
        ], className="topbar"),

        dcc.Tabs(
            id="main-tabs", value="tab-markets", mobile_breakpoint=0,
            className="app-tabs", content_className="app-content",
            children=[dcc.Tab(label=label, value=value, className="nav-tab",
                              selected_className="nav-tab--selected", children=content)
                      for label, value, _slug, content in TABS],
        ),
        html.Div(id="kbd-help", className="kbd-help hidden", children=[
            html.Div("Keyboard shortcuts", className="kbd-help-title"),
            *[html.Div([html.Span([html.Kbd(k) for k in keys]), html.Span(desc)], className="kbd-row")
              for keys, desc in ((["/"], "Search a ticker"), (["Ctrl", "K"], "Search a ticker"),
                                 (["["], "Previous tab"), (["]"], "Next tab"),
                                 (["Enter"], "Run / open the focused item"),
                                 (["?"], "Show or hide this help"), (["Esc"], "Close"))],
        ]),
    ])


app.layout = serve_layout

# ── Shared callback helpers ───────────────────────────────────────────────────
def _toggle_from_click(selected, clear_prefix):
    """Selection toggle for pattern-matched card clicks; returns new list or no_update."""
    ctx = callback_context
    if not ctx.triggered:
        return no_update
    trig = ctx.triggered[0]
    selected = list(selected or [])
    if trig["prop_id"].startswith(clear_prefix):
        return []
    if not trig.get("value"):          # cards re-render with n_clicks=0
        return no_update
    try:
        ticker = json.loads(trig["prop_id"].rsplit(".", 1)[0]).get("ticker", "")
    except Exception:
        return no_update
    if not ticker:
        return no_update
    return [t for t in selected if t != ticker] if ticker in selected else selected + [ticker]


# Browser-side: when a chart is zoomed / a range button is clicked, apply the same
# x-range to all charts in the group, re-base % charts to the first visible day,
# and refit the y-axis to the visible window.
_RESCALE_JS = """
function() {
    const IDS = __IDS__, NORM = __NORM__, n = IDS.length;
    const args = Array.from(arguments);
    const NU = window.dash_clientside.no_update;
    const none = Array(n + 1).fill(NU);
    const ctx = window.dash_clientside.callback_context;
    if (!ctx.triggered.length) return none;
    const k = IDS.indexOf(ctx.triggered[0].prop_id.split(".")[0]);
    const rd = args[k], figs = args.slice(n, 2 * n);
    if (k < 0 || !rd || figs.some(f => !f || !f.data || !f.data.length)) return none;

    const ms = s => {
        s = String(s).replace(" ", "T");
        if (s.length <= 10) s += "T00:00:00";
        if (!/(Z|[+-]\\d\\d:\\d\\d)$/.test(s)) s += "Z";
        return Date.parse(s);
    };
    let x0, x1;
    if (rd["xaxis.range[0]"] !== undefined) { x0 = rd["xaxis.range[0]"]; x1 = rd["xaxis.range[1]"]; }
    else if (Array.isArray(rd["xaxis.range"])) { [x0, x1] = rd["xaxis.range"]; }
    else if (rd["xaxis.autorange"]) {
        let lo = null, hi = null;
        figs[0].data.forEach(t => (t.x || []).forEach(x => {
            if (lo === null || x < lo) lo = x;
            if (hi === null || x > hi) hi = x;
        }));
        x0 = lo; x1 = hi;
    } else { return none; }
    if (x0 == null || x1 == null) return none;

    const day = s => String(s).slice(0, 10);
    const same = f => {
        const r = f.layout && f.layout.xaxis && f.layout.xaxis.range;
        return r && day(r[0]) === day(x0) && day(r[1]) === day(x1);
    };
    if (figs.every(same)) return none;      // loop guard

    const a = ms(x0), b = ms(x1);
    const pad = (lo, hi) => {
        if (lo === null) return null;
        const p = Math.max((hi - lo) * 0.08, Math.abs(hi) * 0.005, (hi - lo) < 1 ? 0.5 : 0);
        return [lo - p, hi + p];
    };
    const out = figs.map((fig, i) => {
        const f = JSON.parse(JSON.stringify(fig));
        let lo = null, hi = null;
        f.data.forEach(t => {
            const xs = t.x || [];
            if (NORM[i] && t.customdata) {
                let i0 = xs.findIndex(x => ms(x) >= a);
                if (i0 < 0) i0 = xs.length - 1;
                const base = t.customdata[i0];
                if (base) t.y = t.customdata.map(c => (c / base - 1) * 100);
            }
            xs.forEach((x, j) => {
                const m = ms(x), y = t.y[j];
                if (m >= a && m <= b && y != null) {
                    if (lo === null || y < lo) lo = y;
                    if (hi === null || y > hi) hi = y;
                }
            });
        });
        f.layout.xaxis = Object.assign({}, f.layout.xaxis, {range: [x0, x1], autorange: false});
        const yr = pad(lo, hi);
        if (yr) f.layout.yaxis = Object.assign({}, f.layout.yaxis, {range: yr, autorange: false});
        return f;
    });
    out.push([x0, x1]);
    return out;
}
"""


def _register_rescale(graph_ids, norm_flags, store_id):
    js = (_RESCALE_JS.replace("__IDS__", json.dumps(graph_ids))
                     .replace("__NORM__", json.dumps(norm_flags)))
    app.clientside_callback(
        js,
        *[Output(g, "figure", allow_duplicate=True) for g in graph_ids],
        Output(store_id, "data"),
        *[Input(g, "relayoutData") for g in graph_ids],
        *[State(g, "figure") for g in graph_ids],
        prevent_initial_call=True,
    )


_register_rescale(["graph-markets-chart"], [True], "store-mkt-xrange")

# Browser-side card highlighting: toggling a selection only updates className/style
# on the existing cards instead of re-sending and re-rendering every card.
_SELECT_JS = """
function(selected, _children, ids) {
    const C = __COLORS__, sel = selected || [];
    const idx = (ids || []).map(i => sel.indexOf(i.ticker));
    return [idx.map(k => k >= 0 ? "qcard is-selected" : "qcard"),
            idx.map(k => k >= 0 ? {"--sel-color": C[k % C.length]} : {})];
}
"""


def _register_card_select(card_type, store_id, container_id):
    app.clientside_callback(
        _SELECT_JS.replace("__COLORS__", json.dumps(CHART_COLORS)),
        Output({"type": card_type, "ticker": ALL}, "className"),
        Output({"type": card_type, "ticker": ALL}, "style"),
        Input(store_id, "data"),
        Input(container_id, "children"),
        State({"type": card_type, "ticker": ALL}, "id"),
    )


for _t, _s, _c in (("bubble", "store-selected", "div-bubbles"),
                   ("sector-bubble", "store-sector-selected", "div-sector-bubbles"),
                   ("news-bubble", "store-news-selected", "div-news-bubbles"),
                   ("an-bubble", "store-an-selected", "div-an-bubbles"),
                   ("theme-bubble", "store-theme-selected", "div-theme-bubbles")):
    _register_card_select(_t, _s, _c)

# compare panels show a compact hint instead of two blank charts until something is picked
for _p, _s in (("", "store-selected"), ("sector-", "store-sector-selected"),
               ("news-", "store-news-selected"), ("an-", "store-an-selected"),
               ("theme-", "store-theme-selected")):
    app.clientside_callback(
        "function(sel) { return (sel && sel.length) ? 'explore-side has-sel' : 'explore-side'; }",
        Output(f"cmp-{_p}side", "className"),
        Input(_s, "data"),
    )
_register_rescale(["graph-normalized", "graph-price"], [True, False], "store-scr-xrange")
_register_rescale(["graph-filter-normalized", "graph-filter-price"], [True, False], "store-flt-xrange")
_register_rescale(["graph-sector-normalized", "graph-sector-price"], [True, False], "store-sec-xrange")
_register_rescale(["graph-news-normalized", "graph-news-price"], [True, False], "store-news-xrange")
_register_rescale(["graph-an-normalized", "graph-an-price"], [True, False], "store-an-xrange")
_register_rescale(["graph-themes-chart"], [True], "store-themechart-xrange")
_register_rescale(["graph-dive-price"], [False], "store-dive-xrange")
_register_rescale(["graph-theme-normalized", "graph-theme-price"], [True, False], "store-theme-xrange")

# ── MARKETS CALLBACKS ─────────────────────────────────────────────────────────
def _index_card(idx, info):
    sym = idx["symbol"]
    p1d, p1w, p1m = info.get("pct1d"), info.get("pct1w"), info.get("pct1m")
    chg = info.get("chg")
    src = _spark_src(info.get("spark"), 220, 44, stretch=True)
    return html.Div(_kids(
        html.Div(idx["name"], className="idx-name"),
        html.Div(_fmt_idx(info.get("price"), sym), className="idx-price"),
        html.Div([html.Span(f"{chg:+,.2f}" if _ok(chg) else "—", className=_tone(chg)),
                  _chip(p1d)], className="idx-chg"),
        html.Img(src=src, className="idx-spark") if src else html.Div(style={"height": "60px"}),
        html.Div([html.Span(["1W", html.B(_pct(p1w), className=_tone(p1w))]),
                  html.Span(["1M", html.B(_pct(p1m), className=_tone(p1m))])],
                 className="idx-foot"),
    ), className="idx-card")


@app.callback(
    Output("div-market-indices",  "children"),
    Output("graph-markets-chart", "figure"),
    Output("store-market-data",   "data"),
    Output("markets-status",      "children"),
    Output("div-ticker-strip",    "children"),
    Output("div-movers",          "children"),
    Output("div-market-state",    "children"),
    Input("interval-markets",     "n_intervals"),
    Input("btn-markets-refresh",  "n_clicks"),
    State("store-mkt-xrange",     "data"),
)
def load_market_data(_ni, _nr, xrange):
    with ThreadPoolExecutor(max_workers=5) as pool:
        movers_f = {k: pool.submit(fetch_movers, k)
                    for k in ("day_gainers", "day_losers", "most_actives")}
        state_f = pool.submit(_yahoo.get_quotes, ["^GSPC"])
        mdata, hist_df = fetch_market_snapshot()
        movers = {k: f.result() for k, f in movers_f.items()}
        spx_q = (state_f.result() or [{}])[0]
    movers_ui = [
        html.Div([html.Div(title, className="movers-title")] + [
            html.Div([
                html.Div([html.Span(m["Ticker"], className="mover-sym"),
                          html.Span(m["Company"], className="mover-name")], className="mover-id"),
                html.Span(_price(m["Price"]), className="mover-price"),
                _chip(m["1D %"]),
            ], id={"type": "mkt-stock", "ticker": m["Ticker"]}, n_clicks=0, tabIndex="0", role="button",
               title=f"Open {m['Ticker']} in Deep Dive",
               className="mover-row is-clickable") for m in movers.get(key, [])
        ] + ([] if movers.get(key) else [_empty("Unavailable")]))
        for key, title in (("day_gainers", "Top gainers"), ("day_losers", "Top losers"),
                           ("most_actives", "Most active"))
    ]
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    cards = [_index_card(x, mdata.get(x["symbol"], {})) for x in MARKET_INDICES]

    names  = {x["symbol"]: x["name"] for x in MARKET_INDICES}
    series = {s: _clean_series(hist_df[s]) for s in CHART_INDICES
              if not hist_df.empty and s in hist_df.columns}
    chart, _ = _compare_figs(series, CHART_INDICES, xrange, default_months=3,
                             with_price=False, names=names)

    strip = []
    for x in MARKET_INDICES:
        info = mdata.get(x["symbol"], {})
        strip.append(html.Div([
            html.Span(x["name"], className="strip-name"),
            html.Span(_fmt_idx(info.get("price"), x["symbol"]), className="strip-val"),
            html.Span(_pct(info.get("pct1d")), className=_cx("strip-chg", _tone(info.get("pct1d")))),
        ], className="strip-item"))
    # two identical sets side by side; CSS slides the track by one set's width and loops
    strip = html.Div([html.Div(strip, className="strip-set"),
                      html.Div(strip, className="strip-set", **{"aria-hidden": "true"})],
                     className="strip-track")
    return cards, chart, mdata, f"Updated {ts}", strip, movers_ui, _market_state(spx_q)


# Yahoo's marketState knows about holidays and half days, unlike a clock-based guess
MARKET_STATES = {
    "REGULAR": ("Market open", "open"), "PRE": ("Pre-market", "ext"), "PREPRE": ("Pre-market", "ext"),
    "POST": ("After hours", "ext"), "POSTPOST": ("After hours", "ext"), "CLOSED": ("Market closed", "closed"),
}


def _market_state(q: dict):
    label, tone = MARKET_STATES.get((q or {}).get("marketState") or "", (None, None))
    if not label:
        return None
    return [html.Span(className=f"mkt-dot mkt-{tone}"), label]


@app.callback(
    Output("graph-sector-bars", "figure"),
    Input("store-market-data",  "data"),
    Input("seg-sector-period",  "value"),
)
def update_sector_bars(mdata, key):
    if not mdata:
        return _empty_fig("Loading…")
    return _sector_bars_fig(mdata, key or "pct1d")

# ── SCREENER CALLBACKS ────────────────────────────────────────────────────────

@app.callback(
    Output("store-data",     "data"),
    Output("store-selected", "data", allow_duplicate=True),
    Output("status-bar",     "children"),
    Input("btn-run",         "n_clicks"),
    Input("main-tabs",       "value"),
    Input("input-tickers",   "n_submit"),
    Input("store-scr-run",   "data"),
    State("input-tickers",   "value"),
    State("store-data",      "data"),
    prevent_initial_call=True,
)
def run_screener(_, tab, _submit, _loaded, ticker_input, current):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    # auto-load the watchlist the first time the tab is opened
    if trigger.startswith("main-tabs") and (tab != "tab-screener" or current):
        return no_update, no_update, no_update
    tickers = _parse_tickers(ticker_input) or load_tickers()
    rows = fetch_fundamentals(tickers)
    if not rows:
        return no_update, no_update, html.Span("No data retrieved", className="status-warn")
    df = pd.DataFrame(rows)
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    return df.to_json(orient="records"), [], f"{len(rows)} stocks · updated {ts}"


@app.callback(
    Output("store-watchlists",  "data"),
    Output("list-status",       "children"),
    Output("input-tickers",     "value"),
    Output("store-scr-run",     "data"),
    Input("btn-save-list",      "n_clicks"),
    Input("btn-delete-list",    "n_clicks"),
    Input("dd-watchlist",       "value"),
    Input("input-list-name",    "n_submit"),
    State("input-list-name",    "value"),
    State("input-tickers",      "value"),
    State("store-watchlists",   "data"),
    prevent_initial_call=True,
)
def manage_watchlists(_, __, sel, _name_submit, name, ticker_input, lists):
    ctx = callback_context
    nothing = (no_update,) * 4
    if not ctx.triggered:
        return nothing
    trigger = ctx.triggered[0]["prop_id"]
    lists = lists or {}
    warn = lambda m: html.Span(m, className="status-warn")
    if "btn-save-list" in trigger or "input-list-name" in trigger:
        n = (name or "").strip()
        if not n:
            return no_update, warn("Enter a list name to save"), no_update, no_update
        tickers = _parse_tickers(ticker_input)
        if not tickers:
            return no_update, warn("Add some tickers first"), no_update, no_update
        lists[n] = tickers
        save_watchlists(lists)
        return lists, f"Saved “{n}” ({len(tickers)} tickers)", no_update, no_update
    if "btn-delete-list" in trigger:
        if not sel or sel == "__default__":
            return no_update, warn("Select a saved list to delete"), no_update, no_update
        lists.pop(sel, None)
        save_watchlists(lists)
        return lists, f"Deleted “{sel}”", no_update, no_update
    if "dd-watchlist" in trigger:
        # a cleared dropdown (user cleared it, or its list was just deleted) loads nothing
        if not sel:
            return nothing
        # loading a list also runs the screener on it
        if sel == "__default__":
            return no_update, "Loaded tickers.txt", " ".join(load_tickers()), time.time()
        return no_update, f"Loaded “{sel}”", " ".join(lists.get(sel, [])), time.time()
    return nothing


@app.callback(
    Output("dd-watchlist", "options"),
    Input("store-watchlists", "data"),
)
def watchlist_dropdown(lists):
    return watchlist_options(lists or {})


@app.callback(
    Output("store-selected", "data"),
    Input("btn-clear",  "n_clicks"),
    Input({"type": "bubble", "ticker": ALL}, "n_clicks"),
    Input("graph-treemap", "clickData"),
    State("store-selected", "data"),
    prevent_initial_call=True,
)
def update_selection(_, _b, treemap_click, selected):
    ctx = callback_context
    if ctx.triggered and ctx.triggered[0]["prop_id"].startswith("graph-treemap"):
        pts = (treemap_click or {}).get("points", [])
        # sector tiles have an empty parent; only leaf (ticker) tiles toggle selection
        if pts and pts[0].get("parent"):
            label = pts[0].get("label", "")
            selected = list(selected or [])
            return [t for t in selected if t != label] if label in selected else selected + [label]
        return no_update
    return _toggle_from_click(selected, "btn-clear")


@app.callback(
    Output("div-bubbles", "children"),
    Input("store-data",     "data"),
    Input("dd-period",      "value"),
    State("store-selected", "data"),
)
def update_bubbles(store_json, period, selected):
    if not store_json:
        return [_empty("Press “Run screener” to load your watchlist")]
    df  = pd.read_json(io.StringIO(store_json), orient="records")
    sel = selected or []
    cards = []
    for rec in df.to_dict("records"):
        t = rec["Ticker"]
        pp = rec.get(f"{period} %")
        stats = [] if period == "1D" else [(period, _pct(pp), _tone(pp))]
        stats.append(("Cap", _large(rec.get("Market Cap")), ""))
        cards.append(_quote_card(
            t, "bubble", _sel_color(t, sel), company=rec.get("Company", ""),
            price=rec.get("Price"), change=rec.get("1D %"), spark=rec.get("Spark"),
            earnings=rec.get("Earnings"),
            stats=stats, extra=_rating_block({"recKey": rec.get("recKey"),
                                              "target": rec.get("Target"),
                                              "upside": rec.get("Upside %")}),
        ))
    return cards


@app.callback(
    Output("graph-normalized", "figure"),
    Output("graph-price",      "figure"),
    Output("div-snapshot", "children"),
    Input("store-selected",    "data"),
    State("store-scr-xrange",  "data"),
    prevent_initial_call=True,
)
def update_charts(selected, xrange):
    return _compare_outputs(selected, xrange)


@app.callback(
    Output("graph-treemap", "figure"),
    Input("store-data",     "data"),
    Input("dd-period",      "value"),
)
def update_treemap(store_json, period):
    if not store_json:
        return _empty_fig("Run the screener to build the map")
    return _treemap_fig(pd.read_json(io.StringIO(store_json), orient="records"), period)


@app.callback(
    Output("div-metrics-table", "children"),
    Input("store-data", "data"),
)
def update_metrics_table(store_json):
    if not store_json:
        return _empty("No data yet")
    df = pd.read_json(io.StringIO(store_json), orient="records")
    return _make_table(df, SCREENER_COLS)

# ── FILTER CALLBACKS ──────────────────────────────────────────────────────────

@app.callback(
    Output("filter-tickers-wrap", "className"),
    Input("filter-universe", "value"),
)
def toggle_filter_universe(universe):
    return "hidden" if universe == "all" else ""


@app.callback(
    *[Output(f"f-{fid}-min", "value") for fid in FILTER_IDS],
    *[Output(f"f-{fid}-max", "value") for fid in FILTER_IDS],
    Output("f-sectors",            "value"),
    Output("filter-universe",      "value"),
    Output("filter-input-tickers", "value"),
    Output("dd-screen",            "value"),
    Output("store-filter-autorun", "data"),
    Input("btn-filter-reset", "n_clicks"),
    *[Input(f"btn-preset-{k}", "n_clicks") for k in FILTER_PRESETS],
    Input("dd-screen", "value"),
    State("store-screens", "data"),
    prevent_initial_call=True,
)
def apply_filter_preset(*args):
    trig = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    name, saved = args[-2:]
    universe = tickers = loaded = no_update
    mins, maxs, sectors = {}, {}, []
    run = True                       # a preset or saved screen runs straight away
    if trig.startswith("dd-screen"):
        rules = (saved or {}).get(name)
        if not rules:                # cleared, or its screen was just deleted
            return (no_update,) * (2 * len(FILTER_IDS) + 5)
        mins, maxs, sectors = rules["mins"], rules["maxs"], rules["sectors"]
        universe, tickers = rules["universe"], " ".join(rules["tickers"])
    else:
        loaded = None                # else Save would overwrite the loaded screen with this
        for k, (_name, preset) in FILTER_PRESETS.items():
            if trig.startswith(f"btn-preset-{k}."):
                mins = {f: lo for f, (lo, _hi) in preset.items()}
                maxs = {f: hi for f, (_lo, hi) in preset.items()}
        run = bool(mins)             # Reset only clears the boxes
    return (*[mins.get(f) for f in FILTER_IDS], *[maxs.get(f) for f in FILTER_IDS],
            sectors, universe, tickers, loaded, time.time() if run else no_update)


_RULE_STATES = [State("filter-universe", "value"), State("filter-input-tickers", "value"),
                State("f-sectors", "value"),
                *[State(f"f-{fid}-min", "value") for fid in FILTER_IDS],
                *[State(f"f-{fid}-max", "value") for fid in FILTER_IDS]]


def _rules_from_form(universe, ticker_input, sectors, *vals) -> dict:
    """The Filter tab's boxes (_RULE_STATES) as screen rules."""
    n = len(FILTER_IDS)
    mins, maxs = _clean_ranges(dict(zip(FILTER_IDS, vals[:n])), dict(zip(FILTER_IDS, vals[n:])))
    return screens.make_rules(universe, _parse_tickers(ticker_input), sectors, mins, maxs)


@app.callback(
    Output("store-screens", "data"),
    Output("screen-status", "children"),
    Input("btn-save-screen",   "n_clicks"),
    Input("btn-delete-screen", "n_clicks"),
    State("input-screen-name", "value"),
    State("dd-screen",         "value"),
    *_RULE_STATES,
    prevent_initial_call=True,
)
def manage_screens(_save, _delete, name, selected, *form):
    warn = lambda m: (no_update, html.Span(m, className="status-warn"))
    try:
        if ctx_triggered("btn-delete-screen"):
            if not selected:
                return warn("Load the screen that you want to delete")
            return screens.delete_screen(selected), f"Deleted “{selected}”"
        # no new name: save the changes to the loaded screen
        name = (name or "").strip() or selected
        if not name:
            return warn("Enter a name for the screen")
        rules = _rules_from_form(*form)
        if not screens.has_rules(rules):
            return warn("Set at least one filter first")
        saved = screens.save_screen(name, rules)
    except (OSError, ValueError) as e:
        print(f"Saved screens: {e}")
        return warn("Could not read or write screens.json. Check the file")
    # start this screen's history now, so the next session has something to compare with
    threading.Thread(target=_record_new_screen, args=(name, rules), daemon=True).start()
    return saved, f"Saved “{name}”. New matches will show in What Changed"


def ctx_triggered(component_id: str) -> bool:
    return any(t["prop_id"].startswith(component_id + ".") for t in callback_context.triggered)


@app.callback(
    Output("dd-screen", "options"),
    Input("store-screens", "data"),
)
def screen_dropdown(saved):
    return [{"label": n, "value": n} for n in sorted(saved or {}, key=str.lower)]


@app.callback(
    Output("filter-table",  "data"),
    Output("filter-table",  "columns"),
    Output("filter-table",  "selected_rows"),
    Output("filter-table",  "selected_row_ids"),
    Output("filter-status", "children"),
    Input("btn-filter-run", "n_clicks"),
    Input("store-filter-autorun", "data"),
    *_RULE_STATES,
    prevent_initial_call=True,
)
def run_filter(_, _auto, *form):
    rules = _rules_from_form(*form)
    ts   = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    warn = lambda m: ([], no_update, [], [], html.Span(m, className="status-warn"))
    res  = run_screen(rules)
    df   = res.df

    if df.empty and res.error:
        return warn(f"Yahoo refused the request (HTTP {res.error}) — it rate-limits "
                    "after heavy use; wait a few minutes and press Screen again")
    if df.empty and not res.complete:
        return warn("No data retrieved")
    if df.empty and not res.unknown:
        return warn("No stocks match these filters — loosen them and retry")
    if rules["universe"] == "all":
        cols = [c for c in ALL_US_COLS if c in df.columns]
        if screens.has_rules(rules):
            msg = f"{len(df):,} match{'es' if len(df) != 1 else ''} of {res.total:,} candidates"
        else:
            msg = f"The {len(df):,} largest of {res.total:,} stocks"
        if len(df) > FILTER_SHOW_MAX:
            msg += f" · margins and growth shown for the {FILTER_SHOW_MAX:,} largest"
    else:
        cols = [c for c in WATCH_FILTER_COLS if c in df.columns]
        msg = f"{len(df)} of {res.total} passed"
    n = len(set(rules["mins"]) | set(rules["maxs"])) + bool(rules["sectors"])
    msg += f" · {n} filter{'s' if n != 1 else ''} · {ts}"
    if res.ignored:
        msg += f" · not available here: {', '.join(res.ignored)}"
    # say what was not checked, so a short list never looks complete when it is not
    gaps = []
    if not res.complete:
        gaps.append("Yahoo returned only part of the list")
    if res.over_cap:
        gaps.append(f"{res.over_cap:,} smaller companies not checked, add a market cap or "
                    "volume filter to include them")
    if len(res.unknown) > res.over_cap:
        gaps.append(f"no data for {len(res.unknown) - res.over_cap:,} stocks")
    status = [msg] + ([html.Span(" · " + " · ".join(gaps), className="status-warn")] if gaps else [])
    return _table_rows(df, cols), _table_columns(cols) if cols else no_update, [], [], status


@app.callback(
    Output("filter-table", "selected_rows",    allow_duplicate=True),
    Output("filter-table", "selected_row_ids", allow_duplicate=True),
    Input("btn-filter-clear", "n_clicks"),
    prevent_initial_call=True,
)
def clear_filter_selection(_):
    return [], []


@app.callback(
    Output("graph-filter-normalized", "figure"),
    Output("graph-filter-price",      "figure"),
    Output("div-filter-snapshot",     "children"),
    Input("filter-table",     "selected_row_ids"),
    State("store-flt-xrange", "data"),
    prevent_initial_call=True,
)
def update_filter_charts(selected, xrange):
    if not selected:
        return _empty_fig("Select rows to compare"), _empty_fig("Tick a row to chart it"), []
    return _compare_outputs(selected, xrange)

@app.callback(
    Output("graph-filter-fin",     "figure"),
    Output("div-filter-fin-table", "children"),
    Input("filter-table",   "selected_row_ids"),
    Input("seg-fin-metric", "value"),
    Input("seg-fin-period", "value"),
    prevent_initial_call=True,
)
def update_filter_financials(selected, metric, period):
    sel = list(selected or [])[:FIN_MAX_COMPARE]
    if not sel:
        return (_empty_fig("Tick rows in the results to compare their financials"),
                _empty("Nothing selected yet"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        f_stmts = {t: pool.submit(fetch_statements, t) for t in sel}
        fund = {r["Ticker"]: r for r in fetch_fundamentals(sel)}
        stmts = {t: f.result() for t, f in f_stmts.items()}
    annual = (period or "a") == "a"
    return (_fin_compare_fig(stmts, sel, metric or "rev", annual),
            _fin_compare_table(fund, stmts, sel))

# ── SECTOR CALLBACKS ──────────────────────────────────────────────────────────

@app.callback(
    Output("store-sector-name", "data"),
    Output("store-sector-data", "data"),
    Output("store-sector-selected", "data", allow_duplicate=True),
    Output("sector-status",     "children"),
    Input({"type": "sector-btn", "sector": ALL}, "n_clicks"),
    Input("main-tabs", "value"),
    State("store-sector-data", "data"),
    prevent_initial_call=True,
)
def run_sector_screen(_clicks, tab, current):
    ctx = callback_context
    none = (no_update,) * 4
    if not ctx.triggered:
        return none
    trig = ctx.triggered[0]
    if trig["prop_id"].startswith("main-tabs"):
        # first visit: open the first sector rather than an empty page
        if tab != "tab-sectors" or current:
            return none
        sector = SECTORS[0][1]
    else:
        if not trig.get("value"):
            return none
        try:
            sector = json.loads(trig["prop_id"].rsplit(".", 1)[0]).get("sector", "")
        except Exception:
            return none
    if not sector:
        return no_update, no_update, no_update, no_update
    df = yahoo_screen([{"operator": "EQ", "operands": ["sector", sector]}], max_results=20)
    if df.empty:
        return sector, None, [], html.Span(f"No results for {sector} — try again",
                                           className="status-warn")
    hists = get_histories_1y(df["Ticker"].tolist())
    df["1M %"]  = [_pct_back(hists.get(t), 21) for t in df["Ticker"]]
    df["Spark"] = [[round(float(v), 4) for v in hists[t].iloc[-22:]] if t in hists else []
                   for t in df["Ticker"]]
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    return sector, df.to_json(orient="records"), [], f"Top {len(df)} by market cap · {ts}"


@app.callback(
    Output({"type": "sector-btn", "sector": ALL}, "className"),
    Output({"type": "sector-btn", "sector": ALL}, "children"),
    Input("store-sector-name", "data"),
    Input("store-market-data", "data"),
    State({"type": "sector-btn", "sector": ALL}, "id"),
)
def update_sector_pills(selected, mdata, ids):
    labels = {yahoo: label for label, yahoo, _ in SECTORS}
    classes, children = [], []
    for bid in ids:
        sec = bid["sector"]
        pct = ((mdata or {}).get(SECTOR_ETF.get(sec)) or {}).get("pct1d")
        classes.append(_cx("pill", "is-active" if sec == selected else ""))
        children.append([html.Span(labels.get(sec, sec)),
                         html.Span(_pct(pct) if _ok(pct) else "",
                                   className=_cx("pill-chg", _tone(pct)))])
    return classes, children


@app.callback(
    Output("store-sector-selected", "data"),
    Input("btn-sector-clear", "n_clicks"),
    Input({"type": "sector-bubble", "ticker": ALL}, "n_clicks"),
    State("store-sector-selected", "data"),
    prevent_initial_call=True,
)
def update_sector_selection(_, _b, selected):
    return _toggle_from_click(selected, "btn-sector-clear")


@app.callback(
    Output("div-sector-bubbles",       "children"),
    Output("div-sector-metrics-table", "children"),
    Input("store-sector-data",         "data"),
    State("store-sector-selected",     "data"),
)
def update_sector_display(store_json, selected):
    if not store_json:
        return [_empty("Pick a sector above")], _empty("No sector selected")
    df  = pd.read_json(io.StringIO(store_json), orient="records")
    sel = selected or []
    cards = []
    for rec in df.to_dict("records"):
        t = rec["Ticker"]
        m1 = rec.get("1M %")
        cards.append(_quote_card(
            t, "sector-bubble", _sel_color(t, sel), company=rec.get("Company", ""),
            price=rec.get("Price"), change=rec.get("1D %"), spark=rec.get("Spark"),
            earnings=rec.get("Earnings"),
            stats=[("1M", _pct(m1), _tone(m1)), ("Cap", _large(rec.get("Market Cap")), "")],
        ))
    return cards, _make_table(df, SECTOR_COLS)


@app.callback(
    Output("graph-sector-normalized", "figure"),
    Output("graph-sector-price",      "figure"),
    Output("div-sector-snapshot", "children"),
    Input("store-sector-selected",    "data"),
    State("store-sec-xrange",         "data"),
    prevent_initial_call=True,
)
def update_sector_charts(selected, xrange):
    return _compare_outputs(selected, xrange)

# ── NEWS CALLBACKS ────────────────────────────────────────────────────────────

@app.callback(
    Output("store-news-data", "data"),
    Output("news-status",     "children"),
    Output("store-news-selected", "data", allow_duplicate=True),
    Input("main-tabs",        "value"),
    Input("btn-news-refresh", "n_clicks"),
    Input("dd-news-hours",    "value"),
    State("store-news-data",  "data"),
    State("store-news-selected", "data"),
    prevent_initial_call=True,
)
def load_news(tab, _refresh, hours, current, selected):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and (tab != "tab-news" or current):
        return no_update, no_update, no_update
    force = trigger.startswith("btn-news-refresh")
    rows, n_articles = build_news_trending(int(hours or 48), force=force)
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    if not rows:
        return [], html.Span(f"No tickers found in {n_articles} articles", className="status-warn"), []
    # keep only selections that still have a card in the new window
    present = {r["Ticker"] for r in rows}
    sel = [t for t in (selected or []) if t in present]
    return (rows, f"{len(rows)} stocks from {n_articles:,} articles · {ts}",
            sel if sel != (selected or []) else no_update)


@app.callback(
    Output("store-news-selected", "data"),
    Input("btn-news-clear", "n_clicks"),
    Input({"type": "news-bubble", "ticker": ALL}, "n_clicks"),
    State("store-news-selected", "data"),
    prevent_initial_call=True,
)
def update_news_selection(_, _clicks, selected):
    return _toggle_from_click(selected, "btn-news-clear")


@app.callback(
    Output("div-news-bubbles", "children"),
    Input("store-news-data",     "data"),
    State("store-news-selected", "data"),
)
def update_news_bubbles(rows, selected):
    if rows is None:
        return [_empty("Loading news…")]
    if not rows:
        return [_empty("No trending stocks found", warn=True)]
    sel = selected or []
    cards = []
    for r in rows:
        n = r.get("Mentions", 0)
        heads = r.get("Headlines") or []
        cards.append(_quote_card(
            r["Ticker"], "news-bubble", _sel_color(r["Ticker"], sel),
            company=r.get("Company", ""), price=r.get("Price"), change=r.get("1D %"),
            spark=r.get("Spark"), badge="HOT" if r.get("Trending") else None,
            earnings=r.get("Earnings"),
            stats=[("1M", _pct(r.get("1M %")), _tone(r.get("1M %"))),
                   ("", f"{n} article{'s' if n != 1 else ''}", "")],
            note=heads[0]["title"] if heads else None,
        ))
    return cards


@app.callback(
    Output("graph-news-normalized", "figure"),
    Output("graph-news-price",      "figure"),
    Output("div-news-snapshot", "children"),
    Input("store-news-selected",    "data"),
    State("store-news-xrange",      "data"),
    prevent_initial_call=True,
)
def update_news_charts(selected, xrange):
    return _compare_outputs(selected, xrange)


@app.callback(
    Output("div-news-headlines", "children"),
    Input("store-news-data",     "data"),
    Input("store-news-selected", "data"),
)
def update_news_headlines(rows, selected):
    if not rows:
        return _empty("No headlines yet")
    sel  = set(selected or [])
    pool, seen = [], set()
    for r in rows:
        if sel and r["Ticker"] not in sel:
            continue
        for h in r["Headlines"]:
            if h["link"] not in seen:
                seen.add(h["link"])
                pool.append(h)
    pool.sort(key=lambda h: h["time"], reverse=True)
    return _headline_items(pool, sel)


# ── TOP NEWS CALLBACKS ────────────────────────────────────────────────────────

@app.callback(
    Output("store-top-data", "data"),
    Output("top-status",     "children"),
    Input("main-tabs",       "value"),
    Input("btn-top-refresh", "n_clicks"),
    Input("seg-top-hours",   "value"),
    State("store-top-data",  "data"),
    prevent_initial_call=True,
)
def load_top_news(tab, _refresh, hours, current):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and (tab != "tab-top-news" or current):
        return no_update, no_update
    data = build_top_news(int(hours or 48), force=trigger.startswith("btn-top-refresh"))
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    if not data["stories"]:
        return data, html.Span(f"No stories in the last {data['hours']}h", className="status-warn")
    return data, f"{len(data['stories'])} stories from {data['n_articles']:,} articles · {ts}"


TOP_SHOWN = 25          # stories listed before "Show more"


def _story_card(rank: int, s: dict, changes: dict):
    pubs = s["publishers"]
    pub_txt = ", ".join(pubs[:4]) + (f" +{len(pubs) - 4} more" if len(pubs) > 4 else "")
    tickers = [html.Span([html.Span(t, className="story-tk-sym"),
                          html.Span(_pct(changes.get(t), 1),
                                    className=f"story-tk-chg {_tone(round(changes[t], 1))}")
                          if _ok(changes.get(t)) else None], className="story-tk")
               for t in s["tickers"][:5]]
    related = None
    if s["related"]:
        related = html.Details([
            html.Summary(f"More coverage ({s['n'] - 1})"),
            html.Div(_headline_items([{**h, "tickers": []} for h in s["related"]]),
                     className="story-related"),
        ], className="story-more")
    return html.Div([
        html.Div(str(rank), className="story-rank"),
        html.Div(_kids(
            html.Div([
                html.Span(s["topic"], className="badge badge-blue"),
                html.Span(f"{s['n']} article{'s' if s['n'] != 1 else ''} · "
                          f"{len(pubs)} source{'s' if len(pubs) != 1 else ''} · "
                          f"{_time_ago(s['time'])}", className="story-meta"),
            ], className="story-top"),
            html.A(s["title"], href=s["link"], target="_blank", rel="noopener noreferrer",
                   className="story-title"),
            html.Div(pub_txt, className="story-pubs"),
            html.Div(tickers, className="story-tks") if tickers else None,
            related,
        ), className="story-body"),
    ], className="story")


@app.callback(
    Output("div-top-pulse",   "children"),
    Output("div-top-kpis",    "children"),
    Output("div-top-stories", "children"),
    Output("div-top-topics",  "children"),
    Output("div-top-tickers", "children"),
    Input("store-top-data",   "data"),
    Input("seg-top-topic",    "value"),
)
def render_top_news(data, topic):
    if data is None:
        loading = _empty("Loading news…")
        return [], [], [loading], loading, loading
    stories = data.get("stories") or []
    changes = data.get("changes") or {}

    pulse = [html.Div([
        html.Div(p["name"], className="pulse-name"),
        html.Div(_fmt_idx(p["price"], p["symbol"]) if p["symbol"] != "BTC-USD"
                 else _price(p["price"]), className="pulse-price"),
        _chip(p["change"]),
    ], className="pulse") for p in data.get("pulse") or []]

    topics = data.get("topics") or {}
    named = {k: v for k, v in topics.items() if k != "Other"}
    top_topic = max(named, key=named.get) if named else "—"
    tk = (data.get("tickers") or [None])[0]
    kpis = [
        _kpi("Articles scanned", f"{data.get('n_articles', 0):,}"),
        _kpi("Stories", f"{len(stories)}"),
        _kpi("Biggest topic", top_topic),
        _kpi("Most mentioned", tk["symbol"] if tk else "—", _tone(tk["change"]) if tk else ""),
    ]

    shown = [s for s in stories if topic in (None, "All") or s["topic"] == topic]
    cards = [_story_card(i + 1, s, changes) for i, s in enumerate(shown[:TOP_SHOWN])]
    if len(shown) > TOP_SHOWN:
        rest = shown[TOP_SHOWN:]
        cards.append(html.Details([
            html.Summary(f"Show {len(rest)} more stor{'ies' if len(rest) != 1 else 'y'}",
                         className="show-more"),
            html.Div([_story_card(TOP_SHOWN + i + 1, s, changes) for i, s in enumerate(rest)],
                     className="story-list"),
        ], className="story-rest"))
    if not cards:
        cards = [_empty(f"No {topic} stories in this window" if stories else "No stories found",
                        warn=not stories)]

    total = sum(topics.values()) or 1
    topic_rows = [html.Div([
        html.Div(name, className="bar-label"),
        html.Div(html.Div(className="bar-fill", style={"width": f"{n / total * 100:.0f}%"}),
                 className="bar-track"),
        html.Div(str(n), className="bar-val"),
    ], className=_cx("bar-row", "is-active" if name == topic else ""))
        for name, n in sorted(topics.items(), key=lambda kv: -kv[1])] or _empty("—")

    ticker_rows = [html.Div([
        html.Span(t["symbol"], className="mm-sym"),
        html.Span(t["name"], className="mm-name", title=t["name"]),
        html.Span(f"{t['mentions']}×", className="mm-count"),
        _chip(t["change"]),
    ], className="mm-row") for t in data.get("tickers") or []] or _empty("—")

    return pulse, kpis, cards, topic_rows, ticker_rows


# ── ANALYST CALLBACKS ─────────────────────────────────────────────────────────

def _kpi(label, value, tone=""):
    return html.Div([html.Div(label, className="kpi-label"),
                     html.Div(value, className=_cx("kpi-value", tone))], className="kpi")


@app.callback(
    Output("store-an-data", "data"),
    Output("an-status",     "children"),
    Output("div-an-kpis",   "children"),
    Input("main-tabs",      "value"),
    Input("btn-an-refresh", "n_clicks"),
    Input("seg-an-window",  "value"),
    Input("seg-an-sort",    "value"),
    State("store-an-data",  "data"),
    prevent_initial_call=True,
)
def load_analyst(tab, _refresh, window, sort, current):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and (tab != "tab-analyst" or current is not None):
        return no_update, no_update, no_update
    force   = trigger.startswith("btn-an-refresh")
    records = load_analyst_data(force=force)
    if not records:
        return [], html.Span("Couldn’t load analyst data — try Refresh", className="status-warn"), []
    if force:
        _ticker_news_cache.pop("__analyst__", None)
    heads = fetch_analyst_headlines()
    rows, tot = analyst_window(records, window or "1M", sort or "coverage", heads)

    hists = get_histories_1y([r["Ticker"] for r in rows])
    for r in rows:
        ser = hists.get(r["Ticker"])
        r["Spark"] = [round(float(v), 4) for v in ser.iloc[-22:]] if ser is not None else []
        r["1M %"]  = _pct_back(ser, 21)

    newest = max((h["t"] for rec in records for h in rec["history"]), default=0)
    as_of  = time.strftime("%I:%M %p", time.localtime(_analyst["ts"])).lstrip("0")
    status = (f"{len(records)} stocks tracked · Yahoo rating history through "
              f"{_fmt_date(newest)} · fetched {as_of}" if newest else "")
    kpis = [
        _kpi("Stocks with activity", f"{tot['stocks']:,}"),
        _kpi("Rating actions",       f"{tot['actions']:,}"),
        _kpi("Upgrades",             f"{tot['up']:,}",   "up"),
        _kpi("Downgrades",           f"{tot['down']:,}", "down"),
        _kpi("Initiations",          f"{tot['init']:,}"),
        _kpi("Analyst headlines",    f"{tot['heads']:,}"),
    ]
    return rows, status, kpis


@app.callback(
    Output("store-an-selected", "data"),
    Input("btn-an-clear", "n_clicks"),
    Input({"type": "an-bubble", "ticker": ALL}, "n_clicks"),
    State("store-an-selected", "data"),
    prevent_initial_call=True,
)
def update_an_selection(_, _clicks, selected):
    return _toggle_from_click(selected, "btn-an-clear")


@app.callback(
    Output("div-an-bubbles",   "children"),
    Input("store-an-data",     "data"),
    State("store-an-selected", "data"),
)
def update_an_bubbles(rows, selected):
    if rows is None:
        return [_empty("Loading analyst coverage…")]
    if not rows:
        return [_empty("No analyst activity in this window — try a longer one", warn=True)]
    sel = selected or []
    cards = []
    for r in rows:
        stats = [("", f"{r['n']} action{'s' if r['n'] != 1 else ''}", "")] if r["n"] else []
        if r["ups"] or r["downs"]:
            stats.append(("", f"▲{r['ups']} ▼{r['downs']}",
                          "up" if r["ups"] > r["downs"] else "down" if r["downs"] > r["ups"] else ""))
        if r["heads"]:
            stats.append(("", f"{r['heads']} news", ""))
        cards.append(_quote_card(
            r["Ticker"], "an-bubble", _sel_color(r["Ticker"], sel),
            company=r.get("Company", ""), price=r.get("Price"), change=r.get("1D %"),
            spark=r.get("Spark"), stats=stats, extra=_rating_block(r), earnings=r.get("Earnings"),
            note=_action_note(r["actions"][0]) if r["actions"] else None,
        ))
    return cards


@app.callback(
    Output("graph-an-normalized", "figure"),
    Output("graph-an-price",      "figure"),
    Output("div-an-snapshot", "children"),
    Input("store-an-selected",    "data"),
    State("store-an-xrange",      "data"),
    prevent_initial_call=True,
)
def update_an_charts(selected, xrange):
    return _compare_outputs(selected, xrange)


@app.callback(
    Output("div-an-detail",     "children"),
    Output("an-detail-title",   "children"),
    Input("store-an-selected",  "data"),
    Input("seg-an-detail",      "value"),
    Input("store-an-data",      "data"),
)
def update_an_detail(selected, mode, rows):
    sel = selected or []
    if mode == "actions":
        by = {r["Ticker"]: r for r in rows or []}
        tickers = [t for t in sel if t in by] or list(by)
        acts = sorted(({**a, "ticker": t} for t in tickers for a in by[t]["actions"]),
                      key=lambda a: a["t"], reverse=True)
        title = "Analyst actions" + (f" · {', '.join(sel)}" if sel else " · latest")
        return _action_items(acts, show_ticker=len(tickers) > 1), title
    if sel:
        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(fetch_ticker_news, sel))
        seen, arts = set(), []
        for b in batches:
            for h in b:
                if h["link"] not in seen:
                    seen.add(h["link"])
                    arts.append(h)
        arts.sort(key=lambda h: h["time"], reverse=True)
        return _headline_items(arts, sel), f"Headlines · {', '.join(sel)}"
    return _headline_items(fetch_analyst_headlines()), "Analyst headlines"


# ── WHAT CHANGED CALLBACKS ────────────────────────────────────────────────────

@app.callback(
    Output("store-changes",  "data"),
    Output("changes-status", "children"),
    Input("main-tabs",           "value"),
    Input("btn-changes-refresh", "n_clicks"),
    Input("seg-chg-window",      "value"),
    prevent_initial_call=True,
)
def load_changes(tab, _refresh, window):
    # reloads on every visit: this page is about what is new
    if tab != "tab-changes":
        return no_update, no_update
    err = None
    try:
        if ctx_triggered("btn-changes-refresh"):
            for t in followed_tickers():
                _change_analyst.pop(t, None)
            err = capture_history(force=True)
        data = build_changes(window or "1D")
    except (OSError, ValueError) as e:
        print(f"What Changed: {e}")
        return no_update, html.Span("Could not read the saved data. See the terminal",
                                    className="status-warn")
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    msg = [f"{data['loaded']} stocks followed · updated {ts}"]
    gaps = [err] if err else []
    if data["loaded"] < data["n"]:
        gaps.append(f"no quote for {data['n'] - data['loaded']}")
    if data["no_analyst"]:
        gaps.append(f"no analyst data for {data['no_analyst']}")
    if gaps:
        msg.append(html.Span(" · " + " · ".join(gaps), className="status-warn"))
    return data, msg


def _day_label(day: str) -> str:
    d = pd.Timestamp(day)
    return f"{d:%b} {d.day}"


def _change_row(src, ticker, company, middle=None, right=None):
    """Clickable stock row. `src` keeps ids unique when a stock is in several lists."""
    return html.Div([
        html.Div([html.Span(ticker, className="mover-sym"),
                  html.Span(company or "", className="mover-name")], className="mover-id"),
        html.Span(middle, className="mover-price"),
        right if right is not None else html.Span(),
    ], id={"type": "chg-stock", "src": src, "ticker": ticker}, n_clicks=0, tabIndex="0",
       role="button", title=f"Open {ticker} in Deep Dive", className="mover-row is-clickable")


CHG_SHOWN = 12         # rows per list before "Show more"


def _capped(rows: list) -> list:
    if len(rows) <= CHG_SHOWN:
        return rows
    return rows[:CHG_SHOWN] + [html.Details([
        html.Summary(f"Show {len(rows) - CHG_SHOWN} more", className="show-more"),
        html.Div(rows[CHG_SHOWN:])], className="story-rest")]


def _screen_block(s: dict):
    d = s["diff"]
    head = [html.Div(s["name"], className="chg-screen-name"), html.Div(s["rules"], className="chg-note")]
    if d is None:
        return html.Div(head + [html.Div("Not saved yet. The app runs it in the background; "
                                         "press Refresh to run it now.", className="chg-note")],
                        className="chg-screen")
    if d["base"] is None:
        return html.Div(head + [html.Div(f"{d['count']} matches on {_day_label(d['day'])}. "
                                         "Changes show from the next trading session.",
                                         className="chg-note")], className="chg-screen")
    head.append(html.Div(f"{d['count']} matches · {_day_label(d['base'])} to {_day_label(d['day'])}",
                         className="chg-note"))
    entered = [_change_row(f"in|{s['name']}", r["ticker"], r["company"], _price(r["price"]),
                           _chip(r["change"])) for r in d["entered"]]
    left = [_change_row(f"out|{s['name']}", r["ticker"], r["company"]) for r in d["left"]]
    body = []
    if entered:
        body += [html.Div(f"New ({len(entered)})", className="movers-title up"), *_capped(entered)]
    if left:
        body += [html.Div(f"No longer matching ({len(left)})", className="movers-title"), *_capped(left)]
    return html.Div(head + (body or [html.Div("No change", className="chg-note")]),
                    className="chg-screen")


@app.callback(
    Output("div-chg-kpis",     "children"),
    Output("div-chg-screens",  "children"),
    Output("div-chg-moves",    "children"),
    Output("div-chg-ratings",  "children"),
    Output("div-chg-earnings", "children"),
    Input("store-changes",     "data"),
    Input("seg-chg-move",      "value"),
)
def render_changes(data, min_move):
    if data is None:
        loading = _empty("Loading…")
        return [], loading, loading, loading, loading
    names, min_move = data["names"], min_move or 5

    scr = [_screen_block(s) for s in data["screens"]] or _empty(
        "No saved screens. Set filters in the Filter tab, then save them with a name.")
    n_new = sum(len(s["diff"]["entered"]) for s in data["screens"] if s["diff"])

    big = [m for m in data["moves"] if abs(m["change"]) >= min_move]
    moves = _capped([_change_row("move", m["ticker"], m["company"], _price(m["price"]),
                                 _chip(m["change"])) for m in big]) \
        or _empty(f"No moves of {min_move}% or more")

    cons = data["consensus"]
    ratings = []
    for c in cons["changes"]:
        bits = []
        if c["rec"]:
            bits.append(" → ".join(RATING_LABELS.get(r, r) for r in c["rec"]))
        if c["target"]:
            bits.append(f"{_price(c['target'][0])} → {_price(c['target'][1])}")
        ratings.append(_change_row("cons", c["ticker"], names.get(c["ticker"]), " · ".join(bits),
                                   _chip(c["target"][2]) if c["target"] else None))
    if ratings:
        ratings = [html.Div(f"Consensus since {_day_label(cons['base'])}", className="movers-title"),
                   *_capped(ratings)]
    elif not cons["base"]:
        ratings = [html.Div("Consensus changes show from the next trading session.",
                            className="chg-note")]
    acts = data["actions"]
    if acts:
        ratings += [html.Div("Analyst actions", className="movers-title chg-gap"),
                    *_action_items(acts, show_ticker=True)]
    stale = data.get("analyst_stale")
    if stale:
        ratings = [*ratings, html.Div(
            f"Yahoo's list of analyst actions ends on {_fmt_date(stale)} for your stocks. Newer "
            "upgrades and downgrades are missing here.", className="chg-note status-warn chg-gap")]
    ratings = ratings or _empty("No rating or target changes")
    count = lambda kind: "—" if stale else f"{sum(a['action'] == kind for a in acts):,}"

    earn = [_change_row("er", e["ticker"], e["company"], _fmt_date(e["ts"]),
                        html.Span("today" if e["days"] == 0 else f"{e['days']}d",
                                  className="badge badge-hot")) for e in data["earnings"]] \
        or _empty("No earnings reports soon")

    kpis = [
        _kpi("New screen matches", f"{n_new:,}", "up" if n_new else ""),
        _kpi("Big moves", f"{len(big):,}"),
        _kpi("Upgrades", count("up")),
        _kpi("Downgrades", count("down")),
        _kpi("Earnings soon", f"{len(data['earnings']):,}"),
    ]
    return kpis, scr, moves, ratings, earn


# ── THEME CALLBACKS ───────────────────────────────────────────────────────────

@app.callback(
    Output("store-themes",       "data"),
    Output("store-theme-stocks", "data"),
    Output("graph-themes-chart", "figure"),
    Output("theme-status",       "children"),
    Input("main-tabs",           "value"),
    Input("btn-theme-refresh",   "n_clicks"),
    State("store-themes",        "data"),
    State("store-themechart-xrange", "data"),
    prevent_initial_call=True,
)
def load_themes(tab, _r, current, xrange):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and (tab != "tab-themes" or current):
        return no_update, no_update, no_update, no_update
    themes, series, spx, spx_perf, stocks = build_themes()
    if not themes:
        return no_update, no_update, no_update, html.Span("Couldn’t load theme data",
                                                          className="status-warn")
    ids   = [t["id"] for t in themes]
    names = {t["id"]: t["name"] for t in themes}
    chart, _ = _compare_figs(series, ids, xrange, default_months=3, with_price=False,
                             names=names, bench=spx)
    # 8 series: legend below the plot so it doesn't collide with the range buttons
    chart.update_layout(legend=dict(orientation="h", x=0, xanchor="left", y=-0.14,
                                    yanchor="top"), margin=dict(l=4, r=4, t=40, b=64))
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    return ({"themes": themes, "spx": spx_perf}, stocks, chart,
            f"{len(stocks)} stocks in {len(themes)} baskets · {ts}")


def _theme_tile(t, window, spx, active):
    v, b = t.get(window), (spx or {}).get(window)
    rel = v - b if _ok(v) and _ok(b) else None
    src = _spark_src(t["spark"], 96, 30)
    return html.Div(
        id={"type": "theme-tile", "theme": t["id"]}, n_clicks=0, tabIndex="0", role="button",
        className=_cx("theme-tile", "is-selected" if active else ""),
        children=_kids(
            html.Div([html.Span(t["name"], className="theme-name"),
                      html.Img(src=src, className="qcard-spark") if src else None],
                     className="qcard-top"),
            html.Div(t["desc"], className="qcard-name"),
            html.Div([html.Span(_pct(v, 1), className=_cx("theme-ret", _tone(v))),
                      html.Span(f"{window} · {'+' if (rel or 0) >= 0 else ''}{rel:.1f} pts vs S&P"
                                if rel is not None else window, className="stat-k")],
                     className="theme-retrow"),
            html.Div(_kids(
                html.Span([html.Span("Best ", className="stat-k"), html.Span(t["best"], className="stat-v up")])
                if t.get("best") else None,
                html.Span([html.Span("Worst ", className="stat-k"), html.Span(t["worst"], className="stat-v down")])
                if t.get("worst") else None,
                html.Span("★ " + " ".join(t["mine"]), className="badge badge-blue qcard-badges")
                if t.get("mine") else None,
            ), className="qcard-stats"),
        ),
    )


@app.callback(
    Output("div-theme-tiles",  "children"),
    Input("store-themes",      "data"),
    Input("seg-theme-window",  "value"),
    Input("store-theme-name",  "data"),
)
def update_theme_tiles(data, window, active):
    if not data:
        return no_update
    window = window or "1M"
    themes = sorted(data["themes"], key=lambda t: -(t.get(window) if _ok(t.get(window)) else -1e9))
    return [_theme_tile(t, window, data.get("spx"), t["id"] == active) for t in themes]


@app.callback(
    Output("store-theme-name",     "data"),
    Output("store-theme-selected", "data", allow_duplicate=True),
    Input({"type": "theme-tile", "theme": ALL}, "n_clicks"),
    State("store-theme-name", "data"),
    prevent_initial_call=True,
)
def pick_theme(_clicks, current):
    ctx = callback_context
    if not ctx.triggered or not ctx.triggered[0].get("value"):
        return no_update, no_update
    try:
        tid = json.loads(ctx.triggered[0]["prop_id"].rsplit(".", 1)[0]).get("theme")
    except Exception:
        return no_update, no_update
    if not tid or tid == current:
        return no_update, no_update
    return tid, []


@app.callback(
    Output("store-theme-selected", "data"),
    Input("btn-theme-clear", "n_clicks"),
    Input({"type": "theme-bubble", "ticker": ALL}, "n_clicks"),
    State("store-theme-selected", "data"),
    prevent_initial_call=True,
)
def update_theme_selection(_, _b, selected):
    return _toggle_from_click(selected, "btn-theme-clear")


@app.callback(
    Output("div-theme-bubbles",  "children"),
    Output("theme-members-head", "children"),
    Input("store-theme-stocks",  "data"),
    Input("store-theme-name",    "data"),
    State("store-theme-selected", "data"),
)
def update_theme_bubbles(stocks, tid, selected):
    theme = THEME_BY_ID.get(tid or "ai-compute")
    if not stocks or not theme:
        return [_empty("Loading…")], ""
    sel = selected or []
    cards = []
    for m in theme[3]:
        r = stocks.get(m)
        if not r:
            continue
        stats = [("1M", _pct(r.get("1M %")), _tone(r.get("1M %"))),
                 ("YTD", _pct(r.get("YTD %"), 0), _tone(r.get("YTD %")))]
        rating = None
        if r.get("Rating"):
            rating = html.Div(html.Div([
                html.Span(r["Rating"], className=_cx("rating-label",
                          "up" if "Buy" in r["Rating"] else "down" if "Sell" in r["Rating"] else "flat")),
                html.Span(f"{r['RatingMean']:.1f}/5" if _ok(r.get("RatingMean")) else "",
                          className="stat-k"),
                html.Span(_large(r.get("Market Cap")), className="rating-pt"),
            ], className="rating-line"), className="rating")
        cards.append(_quote_card(
            m, "theme-bubble", _sel_color(m, sel), company=r.get("Company", ""),
            price=r.get("Price"), change=r.get("1D %"), spark=r.get("Spark"),
            stats=stats, extra=rating, earnings=r.get("Earnings"),
        ))
    head = [html.Span(theme[1]), html.Span(f"  ·  {theme[2]}", className="section-sub")]
    return cards, head


@app.callback(
    Output("graph-theme-normalized", "figure"),
    Output("graph-theme-price",      "figure"),
    Output("div-theme-snapshot", "children"),
    Input("store-theme-selected",    "data"),
    State("store-theme-xrange",      "data"),
    prevent_initial_call=True,
)
def update_theme_charts(selected, xrange):
    return _compare_outputs(selected, xrange)


# ── DEEP DIVE CALLBACKS ──────────────────────────────────────────────────────
PICK_BADGE = {"themes": "badge-blue", "quality": "badge-green", "attention": "badge-hot"}


@app.callback(
    Output("store-picks",  "data"),
    Output("picks-status", "children"),
    Output("picks-sub",    "children"),
    Output("store-dive-ticker", "data", allow_duplicate=True),
    Input("main-tabs",       "value"),
    Input("btn-picks-regen", "n_clicks"),
    State("store-picks",       "data"),
    State("store-dive-ticker", "data"),
    State("store-dive-request", "data"),
    prevent_initial_call=True,
)
def load_picks(tab, _regen, current, dive_ticker, pending):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and (tab != "tab-deep" or current):
        return no_update, no_update, no_update, no_update
    entry = build_weekly_picks(force=trigger.startswith("btn-picks-regen"))
    picks = entry.get("picks", [])
    if not picks:
        return no_update, html.Span("Couldn’t build picks — try Regenerate", className="status-warn"), "", no_update
    monday = pd.Timestamp.now().normalize() - pd.Timedelta(days=pd.Timestamp.now().weekday())
    counts = {b: sum(p["bucket"] == b for p in picks) for b, *_ in PICK_BUCKETS}
    sub = (f"Week of {monday.strftime('%b %d').replace(' 0', ' ')} · "
           f"{counts['themes']} from your themes, {counts['quality']} quality growth, "
           f"{counts['attention']} rising attention · new list every Monday, "
           f"no repeats for {PICK_COOLDOWN} weeks")
    # first visit with nothing chosen: open the top pick (unless a link/search asked for one)
    first = no_update if dive_ticker or (pending or {}).get("ticker") else picks[0]["ticker"]
    return entry, f"{len(picks)} picks", sub, first


@app.callback(
    Output("div-picks", "children"),
    Input("store-picks",       "data"),
    Input("store-dive-ticker", "data"),
)
def render_picks(entry, active):
    if not entry:
        return no_update
    return [html.Div(
        id={"type": "pick-card", "ticker": p["ticker"]}, n_clicks=0, tabIndex="0", role="button",
        className=_cx("pick-card", "is-selected" if p["ticker"] == active else ""),
        children=[
            html.Div([html.Span(p["ticker"], className="qcard-sym"),
                      html.Span(p["label"], className=_cx("badge", PICK_BADGE.get(p["bucket"], "")))],
                     className="qcard-top"),
            html.Div(p.get("company", ""), className="qcard-name"),
            html.Div(p.get("reason", ""), className="pick-reason"),
        ]) for p in entry.get("picks", [])]


def _quote_exists(sym: str) -> bool:
    q = _yahoo.get_quotes([sym]) if sym else []
    return bool(q) and q[0].get("regularMarketPrice") is not None


@app.callback(
    Output("store-dive-ticker", "data"),
    Output("dive-status", "children", allow_duplicate=True),
    Output("dive-input", "value"),
    Input({"type": "pick-card", "ticker": ALL}, "n_clicks"),
    Input("btn-dive-go", "n_clicks"),
    Input("dive-input",  "n_submit"),
    State("dive-input",  "value"),
    prevent_initial_call=True,
)
def choose_dive_ticker(_cards, _go, _submit, typed):
    ctx = callback_context
    if not ctx.triggered:
        return no_update, no_update, no_update
    trig = ctx.triggered[0]
    if trig["prop_id"].startswith(("btn-dive-go", "dive-input")):
        t = (_parse_tickers(typed) or [None])[0]
        if not t:
            return no_update, no_update, no_update
        # check before storing: the ticker is remembered across visits
        if not _quote_exists(t):
            return no_update, html.Span(f"No quote found for “{t}”", className="status-warn"), no_update
        return t, no_update, ""
    if not trig.get("value"):
        return no_update, no_update, no_update
    try:
        return (json.loads(trig["prop_id"].rsplit(".", 1)[0]).get("ticker") or no_update,
                no_update, no_update)
    except Exception:
        return no_update, no_update, no_update


@app.callback(
    Output("store-dive-data", "data"),
    Output("dive-status",     "children"),
    Input("store-dive-ticker", "data"),
    Input("main-tabs",         "value"),
    State("store-dive-data",   "data"),
    prevent_initial_call=True,
)
def load_dive(ticker, tab, current):
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if trigger.startswith("main-tabs") and tab != "tab-deep":
        return no_update, no_update
    if not ticker or (current and current.get("ticker") == ticker):
        return no_update, no_update
    data = build_deep_dive(ticker)
    if not data:
        return no_update, html.Span(f"No data found for {ticker}", className="status-warn")
    return data, f"{data['company']} · loaded {pd.Timestamp.now().strftime('%I:%M %p').lstrip('0')}"


@app.callback(
    Output("dive-wrap",     "className"),
    Output("dive-header",   "children"),
    Output("dive-about",    "children"),
    Output("dive-drivers",  "children"),
    Output("dive-history",  "children"),
    Output("dive-leaders",  "children"),
    Output("dive-filings",  "children"),
    Output("dive-snapshot", "children"),
    Output("graph-dive-price", "figure"),
    Output("graph-dive-eps",   "figure"),
    Input("store-dive-data",   "data"),
    State("store-picks",       "data"),
    State("store-dive-xrange", "data"),
)
def render_dive(d, picks, xrange):
    if not d:
        return "hidden", *([no_update] * 9)
    sym = d["ticker"]
    pick = next((p for p in (picks or {}).get("picks", []) if p["ticker"] == sym), None)
    theme = next((name for _i, name, _d, ms in THEMES if sym in ms), None)
    fx = d.get("fx") or {}
    tags = _kids(
        html.Span("★ In your watchlist", className="badge badge-blue") if sym in _my_tickers() else None,
        html.Span(f"Theme: {theme}", className="badge badge-blue") if theme else None,
        html.Span(f"This week’s pick — {pick['label']}", className="badge badge-hot") if pick else None,
        html.Span(f"Reports in {fx['currency']} · shown in USD at today’s rate", className="badge badge-flat",
                  title=f"1 {fx['currency']} = ${fx['rate']:.6g}" if fx.get("rate") else None)
        if fx.get("currency") else None,
    )
    meta = [x for x in (d.get("sector"), d.get("industry"), d.get("hq"),
                        f"{d['employees']:,} employees" if d.get("employees") else None) if x]
    header = html.Div([
        html.Div([
            html.Div([html.Span(sym, className="dive-sym"), html.Span(d["company"], className="dive-name")]),
            html.Div(_kids(*[html.Span(m) for m in meta],
                           html.A(d["website"].replace("https://", "").replace("http://", "").rstrip("/"),
                                  href=d["website"], target="_blank", rel="noopener noreferrer")
                           if d.get("website") else None), className="dive-meta"),
            html.Div(tags, className="dive-tags") if tags else None,
            html.Div(pick["reason"], className="pick-reason") if pick else None,
        ]),
        html.Div([html.Div(_price(d.get("price")), className="dive-price"), _chip(d.get("change")),
                  html.Div(_large(d.get("marketCap")) + " market cap", className="stat-k")],
                 className="dive-quote"),
    ], className="dive-header-inner")

    drivers = _drivers(d)
    drivers_ui = html.Ul([html.Li(text, className=f"drv drv-{tone}") for tone, text in drivers],
                         className="drivers") if drivers else _empty("Not enough reported data")

    hists = get_histories_1y([sym])
    price_fig = (_compare_figs(hists, [sym], xrange, default_months=12)[1] if sym in hists
                 else _empty_fig("No price history"))
    if sym in hists:    # narrow sidebar: legend below so it clears the range buttons
        price_fig.update_layout(legend=dict(orientation="h", x=0, xanchor="left", y=-0.2,
                                            yanchor="top"), margin=dict(l=4, r=4, t=40, b=46))
    return ("", header, html.P(d.get("summary") or "No description available."), drivers_ui,
            _history_block(d.get("wiki")),
            _leaders_block(d.get("officers"), d.get("ir"), d.get("website")),
            _filings_block(d.get("filings")), _snapshot(sym), price_fig, _eps_fig(d))


@app.callback(
    Output("graph-dive-fin",  "figure"),
    Output("dive-fin-table",  "children"),
    Output("graph-dive-cash", "figure"),
    Input("store-dive-data",  "data"),
    Input("seg-dive-period",  "value"),
)
def render_dive_fin(d, period):
    if not d:
        return no_update, no_update, no_update
    annual = period != "q"
    inc  = d.get("a_income") if annual else d.get("q_income")
    cash = d.get("a_cash") if annual else d.get("q_cash")
    return _fin_fig(inc, annual), _fin_table(inc, annual), _cash_fig(cash, annual)


# ── LEARN CALLBACKS ───────────────────────────────────────────────────────────

@app.callback(
    Output("store-learn-current", "data"),
    Input("main-tabs", "value"),
    Input({"type": "lesson-link", "id": ALL}, "n_clicks"),
    Input("btn-learn-next",     "n_clicks"),
    Input("btn-learn-surprise", "n_clicks"),
    State("store-learn-current",  "data"),
    State("store-learn-progress", "data"),
    prevent_initial_call=True,
)
def learn_nav(tab, _links, _next, _surprise, current, progress):
    ctx = callback_context
    if not ctx.triggered:
        return no_update
    trig = ctx.triggered[0]
    pid = trig["prop_id"]
    slot = _learn_slot()
    done = set((progress or {}).get("done", []))
    cur_id = (current or {}).get("id")
    if pid.startswith("main-tabs"):
        if tab != "tab-learn":
            return no_update
        # new rotation slot (or first visit) → today's scheduled lesson
        if not current or current.get("slot") != slot or cur_id not in LESSON_BY_ID:
            return {"id": scheduled_lesson(slot)["id"], "slot": slot, "how": "today"}
        return no_update
    ids = [l["id"] for l in LESSONS]
    if pid.startswith("btn-learn-next"):
        start = ids.index(cur_id) + 1 if cur_id in ids else 0
        order = ids[start:] + ids[:start]
        nxt = next((i for i in order if i not in done), order[0])
        return {"id": nxt, "slot": slot, "how": "next"}
    if pid.startswith("btn-learn-surprise"):
        import random
        pool = [i for i in ids if i not in done and i != cur_id] or [i for i in ids if i != cur_id]
        return {"id": random.choice(pool), "slot": slot, "how": "surprise"}
    if not trig.get("value"):
        return no_update
    try:
        lid = json.loads(pid.rsplit(".", 1)[0]).get("id")
    except Exception:
        return no_update
    return {"id": lid, "slot": slot, "how": "picked"} if lid in LESSON_BY_ID else no_update


@app.callback(
    Output("div-lesson",   "children"),
    Output("learn-status", "children"),
    Input("store-learn-current",  "data"),
    Input("store-learn-progress", "data"),
    State("main-tabs", "value"),
)
def render_lesson(current, progress, tab):
    if tab != "tab-learn" or not current or current.get("id") not in LESSON_BY_ID:
        return no_update, no_update
    lesson = LESSON_BY_ID[current["id"]]
    done = lesson["id"] in (progress or {}).get("done", [])
    score = (progress or {}).get("scores", {}).get(lesson["id"])
    days_left = LEARN_CADENCE_DAYS - pd.Timestamp.now().toordinal() % LEARN_CADENCE_DAYS
    status = (f"New lesson {'tomorrow' if days_left == 1 else f'in {days_left} days'} · "
              f"{len((progress or {}).get('done', []))}/{len(LESSONS)} completed")
    return _lesson_view(lesson, current.get("how"), done, score), status


@app.callback(
    Output("store-quiz", "data"),
    Input("store-learn-current", "data"),
    Input("btn-learn-review",    "n_clicks"),
    Input("main-tabs",           "value"),
    State("store-learn-progress", "data"),
    State("store-quiz",           "data"),
    prevent_initial_call=True,
)
def make_quiz(current, _review, tab, progress, quiz):
    trig = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    if tab != "tab-learn":
        return no_update
    if trig.startswith("btn-learn-review"):
        return build_quiz("review", None, (progress or {}).get("done", []), salt=str(time.time()))
    if not current or current.get("id") not in LESSON_BY_ID:
        return no_update
    if quiz and quiz.get("mode") == "lesson" and quiz.get("lesson") == current["id"] \
            and trig.startswith("main-tabs"):
        return no_update
    return build_quiz("lesson", current["id"], [], salt=f"{current['id']}-{current.get('slot')}")


@app.callback(
    Output("div-quiz",        "children"),
    Output("quiz-title",      "children"),
    Output("div-quiz-result", "children"),
    Input("store-quiz", "data"),
)
def render_quiz(quiz):
    if not quiz:
        return _empty("Open a lesson to get its quiz"), "Quiz yourself", ""
    items = []
    for i, q in enumerate(quiz["questions"]):
        lesson = LESSON_BY_ID.get(q.get("lesson"), {})
        items.append(html.Div(_kids(
            html.Div(_kids(
                html.Span(f"{i + 1}", className="quiz-num"),
                html.Span(q["q"], className="quiz-q"),
            ), className="quiz-head"),
            html.Div(lesson.get("title", ""), className="field-hint quiz-from")
            if quiz["mode"] == "review" else None,
            html.Span("LIVE DATA", className="badge badge-hot quiz-live") if q.get("live") else None,
            dcc.RadioItems(id={"type": "quiz-a", "i": i},
                           options=[{"label": o, "value": j} for j, o in enumerate(q["options"])],
                           value=None, className="quiz-opts"),
            html.Div(id={"type": "quiz-fb", "i": i}, className="quiz-fb"),
        ), className="quiz-item"))
    return items, quiz["title"], ""


@app.callback(
    Output({"type": "quiz-fb", "i": ALL}, "children"),
    Output("div-quiz-result", "children", allow_duplicate=True),
    Output("store-learn-progress", "data"),
    Input("btn-quiz-check", "n_clicks"),
    State({"type": "quiz-a", "i": ALL}, "value"),
    State("store-quiz", "data"),
    State("store-learn-progress", "data"),
    prevent_initial_call=True,
)
def check_quiz(_n, answers, quiz, progress):
    if not quiz or not answers:
        return [no_update] * len(answers or []), no_update, no_update
    qs = quiz["questions"]
    if any(a is None for a in answers):
        missing = [str(i + 1) for i, a in enumerate(answers) if a is None]
        return ([no_update] * len(answers),
                html.Span(f"Answer question{'s' if len(missing) > 1 else ''} {', '.join(missing)} first",
                          className="status-warn"), no_update)
    fb, correct = [], 0
    for q, a in zip(qs, answers):
        ok = a == q["answer"]
        correct += ok
        fb.append(html.Div([
            html.Span("✓ Correct. " if ok else f"✗ Answer: {q['options'][q['answer']]}. ",
                      className="up" if ok else "down"),
            html.Span(q["why"]),
        ]))
    n = len(qs)
    progress = dict(progress or {"done": [], "scores": {}, "reviews": []})
    progress.setdefault("done", []); progress.setdefault("scores", {}); progress.setdefault("reviews", [])
    passed = correct >= -(-3 * n // 4)        # ≥ 75%, rounded up
    if quiz["mode"] == "lesson":
        lid = quiz["lesson"]
        best = progress["scores"].get(lid)
        if not best or correct / n > best[0] / best[1]:
            progress["scores"][lid] = [correct, n]
        if passed and lid not in progress["done"]:
            progress["done"] = progress["done"] + [lid]
        msg = (f"{correct}/{n} — lesson complete ✓" if passed else
               f"{correct}/{n} — reread the lesson and try again (need {-(-3 * n // 4)} to complete it)")
    else:
        progress["reviews"] = (progress["reviews"] + [[int(time.time()), correct, n]])[-50:]
        msg = f"{correct}/{n} on this review" + (" — nice work ✓" if passed else " — keep at it")
    return fb, html.Span(msg, className="up" if passed else "amber"), progress


@app.callback(
    Output("div-learn-progress", "children"),
    Output("div-library",        "children"),
    Input("store-learn-progress", "data"),
    Input("store-learn-current",  "data"),
)
def render_learn_side(progress, current):
    progress = progress or {}
    done, scores, reviews = set(progress.get("done", [])), progress.get("scores", {}), progress.get("reviews", [])
    pct = len(done) / len(LESSONS) * 100
    attempts = [s for s in scores.values() if s and s[1]] + [[c, n] for _t, c, n in reviews if n]
    avg = sum(c / n for c, n in attempts) / len(attempts) * 100 if attempts else None
    prog = html.Div([
        html.Div([html.Span(f"{len(done)}", className="kpi-value"),
                  html.Span(f" of {len(LESSONS)} lessons completed", className="stat-k")]),
        html.Div(html.Div(style={"width": f"{pct:.0f}%"}, className="prog-fill"), className="prog-track"),
        html.Div(_kids(
            html.Span(f"Average quiz score {avg:.0f}%") if avg is not None else
            html.Span("Take a quiz to start tracking scores"),
            html.Span(f"{len(reviews)} review quiz{'zes' if len(reviews) != 1 else ''}") if reviews else None,
        ), className="prog-meta"),
    ])
    cur = (current or {}).get("id")
    lib = []
    for track in TRACKS:
        rows = []
        for l in [l for l in LESSONS if l["track"] == track]:
            s = scores.get(l["id"])
            rows.append(html.Div([
                html.Span("✓" if l["id"] in done else "○",
                          className=_cx("lib-mark", "up" if l["id"] in done else "")),
                html.Span(l["title"], className="lib-title"),
                html.Span(f"{s[0]}/{s[1]}" if s else f"{l['minutes']}m", className="lib-meta"),
            ], id={"type": "lesson-link", "id": l["id"]}, n_clicks=0, tabIndex="0", role="button",
                className=_cx("lib-row", "is-active" if l["id"] == cur else "")))
        lib.append(html.Div([html.Div(track, className="filter-group-title")] + rows,
                            className="lib-group"))
    return prog, lib


# ── MAP CALLBACKS ─────────────────────────────────────────────────────────────
@app.callback(
    Output("graph-map",  "figure"),
    Output("map-status", "children"),
    Output("map-legend", "children"),
    Output("map-foot",   "children"),
    Input("main-tabs",        "value"),
    Input("seg-map-universe", "value"),
    Input("seg-map-period",   "value"),
    Input("seg-map-size",     "value"),
    Input("btn-map-refresh",  "n_clicks"),
)
def update_map(tab, universe, period, size_by, _refresh):
    if tab != "tab-map":
        return no_update, no_update, no_update, no_update
    trigger = callback_context.triggered[0]["prop_id"] if callback_context.triggered else ""
    force = trigger.startswith("btn-map-refresh")
    universe, period = universe or "sp500", period or "1D"
    df = build_map_frame(universe, force=force)
    if df.empty:
        return (_empty_fig("No data — check your connection and press Refresh"),
                html.Span("No data", className="status-warn"), no_update, "")
    if period == "1H":
        if force:
            for s in df["Ticker"]:
                _h1_cache.pop(s, None)
        h1 = get_hour_changes(list(df["Ticker"]))
        df = df.assign(**{"1H %": df["Ticker"].map(h1)})
    highlight = set(_my_tickers()) if universe == "sp500" else set()
    fig = _map_fig(df, period, size_by or "cap", highlight)

    col = f"{period} %"
    pct = pd.to_numeric(df[col], errors="coerce")
    caps = pd.to_numeric(df["Market Cap"], errors="coerce")
    avg = _wavg(pct, caps)
    up, down = int((pct > 0).sum()), int((pct < 0).sum())
    ts = pd.Timestamp.now().strftime("%I:%M %p").lstrip("0")
    # (the universe — S&P 500 / Watchlist — is already shown by its toggle)
    status = [
        html.Span(_pct(avg), className=f"chip chip-{_tone(avg)}"),
        html.Span(MAP_LABEL[period], className="map-sum-muted"),
        html.Span([html.Span("▲ ", className="up"), f"{up}",
                   html.Span("   ▼ ", className="down"), f"{down}"], className="map-sum-count"),
        html.Span(f"{len(df)} stocks · {ts}", className="map-sum-muted"),
    ]
    foot = [
        html.Span(["Hover a stock for its 6-month chart · ", html.Kbd("Alt", className="foot-kbd"),
                   " turns it on or off"]),
        html.Span("Click it to open Deep Dive"),
        html.Span("Click a header to zoom in or out"),
        html.Span([html.Span(className="map-key-outline"), "In your watchlist"]) if highlight else None,
    ]
    if period == "1H":
        foot.append(html.Span("1H = last 60 minutes of trading"))
    return fig, status, _map_legend(period), _kids(*foot)


SEARCH_PLACEHOLDER = "Search any ticker…"


@app.callback(
    Output("main-tabs",          "value"),
    Output("store-dive-request", "data"),
    Output("global-search",      "value"),
    Output("global-search",      "placeholder"),
    Input("graph-map", "clickData"),
    Input({"type": "mkt-stock", "ticker": ALL}, "n_clicks"),
    Input({"type": "chg-stock", "src": ALL, "ticker": ALL}, "n_clicks"),
    Input("global-search", "n_submit"),
    State("global-search", "value"),
    prevent_initial_call=True,
)
def open_dive_from_click(map_click, _mover_clicks, _change_clicks, _search, typed):
    """Map tiles, Markets and What Changed rows and the global search open that company's Deep Dive."""
    ctx = callback_context
    none = (no_update,) * 4
    if not ctx.triggered:
        return none
    trig = ctx.triggered[0]
    if trig["prop_id"].startswith("graph-map"):
        pts = (map_click or {}).get("points") or []
        pid = str(pts[0].get("id", "")) if pts else ""
        if not pid.startswith("T|"):
            return none                      # sector/industry click just zooms
        ticker = pid[2:]
    elif trig["prop_id"].startswith("global-search"):
        ticker = (_parse_tickers(typed) or [None])[0]
        if not ticker:
            return none
        if not _quote_exists(ticker):
            return no_update, no_update, "", f"No quote for “{ticker}” — try another"
        return "tab-deep", {"ticker": ticker, "ts": time.time()}, "", SEARCH_PLACEHOLDER
    else:
        if not trig.get("value"):            # rows re-render with n_clicks=0
            return none
        try:
            ticker = json.loads(trig["prop_id"].rsplit(".", 1)[0]).get("ticker")
        except Exception:
            return none
    if not ticker:
        return none
    return "tab-deep", {"ticker": ticker, "ts": time.time()}, no_update, no_update


# store-dive-ticker lives in the Deep Dive tab and restores its last value from
# localStorage when that tab mounts, which would overwrite a ticker written while
# the tab was hidden. So the map leaves a request in a root-level store, and it is
# applied here once Deep Dive is showing (the response lands after the restore).
@app.callback(
    Output("store-dive-ticker",  "data", allow_duplicate=True),
    Output("store-dive-request", "data", allow_duplicate=True),
    Input("main-tabs",          "value"),
    Input("store-dive-request", "data"),
    prevent_initial_call=True,
)
def apply_dive_request(tab, req):
    if tab != "tab-deep" or not req or not req.get("ticker"):
        return no_update, no_update
    return req["ticker"], None


# ── URL routing: #map, #deep-dive/NVDA … ──────────────────────────────────────
# The hash mirrors the open tab (and the Deep Dive company), so refresh keeps your
# place, links can be shared, and the browser's back/forward buttons move between
# tabs. One callback owns both directions, which Dash allows for circular updates.
_ROUTE_JS = """
function(hash, tab, diveTicker, pending) {
    const NU = window.dash_clientside.no_update;
    const SLUG = __SLUGS__, TITLE = __TITLES__;
    const TAB = {};
    Object.keys(SLUG).forEach(k => { TAB[SLUG[k]] = k; });
    const trig = (window.dash_clientside.callback_context.triggered || []).map(t => t.prop_id);
    const parts = String(hash || "").replace(/^#\\/?/, "").split("/");
    // no hash (the bare address) means the first tab
    const want = parts[0] ? TAB[parts[0].toLowerCase()] : __HOME__;
    const wantTicker = decodeURIComponent(parts[1] || "").toUpperCase().replace(/[^A-Z0-9.\\-=^]/g, "");
    const setTitle = (t, sym) => {
        document.title = (TITLE[t] || "Screener") + (t === "tab-deep" && sym ? " · " + sym : "")
                         + (t ? " — Screener" : "");
    };
    const fromUrl = !trig.length || trig.some(p => p === "." || p.indexOf("url.") === 0);
    if (fromUrl) {
        // first load, or back/forward: the address decides the tab
        if (!want) { setTitle(tab, diveTicker); return [NU, NU, NU]; }
        const req = (want === "tab-deep" && wantTicker && wantTicker !== diveTicker)
            ? {ticker: wantTicker, ts: Date.now() / 1000} : NU;
        setTitle(want, wantTicker || diveTicker);
        return [NU, want !== tab ? want : NU, req];
    }
    // a company requested from elsewhere (link, map, search) hasn't been applied yet:
    // ignore the ticker Deep Dive restores from localStorage in the meantime
    if (tab === "tab-deep" && pending && pending.ticker && pending.ticker !== diveTicker) {
        return [NU, NU, NU];
    }
    // the app changed tab or company: write it to the address bar (a history entry)
    let h = "#" + (SLUG[tab] || "");
    if (tab === "tab-deep" && diveTicker) h += "/" + encodeURIComponent(diveTicker);
    setTitle(tab, diveTicker);
    return [h === hash ? NU : h, NU, NU];
}
"""
app.clientside_callback(
    _ROUTE_JS.replace("__SLUGS__", json.dumps({v: s for _l, v, s, _c in TABS}))
             .replace("__TITLES__", json.dumps({v: l for l, v, _s, _c in TABS}))
             .replace("__HOME__", json.dumps(TABS[0][1])),
    Output("url", "hash"),
    Output("main-tabs", "value", allow_duplicate=True),
    Output("store-dive-request", "data", allow_duplicate=True),
    Input("url", "hash"),
    Input("main-tabs", "value"),
    Input("store-dive-ticker", "data"),
    State("store-dive-request", "data"),
    prevent_initial_call="initial_duplicate",
)

# After an explicit pick (map tile, mover, search, pick card, "Dive in") bring the
# company into view; a plain visit to the tab keeps you at the top with the picks.
app.clientside_callback(
    """
    function(data) {
        const w = window.__wantDiveScroll || 0;
        if (!data || Date.now() - w > 20000) return window.dash_clientside.no_update;
        window.__wantDiveScroll = 0;
        setTimeout(() => {
            const el = document.getElementById("dive-header");
            if (el) el.scrollIntoView({behavior: "smooth", block: "start"});
        }, 80);
        return Date.now();
    }
    """,
    Output("store-dive-scroll", "data"),
    Input("dive-header", "children"),      # fires once the company is actually rendered
    prevent_initial_call=True,
)


def _warm_caches():
    try:
        build_map_frame("sp500")
        load_analyst_data()
        fetch_analyst_headlines()
        build_weekly_picks()          # no-op if this week's list already exists
    except Exception as e:
        print(f"Cache warm-up: {e}")
    history_loop()                    # keeps running in this background thread


if __name__ == "__main__":
    threading.Thread(target=_warm_caches, daemon=True).start()
    print(f"\n  Open on this machine : http://localhost:{PORT}")
    print(f"  Open on phone/other  : http://{LOCAL_IP}:{PORT}\n")
    app.run(debug=False, host="0.0.0.0", port=PORT)
