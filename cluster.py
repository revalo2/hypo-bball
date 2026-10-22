"""The same threshold test, with one observation per game instead of per period.

Design 1 pools every team-period in the sample, which overstates its own
precision: four quarters times two teams out of one game are not eight
independent draws on how that game was officiated or how fast it was played.
Collapsing each game to a single difference -- its mean points after the
threshold foul minus its mean after the foul below -- throws away power on
purpose and buys back an honest standard error.
"""

import math
import statistics
import sys

import bonus
import pbp_db
import rd


def clustered(conn, league, window=rd.WINDOW_S):
    thr = bonus.PENALTY_THRESHOLD[league]
    plen, reg = rd.PERIOD_LEN[league], rd.REGULATION[league]
    per_min = 60.0 / window
    diffs, pooled_a, pooled_b = [], 0, 0

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        if not rows:
            continue
        track = bonus.score_track(rows)
        got = {thr - 1: [], thr: []}
        for (period, team), events in bonus.team_foul_series(rows, league).items():
            if period > reg:
                continue
            seen = set()
            for _seq, clk, n, _st in events:
                if n in seen or clk is None or n not in got:
                    continue
                seen.add(n)
                if clk < window or clk + window > plen:
                    continue
                h0, a0 = bonus.score_at(track, period, clk)
                h1, a1 = bonus.score_at(track, period, clk - window)
                got[n].append((h1 + a1) - (h0 + a0))
        if got[thr - 1] and got[thr]:
            diffs.append(statistics.fmean(got[thr]) - statistics.fmean(got[thr - 1]))
            pooled_a += len(got[thr - 1]); pooled_b += len(got[thr])

    n = len(diffs)
    m = statistics.fmean(diffs)
    se = statistics.stdev(diffs) / math.sqrt(n)
    exposure = 6.0 if league == "nba" else 10.0
    unit = "quarter" if league == "nba" else "half"
    print(f"{league.upper()}  foul #{thr} vs #{thr - 1}, clustered by game")
    print(f"  games contributing both: {n}   (pooled team-periods: {pooled_a}/{pooled_b})")
    print(f"  effect {m * per_min:+.3f} pts/min   t={m / se:+.2f}")
    print(f"  95% CI [{(m - 1.96 * se) * per_min:+.3f}, {(m + 1.96 * se) * per_min:+.3f}] pts/min")
    print(f"  over {exposure:.0f} min left in the {unit}: {m * per_min * exposure:+.2f} pts   "
          f"95% CI [{(m - 1.96 * se) * per_min * exposure:+.2f}, "
          f"{(m + 1.96 * se) * per_min * exposure:+.2f}]")


if __name__ == "__main__":
    conn = pbp_db.connect("data/pbp.db")
    for lg in (sys.argv[1:] or ["nba", "cbb"]):
        clustered(conn, lg)
        print()
