"""Where does the bonus actually start? Ask the free throws.

Below the threshold only shooting fouls shoot; at or above it, every common
foul does. So the share of a team's nth foul that produces free throws steps
hard at the threshold. This needs no foul typing at all, which is why it works
on ESPN's college feed where every foul is just `PersonalFoul` and the witness
method collapses.
"""

import collections
import sys

import bonus
import pbp_db


def ft_rate_by_n(conn, league, max_n=14):
    hit, tot = collections.Counter(), collections.Counter()
    awarded = collections.defaultdict(collections.Counter)
    regulation = 4 if league == "nba" else 2

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        byseq = {r["seq"]: i for i, r in enumerate(rows)}
        for (period, team), events in bonus.team_foul_series(rows, league).items():
            if period > regulation:
                continue
            for seq, _clk, n, st in events:
                if n > max_n:
                    continue
                # Fouls that always shoot would wash the step out.
                if league == "nba" and (bonus.always_ft(st) or st in bonus.OFFENSIVE):
                    continue
                tot[n] += 1
                ft = bonus._following_ft(rows, byseq[seq], team)
                if ft is not None:
                    hit[n] += 1
                    awarded[n][bonus.awarded(ft)] += 1

    print(f"{league}: share of a team's nth foul in a period that drew free throws")
    prev = None
    for n in range(1, max_n + 1):
        if not tot[n]:
            continue
        pct = 100 * hit[n] / tot[n]
        jump = "" if prev is None else f"  {pct - prev:+5.1f}pp"
        step = "   <-- STEP" if prev is not None and pct - prev > 20 else ""
        print(f"   #{n:2d}  {pct:5.1f}%  n={tot[n]:6d}  "
              f"{'#' * int(pct / 2.5):<40s}{jump}{step}")
        prev = pct
    return hit, tot


if __name__ == "__main__":
    league = sys.argv[1] if len(sys.argv) > 1 else "nba"
    conn = pbp_db.connect("data/pbp.db")
    ft_rate_by_n(conn, league, 10 if league == "nba" else 14)
