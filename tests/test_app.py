import json

import pytest

import history
import screens


def rules(mins=None, maxs=None, **kw):
    return screens.make_rules(mins=mins, maxs=maxs, **kw)


# ── Filter ────────────────────────────────────────────────────────────────────
def test_checks_every_candidate(app, yahoo):
    """The old limit looked only at the 750 largest companies."""
    res = app.run_screen(rules({"p1y": 40}), display=False)
    expected = {s for s, d in yahoo.stocks.items() if d["year"] >= 40}
    assert set(res.df["Ticker"]) == expected and len(expected) > 750
    assert res.complete and not res.unknown and yahoo.extras_calls == 0


def test_cheap_filters_run_before_requests_per_stock(app, yahoo):
    res = app.run_screen(rules({"p1y": 78, "omargin": 0}), display=False)
    assert len(res.df) == 40 and yahoo.extras_calls == 40


def test_reports_stocks_over_the_limit(app, yahoo, monkeypatch):
    monkeypatch.setattr(app, "FILTER_DEEP_MAX", 100)
    res = app.run_screen(rules({"omargin": 0}), display=False)
    assert res.over_cap == 1900 and len(res.unknown) == 1900 and len(res.df) == 100


def test_failed_request_is_unknown(app, yahoo):
    yahoo.fail_extras = {"T0049"}
    res = app.run_screen(rules({"omargin": 49}), display=False)
    assert "T0049" in res.unknown and "T0099" in set(res.df["Ticker"])


def test_partial_list_is_flagged(app, yahoo):
    yahoo.fail_offset = 500
    res = app.run_screen(rules({"p1y": 40}), display=False)
    assert not res.complete and len(res.df)


def test_sectors(app, yahoo):
    yahoo.add("BBB", sector="Energy")
    yahoo.add("AAA", sector="Technology")
    app.run_screen(rules(sectors=["Energy"]), display=False)
    assert '["sector", "Energy"]' in json.dumps(yahoo.screens_sent[0])
    res = app.run_screen(rules(universe="watchlist", sectors=["Energy"]))
    assert list(res.df["Ticker"]) == ["BBB"]


def test_no_filters_lists_only_the_largest(app, yahoo):
    res = app.run_screen(rules(), display=False)
    assert len(res.df) == app.FILTER_SHOW_MAX and res.total == 2000 and res.complete


def test_describe(app):
    text = screens.describe(rules({"mcap": 5, "p1y": 40}, {"mcap": 9}, sectors=["Energy"]), app.FILTERS)
    assert text == "Energy · Market cap $5B to $9B · 1Y change ≥ 40%"


# ── Saved screens ─────────────────────────────────────────────────────────────
def test_save_load_delete():
    r = rules({"mcap": 5}, universe="all", tickers=["X"])
    screens.save_screen("Big", r)
    assert screens.load_screens() == {"Big": r} and r["tickers"] == []
    assert screens.delete_screen("Big") == {} == screens.load_screens()


def test_damaged_file_is_not_overwritten():
    with open(screens.SCREENS_FILE, "w") as f:
        f.write("{broken")
    with pytest.raises(ValueError):
        screens.save_screen("Big", rules({"mcap": 5}))
    assert open(screens.SCREENS_FILE).read() == "{broken"


def test_fingerprint_follows_the_rules():
    a = screens.fingerprint(rules({"mcap": 5, "pe": 1}))
    assert a == screens.fingerprint(rules({"pe": 1.0, "mcap": 5.0}))
    assert a != screens.fingerprint(rules({"mcap": 6, "pe": 1}))


# ── What Changed, over two sessions ───────────────────────────────────────────
def test_two_sessions(app, yahoo):
    yahoo.add("AAA"), yahoo.add("BBB", target=100.0, rec="hold")
    screens.save_screen("Hot", rules({"p1y": 79}))
    yahoo.market_time = history.at_market_time("2026-12-22", "16:00")
    assert app.capture_history() is None
    first = app.build_changes("1D")
    assert first["screens"][0]["diff"]["base"] is None

    yahoo.market_time = history.at_market_time("2026-12-23", "16:00")
    app._fund_cache.clear()
    yahoo.stocks["AAA"]["year"], yahoo.stocks["T0099"]["year"] = 95, 0
    yahoo.stocks["BBB"].update(target=130.0, rec="buy", day=-8.0)
    assert app.capture_history() is None
    data = json.loads(json.dumps(app.build_changes("1D")))
    diff = data["screens"][0]["diff"]
    assert [r["ticker"] for r in diff["entered"]] == ["AAA"]
    assert [r["ticker"] for r in diff["left"]] == ["T0099"]
    assert data["consensus"]["changes"][0]["rec"] == ["hold", "buy"]
    assert data["moves"][0]["ticker"] == "BBB" and data["moves"][0]["change"] == -8.0
    app.render_changes(data, 5)


def test_partial_list_does_not_enter_history(app, yahoo):
    yahoo.add("AAA")
    screens.save_screen("Hot", rules({"p1y": 79}))
    yahoo.fail_offset = 500
    assert "Hot" in app.capture_history()
    assert history.screen_diff("Hot", screens.fingerprint(rules({"p1y": 79})), 1) is None


def test_old_analyst_feed_is_not_shown_as_no_changes(app, yahoo):
    import time
    act = {"epochGradeDate": time.time() - 40 * 86400, "firm": "X", "action": "up"}
    yahoo.add("AAA", history=[act])
    data = app.build_changes("1D")
    assert data["analyst_stale"] and "ends on" in str(app.render_changes(data, 5)[3])
    yahoo.stocks["AAA"]["history"].append({**act, "epochGradeDate": time.time() - 86400})
    app._change_analyst.clear()
    assert app.build_changes("1D")["analyst_stale"] is None


def test_old_copy_from_yahoo_does_not_hide_actions(app, yahoo):
    """Yahoo can answer with an older list than it gave a minute ago."""
    import time
    old = {"epochGradeDate": time.time() - 40 * 86400, "firm": "X", "action": "main"}
    new = {"epochGradeDate": time.time() - 60, "firm": "Y", "action": "up"}
    yahoo.add("AAA", history=[old, new])
    assert len(app.build_changes("1D")["actions"]) == 1
    yahoo.stocks["AAA"]["history"] = [old]
    app._change_analyst.clear()
    assert [a["firm"] for a in app.build_changes("1D")["actions"]] == ["Y"]


def test_many_401s_sign_in_once(app, monkeypatch):
    y, calls = app._YahooSession(), []
    monkeypatch.setattr(y, "_init", lambda: (calls.append(1), setattr(y, "_crumb", "c"),
                                             setattr(y, "_s", object())))
    y.ready(), y.ready()
    assert len(calls) == 1
    gen = y._gen
    for _ in range(16):          # a whole batch of requests got a 401
        y._renew(gen)
    assert len(calls) == 2


def test_blocked_sign_in_backs_off(app, monkeypatch):
    y, calls = app._YahooSession(), []
    monkeypatch.setattr(app.time, "sleep", lambda s: None)
    monkeypatch.setattr(y, "_init", lambda: calls.append(1))      # never gets a crumb
    for _ in range(20):
        y._renew(y._gen)
    assert len(calls) == 3
