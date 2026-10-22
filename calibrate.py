"""Print the derived bonus rule for a league. See bonus.calibrate()."""

import sys

import bonus
import pbp_db


def main(league="nba", season=None, limit=None):
    conn = pbp_db.connect("data/pbp.db")
    ids = pbp_db.loaded_games(conn, league, season)
    if limit:
        ids = ids[:limit]
    if not ids:
        print(f"no {league} games loaded yet")
        return
    rows = (pbp_db.period_rows(conn, gid) for gid in ids)
    bonus.calibrate(rows, league)


if __name__ == "__main__":
    league = sys.argv[1] if len(sys.argv) > 1 else "nba"
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
    main(league, limit=limit)
