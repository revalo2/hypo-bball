"""Reconstruct bonus / penalty state from play-by-play.

The counting rule is not hardcoded, on purpose. Which fouls add to a team's
period total is the kind of detail that differs by league and changes between
seasons, and getting it wrong shifts every onset by a foul or two -- which is
the thing being measured. So the rule is *derived*.

A non-shooting, non-technical defensive foul only produces free throws when the
fouling team is already in the penalty. Those free throws are a witness:
wherever one appears, penalty was live, whatever the rulebook says. Count fouls
under several candidate rules, look at the count standing just before the FIRST
witness in each period, and keep the rule whose distribution is a spike rather
than a smear. `calibrate()` prints that comparison.

Some fouls award free throws regardless -- take fouls, away from play,
technicals, flagrants, defensive three seconds. They are not witnesses and are
listed in ALWAYS_FT so they are never mistaken for one.

The two leagues need different witness logic. The NBA types every foul, so a
shooting foul can simply be excluded. ESPN's college feed types them all
`PersonalFoul`, so the only way to spot a shooting foul is position: a foul
directly after a shot attempt by the fouled team, at the same clock reading,
is probably on that shot. That is weaker, and the calibration output is where
you find out how much weaker.
"""

import collections
import re

FT_OF = re.compile(r"free throw (\d+) of (\d+)", re.I)

# The NBA feed states the official count on every foul: "(P3.T1)" is the
# player's 3rd personal and the TEAM's 1st foul of the period. That is the
# league's own bookkeeping, so where it appears there is nothing to infer.
TEAM_FOUL = re.compile(r"\(P\d+\.T(\d+)\)")

# The same foul is spelled two ways across seasons of the feed.
SUBTYPE_ALIASES = {"PersonalFoul": "Personal", "Technical Foul": "Technical"}

# Free throws follow these no matter the team foul count, so they say nothing
# about penalty state.
# Free throws follow these whatever the team foul count is. Spelling matters:
# the subtype is "Defense 3 Second", not "Defensive 3 Seconds", and getting it
# wrong made 85 technical free throws look like evidence of an early penalty.
ALWAYS_FT = {
    "Away From Play", "Personal Take", "Transition Take", "Defense 3 Second",
    "Clear Path", "Flopping", "Inbound",
}

OFFENSIVE = {"Offensive", "Offensive Charge", "Double Dribble"}
SHOOTING = {"Shooting", "Shooting Block"}

COUNTING_RULES = {
    "all_but_tech": lambda st: "Technical" not in st,
    "all_but_tech_off": lambda st: "Technical" not in st and st not in OFFENSIVE,
    "defensive_common": lambda st: st in SHOOTING | {"Personal", "Loose Ball"},
    "official": None,      # read from the feed, not counted; see official_count
}

# College fouls are untyped, so the only rules that mean anything are "every
# foul" and "every foul but the technicals".
CBB_RULES = {
    "all_fouls": lambda st: True,
    "all_but_tech": lambda st: "Technical" not in st,
}


def subtype(row):
    """Normalised foul subtype, with the feed's two spellings folded together."""
    st = row["subtype"] or ""
    return SUBTYPE_ALIASES.get(st, st)


def always_ft(st):
    """Does this foul award free throws regardless of penalty state?"""
    return st in ALWAYS_FT or "Technical" in st or "Flagrant" in st


def official_count(row):
    """Team foul number the feed assigns this foul, or None if it doesn't say."""
    m = TEAM_FOUL.search(row["description"] or "")
    return int(m.group(1)) if m else None


def is_foul(row):
    return (row["action"] or "") == "Foul"


def is_free_throw(row):
    return (row["action"] or "") == "Free Throw"


def awarded(row):
    """Shots this trip was awarded, from 'free throw 1 of 2'. None if unstated."""
    m = FT_OF.search(row["description"] or "")
    return int(m.group(2)) if m else None


def _following_ft(rows, i, fouling_team):
    """The first free throw by the other team shortly after rows[i], if any."""
    for nxt in rows[i + 1:i + 7]:
        if nxt["period"] != rows[i]["period"]:
            return None
        if is_free_throw(nxt) and nxt["team"] and nxt["team"] != fouling_team:
            return nxt
        if is_foul(nxt):
            return None          # a different stoppage owns anything after this
    return None


def _witnesses_nba(rows):
    out = []
    for i, r in enumerate(rows):
        if not is_foul(r) or not r["team"]:
            continue
        st = subtype(r)
        if always_ft(st) or st in OFFENSIVE or st in SHOOTING:
            continue
        ft = _following_ft(rows, i, r["team"])
        if ft is not None:
            out.append({"period": r["period"], "team": r["team"],
                        "clock_s": r["clock_s"], "seq": r["seq"],
                        "awarded": awarded(ft)})
    return out


def _witnesses_cbb(rows):
    out = []
    for i, r in enumerate(rows):
        if not is_foul(r) or not r["team"]:
            continue
        if "Technical" in (r["subtype"] or ""):
            continue

        # Could this be a shooting foul? A shot by the fouled team immediately
        # before, at the same clock, is the signature of one.
        shooting = False
        for prev in reversed(rows[max(0, i - 2):i]):
            if prev["period"] != r["period"]:
                break
            if (prev["action"] in ("Made Shot", "Missed Shot")
                    and prev["team"] and prev["team"] != r["team"]
                    and prev["clock_s"] == r["clock_s"]):
                shooting = True
                break
        if shooting:
            continue

        ft = _following_ft(rows, i, r["team"])
        if ft is not None:
            out.append({"period": r["period"], "team": r["team"],
                        "clock_s": r["clock_s"], "seq": r["seq"],
                        "awarded": awarded(ft)})
    return out


def witnesses(rows, league="nba"):
    return _witnesses_nba(rows) if league == "nba" else _witnesses_cbb(rows)


def foul_counts(rows, rule):
    """Running team foul count per (period, team) under one counting rule."""
    counts = collections.defaultdict(int)
    series = collections.defaultdict(list)
    for r in rows:
        if not is_foul(r) or not r["team"]:
            continue
        if not rule(subtype(r)):
            continue
        key = (r["period"], r["team"])
        counts[key] += 1
        series[key].append((r["seq"], r["clock_s"], counts[key]))
    return series


def official_series(rows):
    """Same shape as foul_counts(), built from the feed's stated team count."""
    series = collections.defaultdict(list)
    for r in rows:
        if not is_foul(r) or not r["team"]:
            continue
        n = official_count(r)
        if n is None:
            continue
        series[(r["period"], r["team"])].append((r["seq"], r["clock_s"], n))
    return series


def count_before(series, period, team, seq):
    """Team fouls standing just BEFORE the event at `seq`."""
    n = 0
    for s, _clock, c in series.get((period, team), []):
        if s < seq:
            n = c
    return n


def calibrate(games_rows, league="nba"):
    """Which counting rule explains the witnessed onsets?

    For each (period, team) the FIRST witness is the informative one: if the
    rule is right, the count standing before it is the same number almost
    every time. Later witnesses sit above the threshold and only add noise, so
    they are tallied separately.
    """
    rules = COUNTING_RULES if league == "nba" else CBB_RULES
    first = {name: collections.Counter() for name in rules}
    by_awarded = collections.Counter()
    n_games = n_wit = n_first = 0

    for rows in games_rows:
        n_games += 1
        wits = witnesses(rows, league)
        n_wit += len(wits)
        series_by_rule = {
            name: official_series(rows) if rule is None else foul_counts(rows, rule)
            for name, rule in rules.items()
        }

        seen = set()
        for w in sorted(wits, key=lambda w: (w["period"], w["seq"])):
            key = (w["period"], w["team"])
            if key in seen:
                continue
            seen.add(key)
            n_first += 1
            by_awarded[w["awarded"]] += 1
            for name in rules:
                first[name][count_before(series_by_rule[name], *key, w["seq"])] += 1

    print(f"{league}: {n_games} games, {n_wit} witnessed penalty fouls, "
          f"{n_first} first-in-period\n")
    print(f"  free throws awarded on a first witness: "
          f"{dict(by_awarded.most_common())}\n")
    best = None
    for name in rules:
        t = first[name]
        total = sum(t.values()) or 1
        mode, mode_n = t.most_common(1)[0] if t else (None, 0)
        share = 100 * mode_n / total
        print(f"  {name:20s} fouls before first witness: mode={mode} "
              f"({share:.0f}% of periods)")
        print(f"    {'  '.join(f'{k}:{v}' for k, v in sorted(t.items())[:14])}")
        if best is None or share > best[2]:
            best = (name, mode, share)
    print(f"\n  -> best rule: {best[0]}, threshold = foul #{best[1] + 1} "
          f"({best[2]:.0f}% agreement)")
    return best


def onsets(rows, rule, threshold):
    """When each team entered the penalty in each period.

    Returns {(period, team): clock_s} -- the clock on the foul that put them
    over. Teams that never got there are absent.
    """
    out = {}
    for key, events in foul_counts(rows, rule).items():
        for _seq, clock_s, count in events:
            if count >= threshold:
                out[key] = clock_s
                break
    return out


def score_track(rows):
    """Cumulative score carried forward, readable at any point in the game."""
    track = []
    home = away = 0
    for r in rows:
        if r["score_home"] is not None:
            home = r["score_home"]
        if r["score_away"] is not None:
            away = r["score_away"]
        track.append((r["period"], r["seq"], r["clock_s"], home, away))
    return track


def score_at(track, period, clock_s):
    """Total points on the board when `clock_s` remains in `period`."""
    best = (0, 0)
    for p, _seq, c, h, a in track:
        if p < period or (p == period and c is not None and c >= clock_s):
            best = (h, a)
        elif p > period:
            break
    return best


# --------------------------------------------------------------- production API

# Both thresholds are measured, not quoted. The share of a team's nth foul that
# produces free throws steps from 57% to 98.8% at the NBA's 5th, and from 44%
# to 86% at college's 7th -- so men's college still runs the 7th-foul 1-and-1.
PENALTY_THRESHOLD = {"nba": 5, "cbb": 7}
LATE_WINDOW_S = 120                     # the two-minute rule's window
LATE_THRESHOLD = 2                      # fouls inside it that draw the penalty


def _countable(st, league):
    if league == "nba":
        return not always_ft(st) and st not in OFFENSIVE
    return "Technical" not in st       # college fouls are untyped


def team_foul_series(rows, league="nba"):
    """Team foul count at each foul, preferring the feed's own number.

    The NBA states the count on about 70% of fouls and omits it on the rest,
    so a missing one is filled by incrementing the last known value. The count
    is authoritative and monotonic within a period, which makes the fill safe
    in a way that counting from scratch is not.
    """
    series = collections.defaultdict(list)
    running = collections.defaultdict(int)
    for r in rows:
        if not is_foul(r) or not r["team"]:
            continue
        st = subtype(r)
        key = (r["period"], r["team"])
        stated = official_count(r) if league == "nba" else None
        if stated is not None:
            running[key] = stated
        elif _countable(st, league):
            running[key] += 1
        else:
            continue
        series[key].append((r["seq"], r["clock_s"], running[key], st))
    return series


def penalty_onsets(rows, league="nba"):
    """When each team entered the penalty in each period.

    Two ways in, both validated against witnessed onsets: crossing the league
    threshold, or committing LATE_THRESHOLD fouls inside the last two minutes.
    Returns {(period, team): {"clock_s", "count", "via"}}.
    """
    threshold = PENALTY_THRESHOLD.get(league, 5)
    out = {}
    for key, events in team_foul_series(rows, league).items():
        late = 0
        for seq, clock_s, count, _st in events:
            if clock_s is not None and clock_s <= LATE_WINDOW_S:
                late += 1
            if count >= threshold:
                out[key] = {"clock_s": clock_s, "count": count, "via": "threshold"}
                break
            if late >= LATE_THRESHOLD:
                out[key] = {"clock_s": clock_s, "count": count, "via": "two_minute"}
                break
    return out


def nth_foul(rows, league, n):
    """Clock at each team's nth foul of a period -- the placebo anchor."""
    out = {}
    for key, events in team_foul_series(rows, league).items():
        for _seq, clock_s, count, _st in events:
            if count >= n:
                out[key] = clock_s
                break
    return out
