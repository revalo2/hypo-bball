"""Does scoring jump when a team enters the bonus?

The comparison is within one period: points in the W seconds after a team
enters the penalty against points in the W seconds before it, same game, same
two teams, nearly the same score state. That kills almost everything a raw
cross-game comparison would pick up -- pace, team quality, whether the game is
a blowout -- because all of it is held fixed by construction.

Points are measured per minute of GAME CLOCK, which is what a total is priced
in. That matters here: free throws stop the clock, so a bonus foul ends a
possession without spending any of the window. Both channels push the same way,
which is why the hypothesis is worth testing rather than obvious.

The placebo is the whole safeguard. Running the same before/after comparison
around a foul that triggers nothing -- the 2nd of the period -- answers the
objection that "after a foul" is simply a higher-scoring state than "before a
foul" for reasons having nothing to do with the bonus. If the placebo moves as
much as the treatment, there is nothing here.
"""

import math
import statistics
import sys

import bonus
import pbp_db

WINDOW_S = 120          # each side of the onset
PERIOD_LEN = {"nba": 720.0, "cbb": 1200.0}


def window_points(track, period, hi_clock, lo_clock):
    """Points by both teams between two clock readings in one period."""
    h0, a0 = bonus.score_at(track, period, hi_clock)
    h1, a1 = bonus.score_at(track, period, lo_clock)
    return (h1 + a1) - (h0 + a0), (h1 - h0), (a1 - a0)


def window_fouls(rows, period, team, hi_clock, lo_clock):
    n = ft = 0
    for r in rows:
        if r["period"] != period or r["clock_s"] is None:
            continue
        if not (lo_clock <= r["clock_s"] < hi_clock):
            continue
        if bonus.is_foul(r) and r["team"] == team:
            n += 1
        if bonus.is_free_throw(r) and r["team"] and r["team"] != team:
            ft += 1
    return n, ft


def collect(conn, league, anchor="penalty", window=WINDOW_S, placebo_n=2):
    """One record per (game, period, team) whose anchor leaves room both sides."""
    plen = PERIOD_LEN[league]
    regulation = 4 if league == "nba" else 2
    rec = []

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        if not rows:
            continue
        track = bonus.score_track(rows)
        home = rows[0]["game_id"]      # placeholder; teams come off the rows

        if anchor == "penalty":
            anchors = {k: v["clock_s"] for k, v in
                       bonus.penalty_onsets(rows, league).items()}
            vias = {k: v["via"] for k, v in bonus.penalty_onsets(rows, league).items()}
        else:
            anchors = bonus.nth_foul(rows, league, placebo_n)
            vias = {k: "placebo" for k in anchors}

        for (period, team), clock_s in anchors.items():
            if period > regulation or clock_s is None:
                continue
            # Both windows must fit inside the period.
            if clock_s < window or clock_s + window > plen:
                continue
            before, _, _ = window_points(track, period, clock_s + window, clock_s)
            after, _, _ = window_points(track, period, clock_s, clock_s - window)
            f_b, ft_b = window_fouls(rows, period, team, clock_s + window, clock_s)
            f_a, ft_a = window_fouls(rows, period, team, clock_s, clock_s - window)
            rec.append({"game_id": gid, "period": period, "team": team,
                        "clock_s": clock_s, "via": vias[(period, team)],
                        "before": before, "after": after,
                        "fouls_before": f_b, "fouls_after": f_a,
                        "ft_before": ft_b, "ft_after": ft_a})
    return rec


def paired(values_b, values_a, label, per_min_factor):
    diffs = [a - b for b, a in zip(values_b, values_a)]
    n = len(diffs)
    if n < 3:
        print(f"  {label}: n={n}, too few")
        return
    mean = statistics.fmean(diffs)
    sd = statistics.stdev(diffs)
    t = mean / (sd / math.sqrt(n)) if sd else float("nan")
    mb, ma = statistics.fmean(values_b), statistics.fmean(values_a)
    print(f"  {label:26s} before {mb * per_min_factor:5.2f}/min   "
          f"after {ma * per_min_factor:5.2f}/min   "
          f"diff {mean * per_min_factor:+5.2f}/min   t={t:+5.2f}   n={n}")


def report(conn, league, window=WINDOW_S):
    per_min = 60.0 / window
    for anchor, name in (("penalty", "ENTERING THE BONUS"), ("placebo", "PLACEBO: 2nd foul")):
        rec = collect(conn, league, anchor=anchor, window=window)
        if not rec:
            print(f"\n{name}: nothing usable")
            continue
        print(f"\n{name}  ({len(rec)} team-periods, {window}s each side)")
        paired([r["before"] for r in rec], [r["after"] for r in rec],
               "total points", per_min)
        paired([r["fouls_before"] for r in rec], [r["fouls_after"] for r in rec],
               "fouls by that team", per_min)
        paired([r["ft_before"] for r in rec], [r["ft_after"] for r in rec],
               "opponent free throws", per_min)
        if anchor == "penalty":
            thr = [r for r in rec if r["via"] == "threshold"]
            if thr:
                print(f"  -- threshold onsets only ({len(thr)}):")
                paired([r["before"] for r in thr], [r["after"] for r in thr],
                       "total points", per_min)
            early = [r for r in rec if r["clock_s"] >= 420]
            if early:
                print(f"  -- EARLY bonus, 7:00+ left ({len(early)}):")
                paired([r["before"] for r in early], [r["after"] for r in early],
                       "total points", per_min)


if __name__ == "__main__":
    league = sys.argv[1] if len(sys.argv) > 1 else "nba"
    conn = pbp_db.connect("data/pbp.db")
    print(f"league={league}  games={len(pbp_db.loaded_games(conn, league))}")
    report(conn, league)
