"""Two designs that separate the bonus rule from "this is a foul-heavy stretch".

The before/after study in study.py cannot do it. Anchoring on a team's nth foul
selects the densest foul stretch of the period, and foul rate mean-reverts hard
afterwards (1.12/min down to 0.35/min), which drags scoring down with it whether
or not any threshold was crossed. The placebo at the 2nd foul shows most of the
measured drop is exactly that.

DESIGN 1 -- discontinuity in foul number. Measure scoring in the two minutes
after a team's nth foul, for n = 2..7. Mean reversion is smooth in n. The rule
is not: nothing changes at the 4th foul and everything changes at the 5th. So a
break between 4 and 5, against a smooth trend either side, is the bonus. No
break means the rule does nothing.

DESIGN 2 -- stratified on the foul total. Within one period, split the clock
into minute bins. Compare bins where the fouls so far are CONCENTRATED on one
team (so that team is in the penalty) against bins with the SAME total spread
across both teams (so neither is). Six fouls as 5-1 puts a team in the penalty;
as 3-3 it does not. That contrast is what identifies the effect, holding the
period, the clock and the foul count fixed.
"""

import collections
import math
import statistics
import sys

import bonus
import pbp_db

WINDOW_S = 120
PERIOD_LEN = {"nba": 720.0, "cbb": 1200.0}
REGULATION = {"nba": 4, "cbb": 2}


def _mean_t(xs):
    n = len(xs)
    if n < 3:
        return float("nan"), float("nan"), n
    m = statistics.fmean(xs)
    sd = statistics.stdev(xs)
    return m, (m / (sd / math.sqrt(n)) if sd else float("nan")), n


def design1(conn, league):
    """Points in the 2 minutes after a team's nth foul, by n."""
    plen, reg = PERIOD_LEN[league], REGULATION[league]
    thr = bonus.PENALTY_THRESHOLD.get(league, 5)
    lo_n, hi_n = max(1, thr - 3), thr + 3
    per_min = 60.0 / WINDOW_S
    buckets = collections.defaultdict(list)

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        if not rows:
            continue
        track = bonus.score_track(rows)
        series = bonus.team_foul_series(rows, league)
        for (period, team), events in series.items():
            if period > reg:
                continue
            seen = set()
            for _seq, clock_s, count, _st in events:
                if count in seen or clock_s is None or not lo_n <= count <= hi_n:
                    continue
                seen.add(count)
                if clock_s < WINDOW_S or clock_s + WINDOW_S > plen:
                    continue
                h0, a0 = bonus.score_at(track, period, clock_s)
                h1, a1 = bonus.score_at(track, period, clock_s - WINDOW_S)
                buckets[count].append((h1 + a1) - (h0 + a0))

    print("DESIGN 1 -- points in the 2:00 after a team's nth foul")
    print("  (the penalty starts at the 5th; mean reversion is smooth in n)")
    out = {}
    for n in range(lo_n, hi_n + 1):
        xs = buckets.get(n, [])
        if not xs:
            continue
        m = statistics.fmean(xs)
        out[n] = m
        flag = "  <- penalty" if n >= thr else ""
        print(f"    after foul #{n}: {m * per_min:5.2f} pts/min   n={len(xs):5d}{flag}")
    a, b, c = thr - 3, thr - 1, thr          # trend anchors, then the threshold
    if all(k in out for k in (a, b, c)):
        slope = (out[b] - out[a]) / (b - a)
        expected = out[b] + slope
        print(f"\n    trend across fouls {a}-{b} extrapolates to {expected * per_min:5.2f} at #{c}")
        print(f"    observed at #{c}:                          {out[c] * per_min:5.2f}")
        print(f"    break at the threshold:                  "
              f"{(out[c] - expected) * per_min:+5.2f} pts/min")
        base = statistics.fmean(buckets[b])
        _, t_bc, _ = _mean_t([x - base for x in buckets[c]])
        print(f"    foul #{c} vs #{b} difference: "
              f"{(out[c]-out[b]) * per_min:+5.2f} pts/min  t={t_bc:+5.2f}")
    return out


def design2(conn, league, bin_s=60):
    """Minute bins, stratified on the period's foul total so far."""
    plen, reg = PERIOD_LEN[league], REGULATION[league]
    threshold = bonus.PENALTY_THRESHOLD.get(league, 5)
    strata = collections.defaultdict(lambda: collections.defaultdict(list))

    for gid in pbp_db.loaded_games(conn, league):
        rows = pbp_db.period_rows(conn, gid)
        if not rows:
            continue
        track = bonus.score_track(rows)
        series = bonus.team_foul_series(rows, league)
        teams = sorted({r["team"] for r in rows if r["team"]})
        if len(teams) != 2:
            continue

        for period in range(1, reg + 1):
            n_bins = int(plen // bin_s)
            for b in range(n_bins):
                hi = plen - b * bin_s          # clock at bin start
                lo = hi - bin_s
                counts = []
                for t in teams:
                    c = 0
                    for _seq, clk, cnt, _st in series.get((period, t), []):
                        if clk is not None and clk > hi:
                            c = cnt
                    counts.append(c)
                total = sum(counts)
                in_pen = sum(1 for c in counts if c >= threshold)
                h0, a0 = bonus.score_at(track, period, hi)
                h1, a1 = bonus.score_at(track, period, lo)
                pts = (h1 + a1) - (h0 + a0)
                strata[(period, b, total)][in_pen].append(pts)

    # Within each stratum, penalty-present bins against penalty-absent bins.
    diffs, weights, n_used, n_pairs = [], [], 0, 0
    for key, by_pen in strata.items():
        if 0 not in by_pen:
            continue
        treated = [p for k, v in by_pen.items() if k >= 1 for p in v]
        if len(treated) < 5 or len(by_pen[0]) < 5:
            continue
        d = statistics.fmean(treated) - statistics.fmean(by_pen[0])
        w = min(len(treated), len(by_pen[0]))
        diffs.append(d); weights.append(w)
        n_used += len(treated) + len(by_pen[0]); n_pairs += 1

    print(f"\nDESIGN 2 -- {bin_s}s bins, stratified on (period, clock, foul total)")
    if not diffs:
        print("    no stratum had both states; need more games")
        return
    wmean = sum(d * w for d, w in zip(diffs, weights)) / sum(weights)
    m, t, n = _mean_t(diffs)
    print(f"    strata with both states: {n_pairs}  (bins used: {n_used})")
    print(f"    points per bin, in penalty minus not: {wmean:+.3f}")
    print(f"    = {wmean * 60.0 / bin_s:+.2f} pts/min   "
          f"(unweighted {m:+.3f}, t={t:+.2f} across strata)")


if __name__ == "__main__":
    league = sys.argv[1] if len(sys.argv) > 1 else "nba"
    conn = pbp_db.connect("data/pbp.db")
    print(f"league={league}  games={len(pbp_db.loaded_games(conn, league))}\n")
    design1(conn, league)
    design2(conn, league)
