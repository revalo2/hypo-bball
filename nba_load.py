"""Pull NBA play-by-play into the local store, one season at a time.

stats.nba.com rate-limits aggressively and fails intermittently rather than
cleanly, so every call is paced and retried, and a game that still will not
load is skipped with a note instead of killing the run. Re-running resumes:
games already in the database are not re-fetched.

    python nba_load.py 2024-25 2023-24
"""

import re
import sys
import time

import pbp_db

PACE_S = 0.7          # between calls; below ~0.5 the endpoint starts 429ing
RETRIES = 4

CLOCK = re.compile(r"PT(\d+)M([\d.]+)S")


def clock_seconds(raw):
    """'PT09M11.00S' -> 551.0 seconds remaining in the period."""
    if not raw:
        return None
    m = CLOCK.match(raw)
    if not m:
        return None
    return int(m.group(1)) * 60 + float(m.group(2))


def _retry(fn, what):
    for attempt in range(RETRIES):
        try:
            return fn()
        except Exception as err:
            if attempt == RETRIES - 1:
                print(f"    give up on {what}: {str(err)[:90]}", flush=True)
                return None
            time.sleep(1.5 * (attempt + 1))
    return None


def season_games(season):
    """Every regular-season game, with home/away resolved from the matchup string."""
    from nba_api.stats.endpoints import leaguegamelog

    gl = _retry(
        lambda: leaguegamelog.LeagueGameLog(
            season=season, season_type_all_star="Regular Season", timeout=90
        ).get_data_frames()[0],
        f"game log {season}",
    )
    if gl is None:
        return []

    by_game = {}
    for row in gl.to_dict("records"):
        g = by_game.setdefault(row["GAME_ID"], {"date": row["GAME_DATE"]})
        # "CHI vs. MIA" is the home side's row; "MIA @ CHI" is the away side's.
        if " vs. " in row["MATCHUP"]:
            g["home"], g["home_score"] = row["TEAM_ABBREVIATION"], row["PTS"]
        else:
            g["away"], g["away_score"] = row["TEAM_ABBREVIATION"], row["PTS"]

    out = []
    for gid, g in sorted(by_game.items()):
        if "home" not in g or "away" not in g:
            continue                      # half a game in the log is not usable
        out.append({"game_id": gid, "league": "nba", "season": season,
                    "game_date": g["date"], "home": g["home"], "away": g["away"],
                    "home_score": g["home_score"], "away_score": g["away_score"]})
    return out


def game_pbp(game_id):
    from nba_api.stats.endpoints import playbyplayv3

    df = _retry(
        lambda: playbyplayv3.PlayByPlayV3(game_id=game_id, timeout=90).get_data_frames()[0],
        f"pbp {game_id}",
    )
    if df is None or df.empty:
        return None

    rows = []
    for i, r in enumerate(df.to_dict("records")):
        made = None
        if r.get("isFieldGoal") or str(r.get("actionType", "")) == "Free Throw":
            result = str(r.get("shotResult") or "")
            made = 1 if result == "Made" else (0 if result == "Missed" else None)
        rows.append({
            "game_id": game_id,
            # Feed order, not actionNumber -- that repeats within a game.
            "seq": i,
            "period": int(r.get("period") or 0),
            "clock_s": clock_seconds(r.get("clock")),
            "team": (r.get("teamTricode") or "") or None,
            "player": (r.get("playerName") or "") or None,
            "action": r.get("actionType") or None,
            "subtype": (r.get("subType") or "") or None,
            "description": r.get("description") or None,
            "score_home": _int(r.get("scoreHome")),
            "score_away": _int(r.get("scoreAway")),
            "shot_value": _int(r.get("shotValue")),
            "shot_made": made,
        })
    return rows


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def load_season(conn, season):
    games = season_games(season)
    print(f"{season}: {len(games)} games in the log", flush=True)
    done = skipped = 0
    for i, g in enumerate(games, 1):
        if pbp_db.have_game(conn, g["game_id"]):
            skipped += 1
            continue
        rows = game_pbp(g["game_id"])
        time.sleep(PACE_S)
        if not rows:
            continue
        g["periods"] = max(r["period"] for r in rows)
        pbp_db.save_game(conn, g, rows)
        done += 1
        if done % 25 == 0:
            print(f"  {season} {i}/{len(games)}  loaded={done} cached={skipped}", flush=True)
    print(f"{season}: done, {done} loaded, {skipped} already had", flush=True)


if __name__ == "__main__":
    seasons = sys.argv[1:] or ["2024-25"]
    conn = pbp_db.connect("data/pbp.db")
    for s in seasons:
        load_season(conn, s)
