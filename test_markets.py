"""Checks for the cross-venue matcher. Run: python3 test_markets.py

A wrong match looks exactly like free money, so most of these are games that
must NOT be paired, or not the wrong way round.
"""

import markets as M

T0 = 1798400000.0


def k(a, b, ends=T0 + 3 * 3600, codes=("AAA", "BBB")):
    return {"event": "E", "title": f"{a} vs {b}", "ends": ends,
            "teams": [{"name": n, "code": c, "ticker": f"T-{c}"} for n, c in zip((a, b), codes)]}


def p(a, b, start=T0, codes=("xa", "xb")):
    return {"slug": "s", "title": f"{a} vs. {b}", "start": start,
            "teams": [{"names": [n], "code": c, "slug": f"m-{c}", "long": i == 0}
                      for i, (n, c) in enumerate(zip((a, b), codes))]}


def paired(ks, ps, kind="two"):
    return [(x["title"], y["title"], sw) for x, y, sw, _ in M.match(ks, ps, kind)]


def test_spellings():
    for a, b in (("Fresno St.", "Fresno State"), ("St. Thomas (FL)", "Saint Thomas FL"),
                 ("New York I", "New York Islanders"), ("Tampa Bay", "Tampa Bay Lightning"),
                 ("Atletico Madrid", "Club Atlético de Madrid"), ("Skellefteå", "Skelleftea AIK")):
        assert M.similarity(a, b) >= 0.6, (a, b, M.similarity(a, b))
    assert M.similarity("Texas", "Texas Tech") < M.similarity("Texas Tech", "Texas Tech")


def test_order_does_not_matter_but_is_noticed():
    assert paired([k("Boston", "Dallas")], [p("DAL Dallas", "BOS Boston")]) == [
        ("Boston vs Dallas", "DAL Dallas vs. BOS Boston", True)]


def test_not_the_same_game():
    # Same teams a day later, one team in common, or namesakes only.
    assert not paired([k("Boston", "Dallas", ends=T0 + 27 * 3600)], [p("Boston", "Dallas")])
    assert not paired([k("Boston", "Dallas")], [p("Boston", "Phoenix")])
    assert not paired([k("Michigan", "Ohio")], [p("Michigan State", "Ohio State")]) or \
        M.fit(k("Michigan", "Ohio"), p("Michigan State", "Ohio State"))[0] < 0.9
    # With the real game present, the namesakes must not take its place.
    got = paired([k("Michigan", "Ohio"), k("Michigan St.", "Ohio St.")],
                 [p("Michigan State", "Ohio State"), p("Michigan", "Ohio")])
    assert sorted(x[:2] for x in got) == [("Michigan St. vs Ohio St.", "Michigan State vs. Ohio State"),
                                          ("Michigan vs Ohio", "Michigan vs. Ohio")], got


def test_which_team_is_which():
    # Exact names settle Michigan v Michigan State; inexact ones must not.
    got = paired([k("Michigan St.", "Michigan")], [p("Michigan", "Michigan State")])
    assert got and got[0][2] is True
    assert not paired([k("Michigan", "Michigan")], [p("Michigan", "Michigan State")])


def test_ambiguous_is_left_out():
    assert not paired([k("Boston", "Dallas")], [p("Boston", "Dallas"), p("Boston", "Dallas")])


def event(*ms, **kw):
    return dict({"event_ticker": "K-1", "title": "A vs B", "markets": list(ms)}, **kw)


def km(code, name, rules):
    return {"ticker": f"K-1-{code}", "yes_sub_title": name, "status": "active",
            "rules_primary": rules, "occurrence_datetime": "2026-12-27T21:00:00Z"}


def test_kind_must_fit_the_rules():
    two = "wins ... within 48 hours"
    soc = "wins after 90 minutes plus stoppage time"
    assert len(M.kalshi_contests([event(km("A", "A", two), km("B", "B", two))], "two")) == 1
    # A tie market in a two-way league, or none in soccer, is not what we think it is.
    assert not M.kalshi_contests([event(km("A", "A", two), km("B", "B", two), km("TIE", "Tie", two))], "two")
    assert not M.kalshi_contests([event(km("A", "A", soc), km("B", "B", soc))], "soccer")
    assert len(M.kalshi_contests([event(km("A", "A", soc), km("B", "B", soc), km("TIE", "Tie", soc))], "soccer")) == 1
    # Soccer settled after extra time is a different question.
    late = "wins, including extra time and penalties"
    assert not M.kalshi_contests([event(km("A", "A", late), km("B", "B", late), km("TIE", "Tie", late))], "soccer")


def total(l1, l2):
    return round(l1[0][0] + l2[0][0], 4)


def test_ladders_buy_opposite_sides():
    """Whatever the venue calls long, YES or home, each pair's two sides must
    be opposites: prices for A and B come to about $1, not 2A."""
    books = {"T-AAA": {"yes_dollars": [["0.7000", "10"]], "no_dollars": [["0.2900", "10"]]},
             "T-BBB": {"yes_dollars": [["0.2900", "10"]], "no_dollars": [["0.7000", "10"]]}}
    quote = lambda ask, bid: {"state": "MARKET_STATE_OPEN",
                              "offers": [{"px": {"value": str(ask)}, "qty": "10"}],
                              "bids": [{"px": {"value": str(bid)}, "qty": "10"}]}
    # Two-way, Polymarket US lists the teams the other way round: long is BBB at 0.30.
    pr, = M.build("cbb", "two", M.match([k("Boston", "Dallas")], [p("Dallas", "Boston")]))
    assert pr.sides == ("AAA", "BBB") and pr.long == "BBB"
    K, P = pr.kalshi(books), pr.pmus(quote(0.30, 0.29))
    assert K["AAA"][0][0] == 0.71 and P["AAA"][0][0] == 0.71 and P["BBB"][0][0] == 0.30
    assert total(K["AAA"], P["BBB"]) == 1.01 and total(P["AAA"], K["BBB"]) == 1.01
    # Soccer: each team is its own question, against NO rather than the other team.
    a, b = M.build("epl", "soccer", M.match([k("Arsenal", "Everton")], [p("Everton", "Arsenal")], "soccer"))
    assert a.slug == "m-xb" and b.slug == "m-xa"            # Arsenal's own market, then Everton's
    draw = {"T-AAA": {"yes_dollars": [["0.5000", "10"]], "no_dollars": [["0.4900", "10"]]}}
    K, P = a.kalshi(draw), a.pmus(quote(0.52, 0.50))
    assert K[a.sides[0]][0][0] == 0.51 and K[a.sides[1]][0][0] == 0.50
    assert P[a.sides[0]][0][0] == 0.52 and P[a.sides[1]][0][0] == 0.50


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} passed")
