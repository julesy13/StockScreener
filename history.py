"""Daily history in SQLite (history.db): one row per followed stock and per screen match
for each US trading session. The "What Changed" page compares two of these sessions.

`day` is the date of the trading session ('2026-12-24'), not the date on the PC, so data
saved on a Sunday belongs to Friday's session.
"""
import os
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pandas as pd

DB_FILE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.db")
MARKET_TZ = "America/New_York"
KEEP_DAYS = 400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (day TEXT PRIMARY KEY, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots (
    day TEXT NOT NULL, ticker TEXT NOT NULL, price REAL, rec TEXT, target REAL,
    analysts REAL, earnings REAL, PRIMARY KEY (day, ticker));
CREATE TABLE IF NOT EXISTS screen_runs (
    day TEXT NOT NULL, screen TEXT NOT NULL, fp TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (day, screen, fp));
CREATE TABLE IF NOT EXISTS screen_matches (
    day TEXT NOT NULL, screen TEXT NOT NULL, fp TEXT NOT NULL, ticker TEXT NOT NULL,
    company TEXT, price REAL, change REAL, known INTEGER NOT NULL,
    PRIMARY KEY (day, screen, fp, ticker));
CREATE TABLE IF NOT EXISTS analyst_actions (
    ticker TEXT NOT NULL, t REAL NOT NULL, firm TEXT NOT NULL, action TEXT,
    grade_to TEXT, grade_from TEXT, pt REAL, pt_old REAL, PRIMARY KEY (ticker, t, firm));
"""


def _connect():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(_SCHEMA)
    return con


def _val(v):
    """SQLite value: NaN and other missing values become NULL."""
    return None if v is None or v != v else v


# ── When to save ──────────────────────────────────────────────────────────────
def session_day(epoch: float) -> str:
    """Trading session for a market timestamp (Yahoo's regularMarketTime)."""
    return pd.Timestamp(epoch, unit="s", tz="UTC").tz_convert(MARKET_TZ).strftime("%Y-%m-%d")


def at_market_time(day: str, hhmm: str) -> float:
    return pd.Timestamp(f"{day} {hhmm}", tz=MARKET_TZ).timestamp()


def last_capture():
    with closing(_connect()) as con:
        r = con.execute("SELECT day, ts FROM captures ORDER BY day DESC LIMIT 1").fetchone()
    return (r["day"], r["ts"]) if r else None


def needs_capture(last, day: str, now: float) -> bool:
    """Save once when a session starts, every 2 hours while it is open, and once after
    the close, so the stored values end up being the closing values."""
    if last is None or last[0] != day:
        return True
    settled = at_market_time(day, "16:20")
    if now >= settled:
        return last[1] < settled
    return now - last[1] > 2 * 3600


# ── Save ──────────────────────────────────────────────────────────────────────
def save_snapshot(day: str, ts: float, rows: list):
    """Save followed stocks. A value missing in a later save of the same session keeps
    the earlier one, so one failed Yahoo request does not erase data."""
    recs = [(day, r["Ticker"], _val(r.get("Price")),
             r.get("recKey") if r.get("recKey") not in (None, "none") else None,
             _val(r.get("Target")), _val(r.get("Analysts")), _val(r.get("Earnings")))
            for r in rows]
    with closing(_connect()) as con, con:
        con.executemany("""
            INSERT INTO snapshots (day, ticker, price, rec, target, analysts, earnings)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (day, ticker) DO UPDATE SET
                price    = COALESCE(excluded.price, price),
                rec      = COALESCE(excluded.rec, rec),
                target   = COALESCE(excluded.target, target),
                analysts = COALESCE(excluded.analysts, analysts),
                earnings = COALESCE(excluded.earnings, earnings)""", recs)
        con.execute("INSERT OR REPLACE INTO captures (day, ts) VALUES (?, ?)", (day, ts))
        cutoff = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
        for table in ("captures", "snapshots", "screen_runs", "screen_matches"):
            con.execute(f"DELETE FROM {table} WHERE day < ?", (cutoff,))


def save_screen_run(day: str, ts: float, screen: str, fp: str, matches: list, unknown=()):
    """Save the stocks that match a screen. `unknown` holds candidates that could not be
    checked (failed request): they must never show up as "new" or "left"."""
    recs = [(day, screen, fp, m["Ticker"], m.get("Company") or "", _val(m.get("Price")),
             _val(m.get("1D %")), 1) for m in matches]
    recs += [(day, screen, fp, t, "", None, None, 0) for t in unknown]
    with closing(_connect()) as con, con:
        con.execute("DELETE FROM screen_matches WHERE day = ? AND screen = ? AND fp = ?",
                    (day, screen, fp))
        con.executemany("INSERT OR IGNORE INTO screen_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?)", recs)
        con.execute("INSERT OR REPLACE INTO screen_runs VALUES (?, ?, ?, ?)", (day, screen, fp, ts))


def add_analyst_actions(records: list):
    """Collect dated analyst actions. Yahoo sometimes answers with an old copy that misses
    the newest ones, so each action is kept once it has been seen."""
    recs = [(r["Ticker"], h["t"], h.get("firm") or "", h.get("action"), h.get("to"), h.get("from"),
             _val(h.get("pt")), _val(h.get("ptOld"))) for r in records for h in r["history"]]
    with closing(_connect()) as con, con:
        con.executemany("INSERT OR REPLACE INTO analyst_actions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", recs)


def analyst_actions(tickers: list, since: float) -> list:
    """Collected actions from `since` on, in the same shape as the app's analyst records."""
    want = set(tickers)
    with closing(_connect()) as con:
        rows = con.execute("SELECT * FROM analyst_actions WHERE t >= ? ORDER BY t DESC", (since,))
        return [{"ticker": r["ticker"], "t": r["t"], "firm": r["firm"], "action": r["action"] or "",
                 "to": r["grade_to"] or "", "from": r["grade_from"] or "", "pt": r["pt"],
                 "ptOld": r["pt_old"]} for r in rows if r["ticker"] in want]


# ── Compare ───────────────────────────────────────────────────────────────────
def _pick_base(days: list, current: str, days_back: int):
    """Session to compare with: the newest one at least `days_back` days before `current`,
    or the oldest one saved when history is shorter than that."""
    older = sorted(d for d in days if d < current)
    if not older:
        return None
    target = (date.fromisoformat(current) - timedelta(days=days_back)).isoformat()
    return max((d for d in older if d <= target), default=older[0])


def screen_diff(screen: str, fp: str, days_back: int):
    """Stocks that entered and left a screen, or None if this version has never run.
    `base` is None on the first session, when there is nothing to compare with."""
    with closing(_connect()) as con:
        days = [r["day"] for r in con.execute(
            "SELECT day FROM screen_runs WHERE screen = ? AND fp = ?", (screen, fp))]
        if not days:
            return None
        current = max(days)
        base = _pick_base(days, current, days_back)

        def load(day):
            rows = [dict(r) for r in con.execute(
                "SELECT * FROM screen_matches WHERE day = ? AND screen = ? AND fp = ?",
                (day, screen, fp))]
            return ({r["ticker"]: r for r in rows if r["known"]},
                    {r["ticker"] for r in rows if not r["known"]})

        now, now_unknown = load(current)
        out = {"day": current, "base": base, "count": len(now), "entered": [], "left": []}
        if base:
            old, old_unknown = load(base)
            out["entered"] = [r for t, r in now.items() if t not in old and t not in old_unknown]
            out["left"]    = [r for t, r in old.items() if t not in now and t not in now_unknown]
    return out


def consensus_changes(tickers: list, days_back: int, min_target_pct: float = 1.0) -> dict:
    """Changes in consensus rating and mean price target between two saved sessions."""
    with closing(_connect()) as con:
        days = [r["day"] for r in con.execute("SELECT day FROM captures")]
        current = max(days, default=None)
        base = _pick_base(days, current, days_back) if current else None
        out = {"day": current, "base": base, "changes": []}
        if not base:
            return out
        load = lambda day: {r["ticker"]: dict(r) for r in
                            con.execute("SELECT * FROM snapshots WHERE day = ?", (day,))}
        now, old = load(current), load(base)
    for t in tickers:
        a, b = old.get(t), now.get(t)
        if not a or not b:
            continue
        rec = (a["rec"], b["rec"]) if a["rec"] and b["rec"] and a["rec"] != b["rec"] else None
        tgt = None
        if a["target"] and b["target"]:
            pct = (b["target"] / a["target"] - 1) * 100
            if abs(pct) >= min_target_pct:
                tgt = (a["target"], b["target"], pct)
        if rec or tgt:
            out["changes"].append({"ticker": t, "rec": rec, "target": tgt})
    out["changes"].sort(key=lambda c: (c["rec"] is None, -abs(c["target"][2]) if c["target"] else 0))
    return out
