"""Pull men's college play-by-play from ESPN into the local store.

Not via cbbpy: it returns an empty frame for dates that plainly have games
(132 D1 games on 2026-02-14), so its scrape is broken against ESPN as it
stands now. ESPN's own endpoints work and poly_bot already talks to them.

Two things about this feed shape everything downstream:

1. Every foul is typed `PersonalFoul`. There is no shooting / loose ball /
   offensive distinction, so a shooting foul and a bonus foul look identical.
   The only way to tell them apart is position: a foul that follows a shot
   attempt by the fouled team at the same clock reading is probably on the
   shot.

2. Missed free throws are not in the feed at all -- only `MadeFreeThrow`.
   A trip that went 1-of-2 shows one row and its partner is simply missing,
   and a trip where everything missed leaves no trace. The row text says
   "free throw 1 of 2", so how many were AWARDED survives even when the
   attempts do not; that is what bonus detection keys on. Scores are carried
   on every play, so points are still right -- it is attempt visibility that
   is lossy, which delays a detected onset but never invents one.

    python cbb_load.py 2025-11-03 2026-04-06
"""

import datetime as dt
import re
import sys
import time

import live_feeds as lf
import pbp_db

SPORT = "basketball/mens-college-basketball"
PACE_S = 0.35
RETRIES = 3
D1_GROUP = 50          # ESPN's group id for Division I

CLOCK = re.compile(r"^(\d+):(\d\d)$")
FT_OF = re.compile(r"free throw (\d+) of (\d+)", re.I)


def clock_seconds(display):
    """'17:07' -> 1027.0 seconds remaining in the half."""
    if not display:
        return None
    m = CLOCK.match(display.strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def free_throws_awarded(text):
    """How many shots this trip was awarded, from 'free throw 1 of 2'."""
    m = FT_OF.search(text or "")
    return int(m.group(2)) if m else None


def _retry(fn, what):
    for attempt in range(RETRIES):
        try:
            return fn()
        except Exception as err:
            if attempt == RETRIES - 1:
                print(f"    give up on {what}: {str(err)[:90]}", flush=True)
                return None
            time.sleep(1.0 * (attempt + 1))
    return None


def games_on(date_str):
    """Completed D1 games on a date, with the team-id -> abbreviation map."""
    sb = _retry(
        lambda: lf._json(f"{lf.ESPN_SITE}/{SPORT}/scoreboard",
                         {"dates": date_str.replace("-", ""),
                          "groups": D1_GROUP, "limit": 400}),
        f"scoreboard {date_str}",
    )
    if not sb:
        return []

    out = []
    for e in sb.get("events", []):
        if e["status"]["type"]["state"] != "post":
            continue                            # only finished games
        comp = e["competitions"][0]
        teams, side = {}, {}
        for c in comp["competitors"]:
            abbr = (c["team"].get("abbreviation") or c["team"].get("id"))
            teams[c["team"]["id"]] = abbr
            side[c["homeAway"]] = abbr
            if c["homeAway"] == "home":
                home_score = _int(c.get("score"))
            else:
                away_score = _int(c.get("score"))
        if "home" not in side or "away" not in side:
            continue
        out.append({"game": {"game_id": f"cbb-{e['id']}", "league": "cbb",
                             "season": season_of(date_str), "game_date": date_str,
                             "home": side["home"], "away": side["away"],
                             "home_score": home_score, "away_score": away_score},
                    "espn_id": e["id"], "teams": teams})
    return out


def season_of(date_str):
    """A November game belongs to the season named for the following spring."""
    y, m = int(date_str[:4]), int(date_str[5:7])
    start = y if m >= 7 else y - 1
    return f"{start}-{str(start + 1)[2:]}"


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def game_pbp(espn_id, game_id, teams):
    s = _retry(
        lambda: lf._json(f"{lf.ESPN_WEB}/{SPORT}/summary", {"event": espn_id}),
        f"summary {espn_id}",
    )
    if not s:
        return None
    plays = s.get("plays") or []
    if not plays:
        return None

    rows = []
    for i, p in enumerate(plays):
        raw = (p.get("type") or {}).get("text") or ""
        text = p.get("text") or ""
        if "FreeThrow" in raw or "Free Throw" in raw:
            action = "Free Throw"
        elif "Foul" in raw:
            action = "Foul"
        elif p.get("shootingPlay"):
            action = "Made Shot" if p.get("scoringPlay") else "Missed Shot"
        else:
            action = raw or None

        rows.append({
            "game_id": game_id,
            "seq": i,
            "period": int((p.get("period") or {}).get("number") or 0),
            "clock_s": clock_seconds((p.get("clock") or {}).get("displayValue")),
            "team": teams.get((p.get("team") or {}).get("id")),
            "player": None,
            "action": action,
            "subtype": raw or None,
            "description": text or None,
            "score_home": _int(p.get("homeScore")),
            "score_away": _int(p.get("awayScore")),
            "shot_value": _int(p.get("scoreValue")),
            "shot_made": 1 if p.get("scoringPlay") else (0 if p.get("shootingPlay") else None),
        })
    return rows


def load_range(conn, start, end):
    d0 = dt.date.fromisoformat(start)
    d1 = dt.date.fromisoformat(end)
    day = d0
    loaded = cached = empty = 0
    while day <= d1:
        ds = day.isoformat()
        entries = games_on(ds)
        time.sleep(PACE_S)
        for ent in entries:
            gid = ent["game"]["game_id"]
            if pbp_db.have_game(conn, gid):
                cached += 1
                continue
            rows = game_pbp(ent["espn_id"], gid, ent["teams"])
            time.sleep(PACE_S)
            if not rows:
                empty += 1
                continue
            ent["game"]["periods"] = max(r["period"] for r in rows)
            pbp_db.save_game(conn, ent["game"], rows)
            loaded += 1
        print(f"  {ds}: {len(entries)} final  | total loaded={loaded} "
              f"cached={cached} empty={empty}", flush=True)
        day += dt.timedelta(days=1)
    print(f"done: {loaded} loaded, {cached} already had, {empty} with no plays", flush=True)


if __name__ == "__main__":
    start, end = (sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 else ("2026-01-01", "2026-01-07")
    conn = pbp_db.connect("data/pbp.db")
    load_range(conn, start, end)
