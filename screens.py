"""Saved filter screens: storage (screens.json) and the rules each screen holds.

A screen's rules are a plain dict:
    {"universe": "all" | "watchlist", "tickers": [...], "sectors": [...],
     "mins": {filter_id: number}, "maxs": {filter_id: number}}
"""
import hashlib
import json
import os
import threading

SCREENS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screens.json")
_lock = threading.Lock()


def make_rules(universe="all", tickers=(), sectors=(), mins=None, maxs=None) -> dict:
    """Rules in a fixed shape, so two equal screens always compare equal."""
    universe = "watchlist" if universe == "watchlist" else "all"
    return {
        "universe": universe,
        "tickers": list(tickers or []) if universe == "watchlist" else [],
        "sectors": sorted(sectors or []),
        "mins": {k: float(v) for k, v in sorted((mins or {}).items()) if v is not None},
        "maxs": {k: float(v) for k, v in sorted((maxs or {}).items()) if v is not None},
    }


def has_rules(rules: dict) -> bool:
    return bool(rules["mins"] or rules["maxs"] or rules["sectors"])


def fingerprint(rules: dict) -> str:
    """Changes when the rules change. History only compares runs with equal fingerprints."""
    return hashlib.sha1(json.dumps(rules, sort_keys=True).encode()).hexdigest()[:12]


def load_screens() -> dict:
    """Saved screens by name. A missing file means none; a damaged file raises ValueError,
    so a later save cannot silently replace it."""
    try:
        with open(SCREENS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    return {name: make_rules(**rules) for name, rules in data.items()}


def _write(screens: dict):
    # write a temporary file first: a crash mid-write must not lose the saved screens
    tmp = SCREENS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(screens, f, indent=2)
    os.replace(tmp, SCREENS_FILE)


def save_screen(name: str, rules: dict) -> dict:
    with _lock:
        screens = load_screens()
        screens[name] = rules
        _write(screens)
        return screens


def delete_screen(name: str) -> dict:
    with _lock:
        screens = load_screens()
        screens.pop(name, None)
        _write(screens)
        return screens


def _with_unit(v: float, unit: str) -> str:
    """5, '$B' -> '$5B'; 40, '%' -> '40%'."""
    if unit.startswith("$"):
        return f"{'-' if v < 0 else ''}${abs(v):g}{unit[1:]}"
    return f"{v:g}{unit}"


def describe(rules: dict, filters: list) -> str:
    """Short text for a screen, e.g. 'Market cap ≥ $5B · 1Y change ≥ 40%'."""
    parts = []
    if rules["universe"] == "watchlist":
        parts.append(", ".join(rules["tickers"]) or "Watchlist")
    if rules["sectors"]:
        parts.append(" / ".join(rules["sectors"]))
    for fid, label, unit, *_ in filters:
        lo, hi = rules["mins"].get(fid), rules["maxs"].get(fid)
        if lo is not None and hi is not None:
            parts.append(f"{label} {_with_unit(lo, unit)} to {_with_unit(hi, unit)}")
        elif lo is not None:
            parts.append(f"{label} ≥ {_with_unit(lo, unit)}")
        elif hi is not None:
            parts.append(f"{label} ≤ {_with_unit(hi, unit)}")
    return " · ".join(parts)
