"""How big an effect does the null rule out?

A null means nothing without the interval attached, so this reports the
threshold-vs-previous-foul difference with a 95% CI, then scales it to the
exposure a team actually faces after crossing: the rest of an NBA quarter or a
college half.
"""

import math
import statistics
import sys

import bonus
import pbp_db
import rd


def interval(conn, league, window=rd.WINDOW_S):
    thr = bonus.PENALTY_THRESHOLD[league]
    plen, reg = rd.PERIOD_LEN[league], rd.REGULATION[league]
    buckets = {thr - 1: [], thr: []}

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        if not rows:
            continue
        track = bonus.score_track(rows)
        for (period, team), events in bonus.team_foul_series(rows, league).items():
            if period > reg:
                continue
            seen = set()
            for _seq, clk, n, _st in events:
                if n in seen or clk is None or n not in buckets:
                    continue
                seen.add(n)
                if clk < window or clk + window > plen:
                    continue
                h0, a0 = bonus.score_at(track, period, clk)
                h1, a1 = bonus.score_at(track, period, clk - window)
                buckets[n].append((h1 + a1) - (h0 + a0))

    a, b = buckets[thr - 1], buckets[thr]
    if len(a) < 30 or len(b) < 30:
        print(f"{league}: not enough observations ({len(a)}/{len(b)})")
        return
    diff = statistics.fmean(b) - statistics.fmean(a)
    se = math.sqrt(statistics.variance(a) / len(a) + statistics.variance(b) / len(b))
    per_min = 60.0 / window
    exposure = 6.0 if league == "nba" else 10.0
    unit = "quarter" if league == "nba" else "half"

    lo, hi = (diff - 1.96 * se) * per_min, (diff + 1.96 * se) * per_min
    print(f"{league.upper()}  foul #{thr} vs #{thr - 1}   n={len(a)}/{len(b)}  "
          f"games={len(pbp_db.loaded_games(conn, league))}")
    print(f"  effect {diff * per_min:+.3f} pts/min   95% CI [{lo:+.3f}, {hi:+.3f}]")
    print(f"  over {exposure:.0f} min left in the {unit}: "
          f"{diff * per_min * exposure:+.2f} pts   "
          f"95% CI [{lo * exposure:+.2f}, {hi * exposure:+.2f}]")
    print(f"  -> rules out a threshold effect above {abs(hi * exposure):.2f} points")


if __name__ == "__main__":
    conn = pbp_db.connect("data/pbp.db")
    for lg in (sys.argv[1:] or ["nba", "cbb"]):
        interval(conn, lg)
        print()
