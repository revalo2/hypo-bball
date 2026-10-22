"""Local store for play-by-play, so a season is pulled once and never again.

Both leagues land in the same two tables. The feeds disagree about almost
everything -- NBA gives typed actions with a team tricode, ESPN gives a prose
string -- so the loaders normalise into these columns and nothing downstream
needs to know where a row came from.

`clock_s` is seconds remaining in the period, not elapsed. Every feed reports
the clock that way and the bonus question is always "how much is left", so
converting once here saves converting everywhere else.
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    game_id     TEXT PRIMARY KEY,
    league      TEXT NOT NULL,          -- 'nba' | 'cbb'
    season      TEXT NOT NULL,
    game_date   TEXT,
    home        TEXT,
    away        TEXT,
    home_score  INTEGER,
    away_score  INTEGER,
    periods     INTEGER,                -- 4 for regulation NBA, 2 for CBB halves
    pbp_rows    INTEGER DEFAULT 0,
    loaded_at   TEXT
);

CREATE TABLE IF NOT EXISTS pbp (
    game_id     TEXT NOT NULL,
    seq         INTEGER NOT NULL,       -- order within the game, as the feed gave it
    period      INTEGER NOT NULL,
    clock_s     REAL,                   -- seconds REMAINING in the period
    team        TEXT,                   -- tricode of the team the action belongs to
    player      TEXT,
    action      TEXT,                   -- 'Foul' | 'Free Throw' | 'Made Shot' | ...
    subtype     TEXT,                   -- 'Shooting' | 'Personal' | 'Loose Ball' | ...
    description TEXT,
    score_home  INTEGER,
    score_away  INTEGER,
    shot_value  INTEGER,
    shot_made   INTEGER,                -- 1 made, 0 missed, NULL not a shot
    PRIMARY KEY (game_id, seq)
);

CREATE INDEX IF NOT EXISTS pbp_game_period ON pbp (game_id, period, seq);
CREATE INDEX IF NOT EXISTS pbp_action ON pbp (action);
CREATE INDEX IF NOT EXISTS games_league_season ON games (league, season);
"""


def connect(path="data/pbp.db"):
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")      # the loader writes while studies read
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def have_game(conn, game_id):
    row = conn.execute(
        "SELECT pbp_rows FROM games WHERE game_id = ? AND pbp_rows > 0", (game_id,)
    ).fetchone()
    return row is not None


def loaded_games(conn, league, season=None):
    sql = "SELECT game_id FROM games WHERE league = ? AND pbp_rows > 0"
    args = [league]
    if season:
        sql += " AND season = ?"
        args.append(season)
    return [r["game_id"] for r in conn.execute(sql, args)]


def save_game(conn, game, rows):
    """One game and its play-by-play, replacing any earlier copy."""
    conn.execute("DELETE FROM pbp WHERE game_id = ?", (game["game_id"],))
    conn.executemany(
        """INSERT INTO pbp (game_id, seq, period, clock_s, team, player, action,
                            subtype, description, score_home, score_away,
                            shot_value, shot_made)
           VALUES (:game_id, :seq, :period, :clock_s, :team, :player, :action,
                   :subtype, :description, :score_home, :score_away,
                   :shot_value, :shot_made)""",
        rows,
    )
    conn.execute(
        """INSERT INTO games (game_id, league, season, game_date, home, away,
                              home_score, away_score, periods, pbp_rows, loaded_at)
           VALUES (:game_id, :league, :season, :game_date, :home, :away,
                   :home_score, :away_score, :periods, :pbp_rows,
                   datetime('now'))
           ON CONFLICT(game_id) DO UPDATE SET
               pbp_rows = excluded.pbp_rows, loaded_at = excluded.loaded_at,
               home_score = excluded.home_score, away_score = excluded.away_score,
               periods = excluded.periods""",
        {**game, "pbp_rows": len(rows)},
    )
    conn.commit()


def period_rows(conn, game_id):
    return conn.execute(
        "SELECT * FROM pbp WHERE game_id = ? ORDER BY period, seq", (game_id,)
    ).fetchall()
