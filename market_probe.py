"""What can you actually trade on Polymarket, and at what cost?

Gates every live-betting idea before any signal work: if the market a signal
would need is 10c wide with $17 behind it, the signal's quality is irrelevant.

Two things this is careful about. Gamma's `bestBid`/`bestAsk` disagree with the
live order book -- poly_bot found Gamma's averaged `spread` field reporting
0.10c against a real 1.00c book, and here Gamma reported 7-20c spreads on
moneylines whose real book was 1.0c. So every number below comes from
CLOB /book. And market types must be enumerated over ALL open events: a
date-filtered slice of the first 40 showed no totals at all, which is a
sampling artifact, not a finding.

    python3 market_probe.py nba
    python3 market_probe.py nba --live    # only games already underway
"""

import collections
import json
import statistics
import sys

import live_feeds as lf

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"

# The types worth pricing, roughly in order of how granular a signal they'd take.
INTEREST = ["moneyline", "totals", "spreads", "first_half_totals",
            "first_half_moneyline", "q1_totals", "q4_totals", "team_totals",
            "basketball_game_race_to_points", "basketball_odd_even"]
SAMPLE_PER_TYPE = 8


def open_markets(tag="nba", limit=200):
    ev = lf._json(f"{GAMMA}/events", {"tag_slug": tag, "closed": "false",
                                      "limit": limit}, ua="probe/1.0")
    by_type = collections.defaultdict(list)
    for e in ev:
        for m in e.get("markets") or []:
            t = m.get("sportsMarketType")
            if t:
                by_type[t].append(m)
    return ev, by_type


def book(token_id):
    """Best bid/ask and dollars resting at the touch, from the real book."""
    try:
        b = lf._json(f"{CLOB}/book", {"token_id": token_id}, ua="probe/1.0")
    except Exception:
        return None
    bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids", [])),
                  reverse=True)
    asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks", []))
    if not bids or not asks:
        return None
    return {
        "bid": bids[0][0], "ask": asks[0][0],
        "spread_c": 100 * (asks[0][0] - bids[0][0]),
        # The tradeable size is the thinner side, not the friendlier one.
        "touch_usd": min(bids[0][0] * bids[0][1], asks[0][0] * asks[0][1]),
        "depth5_usd": min(sum(p * s for p, s in bids[:5]),
                          sum(p * s for p, s in asks[:5])),
    }


def report(tag="nba", live_only=False):
    ev, by_type = open_markets(tag)
    live_ids = set()
    if live_only:
        sport = {"nba": "basketball/nba",
                 "cbb": "basketball/mens-college-basketball"}[tag]
        sb = lf._json(f"{lf.ESPN_SITE}/{sport}/scoreboard")
        live_ids = {e["shortName"] for e in sb.get("events", [])
                    if e["status"]["type"]["state"] == "in"}
        print(f"games underway: {sorted(live_ids) or 'none'}")

    print(f"\nopen {tag} events: {len(ev)}   market types: {len(by_type)}")
    print(f"\n{'type':<32s} {'n':>4s} {'priced':>6s} {'spread':>8s} "
          f"{'$ at touch':>12s} {'$ top 5':>10s}")
    for t in INTEREST:
        ms = sorted(by_type.get(t, []), key=lambda m: -(m.get("liquidityNum") or 0))
        rows = []
        for m in ms[:SAMPLE_PER_TYPE]:
            toks = json.loads(m.get("clobTokenIds") or "[]")
            if not toks:
                continue
            q = book(toks[0])
            if q:
                rows.append(q)
        n = len(by_type.get(t, []))
        if not rows:
            print(f"{t:<32s} {n:>4d} {0:>6d} {'no book':>8s}")
            continue
        print(f"{t:<32s} {n:>4d} {len(rows):>6d} "
              f"{statistics.median(r['spread_c'] for r in rows):>7.1f}c "
              f"${statistics.median(r['touch_usd'] for r in rows):>11,.0f} "
              f"${statistics.median(r['depth5_usd'] for r in rows):>9,.0f}")

    print("\nmost liquid game totals:")
    for m in sorted(by_type.get("totals", []),
                    key=lambda m: -(m.get("liquidityNum") or 0))[:5]:
        print(f"   {str(m.get('question'))[:58]:60s} "
              f"start={str(m.get('gameStartTime'))[:16]} "
              f"liq=${m.get('liquidityNum') or 0:,.0f}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    report(args[0] if args else "nba", live_only="--live" in sys.argv)
