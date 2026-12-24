import history as h

FP = "rules1"


def run(day, tickers, unknown=(), fp=FP, screen="S"):
    h.save_screen_run(day, 0, screen, fp, [{"Ticker": t} for t in tickers], unknown)


def tickers(rows):
    return sorted(r["ticker"] for r in rows)


def test_first_run_has_nothing_to_compare():
    assert h.screen_diff("S", FP, 1) is None
    run("2026-12-21", ["A"])
    d = h.screen_diff("S", FP, 1)
    assert (d["base"], d["count"], d["entered"], d["left"]) == (None, 1, [], [])


def test_entered_and_left():
    run("2026-12-21", ["A", "B"])
    run("2026-12-22", ["B", "C"])
    d = h.screen_diff("S", FP, 1)
    assert d["base"] == "2026-12-21"
    assert tickers(d["entered"]) == ["C"] and tickers(d["left"]) == ["A"]


def test_unchecked_stocks_are_not_changes():
    run("2026-12-21", ["A"], unknown=["B"])
    run("2026-12-22", ["B"], unknown=["A"])
    d = h.screen_diff("S", FP, 1)
    assert d["entered"] == [] and d["left"] == []


def test_edited_rules_start_a_new_comparison():
    run("2026-12-21", ["A"])
    run("2026-12-22", ["Z"], fp="rules2")
    assert h.screen_diff("S", "rules2", 1)["base"] is None


def test_base_session_choice():
    days = ["2026-12-01", "2026-12-14", "2026-12-18", "2026-12-21"]
    assert h._pick_base(days, "2026-12-21", 1) == "2026-12-18"     # over a weekend
    assert h._pick_base(days, "2026-12-21", 7) == "2026-12-14"
    assert h._pick_base(days, "2026-12-21", 30) == "2026-12-01"    # history too short
    assert h._pick_base(days, "2026-12-01", 1) is None


def test_session_day_uses_new_york_time():
    assert h.session_day(h.at_market_time("2026-12-24", "23:30")) == "2026-12-24"


def test_when_to_save():
    day = "2026-12-23"
    at = lambda t: h.at_market_time(day, t)
    assert h.needs_capture(None, day, at("10:00"))
    assert h.needs_capture(("2026-12-22", at("09:00")), day, at("10:00"))
    assert not h.needs_capture((day, at("10:00")), day, at("11:00"))
    assert h.needs_capture((day, at("10:00")), day, at("12:30"))
    assert h.needs_capture((day, at("15:59")), day, at("16:30"))        # closing values
    assert not h.needs_capture((day, at("16:30")), day, at("23:00"))
    assert not h.needs_capture((day, at("16:30")), day, at("16:30") + 2 * 86400)   # weekend


def test_consensus_changes_and_failed_request():
    row = lambda **kw: [{"Ticker": "A", "Price": 1.0, "recKey": "hold", "Target": 100.0, **kw}]
    h.save_snapshot("2026-12-21", 1, row())
    h.save_snapshot("2026-12-22", 2, row(recKey="buy", Target=110.0))
    h.save_snapshot("2026-12-22", 3, row(recKey=None, Target=float("nan")))   # keeps the earlier values
    d = h.consensus_changes(["A"], 1)
    assert d["changes"][0]["rec"] == ("hold", "buy")
    assert round(d["changes"][0]["target"][2]) == 10
