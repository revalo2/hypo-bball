"""Checks on the arb math, against numbers worked by hand.

    python3 test_arb.py
"""

import arb


def close(x, y, tol=1e-9):
    assert abs(x - y) < tol, (x, y)


def test_fee_peaks_at_half():
    close(arb.fee(0.07, 0.5), 0.0175)       # Kalshi's 1.75c at 50c
    close(arb.fee(0.07, 0.9), 0.0063)
    close(arb.fee(0.095, 0.0), 0.0)


def test_no_arb_when_prices_sum_to_one():
    r = arb.walk([(0.60, 100, "a")], 0.07, [(0.40, 100, "b")], 0.095)
    assert r["contracts"] == 0 and r["top_edge"] < 0
    close(r["gross"], 0.0)


def test_gross_gap_eaten_by_fees():
    # 3c gross gap at 50/47: fees are 0.07*.25 + 0.095*.2491 = 4.12c, so no arb.
    r = arb.walk([(0.50, 100, "a")], 0.07, [(0.47, 100, "b")], 0.095)
    close(r["gross"], 0.03)
    assert r["contracts"] == 0
    close(r["top_edge"], 0.03 - 0.0175 - 0.095 * 0.47 * 0.53)


def test_walk_stops_at_the_marginal_level():
    # A: 100 @ 0.40 then 500 @ 0.45. B: 300 @ 0.50.
    # 0.40+0.50 pair clears (edge 10c - fees); 0.45+0.50 still clears;
    # size is capped by B's 300.
    a = [(0.40, 100, "a1"), (0.45, 500, "a2")]
    b = [(0.50, 300, "b1")]
    r = arb.walk(a, 0.0, b, 0.0)
    close(r["contracts"], 300)
    close(r["profit"], 100 * 0.10 + 200 * 0.05)
    close(r["worst_edge"], 0.05)


def test_min_edge_filters():
    a = [(0.40, 100, "a1"), (0.45, 500, "a2")]
    b = [(0.50, 300, "b1")]
    r = arb.walk(a, 0.0, b, 0.0, min_edge=0.06)
    close(r["contracts"], 100)


def test_devig():
    p = arb.devig([1.80, 2.10])             # ~4% margin
    close(sum(p), 1.0)
    assert p[0] > p[1]


def test_odds_parsing_and_game_key():
    """odds.fair_lines against a response in The Odds API v4 shape, so the
    parsing is checked before anyone spends credits on it."""
    import odds
    import live_feeds as lf
    fake = [{
        "commence_time": "2026-12-14T00:00:00Z",      # 7pm ET on the 13th
        "home_team": "San Antonio Spurs", "away_team": "Los Angeles Clippers",
        "bookmakers": [
            {"key": "draftkings", "markets": [{"key": "h2h", "outcomes": [
                {"name": "San Antonio Spurs", "price": 1.36},
                {"name": "Los Angeles Clippers", "price": 3.25}]}]},
            {"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
                {"name": "San Antonio Spurs", "price": 1.39},
                {"name": "Los Angeles Clippers", "price": 3.15}]}]},
        ]}]
    real = lf._json
    lf._json = lambda *a, **k: fake
    try:
        out = odds.fair_lines("dummy")
    finally:
        lf._json = real
    f = out["2026-12-13:LAC@SAS"]                     # matches venues.Game.key
    assert f["source"] == "pinnacle" and f["books"] == 2
    close(f["p"]["SAS"] + f["p"]["LAC"], 1.0)
    close(f["p"]["SAS"], (1 / 1.39) / (1 / 1.39 + 1 / 3.15))


def test_slate_over():
    import datetime as dt
    import scan

    class G:
        def __init__(self, start):
            self.start = start

    now = dt.datetime(2026, 12, 14, 5, 0, tzinfo=dt.timezone.utc)
    early = {"pmus": G("2026-12-14T00:00:00Z")}     # tipped 5h ago
    late = {"pmus": G("2026-12-14T03:00:00Z")}      # tipped 2h ago
    assert scan.slate_over({"a": early}, 3.0, now)
    assert not scan.slate_over({"a": early, "b": late}, 3.0, now)
    assert scan.slate_over({}, 3.0, now)            # everything settled and delisted


def test_quote_skew():
    import math
    import sqlite3
    import scan

    db = sqlite3.connect(":memory:")
    db.executescript(scan.SCHEMA)
    g = "2026-12-14:BKN@DET"
    # Polymarket US served the same cached book on cycles 1 and 2, then a new one.
    for c, lv in ((1, "[[0.51, 100]]"), (2, "[[0.51, 100]]"), (3, "[[0.80, 50]]")):
        db.execute("INSERT INTO book VALUES (?,?,?,?,?)", (c, g, "pmus", "BKN", lv))
    skew, exact = scan.quote_skew(db)            # no quote times: the fallback guess
    assert exact == 0 and skew[(2, g)] == math.inf and skew[(3, g)] == 0.0
    # With quote times, the gap between the venues is what counts.
    db.executemany("INSERT INTO quote VALUES (?,?,?,?)",
                   [(2, g, "kalshi", 100.0), (2, g, "pmus", 99.0),
                    (3, g, "kalshi", 115.0), (3, g, "pmus", 90.0)])
    skew, exact = scan.quote_skew(db)
    assert exact == 2 and skew[(2, g)] == 1.0 and skew[(3, g)] == 25.0


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} passed")
