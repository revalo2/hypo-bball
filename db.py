"""SQLite persistence: daily snapshots, consensus history, paper trades.

Every table except paper_trades is keyed by run_date, so each run appends a
new snapshot rather than overwriting. Re-running on the same day replaces
that day's rows, which makes runs idempotent.
"""

import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_date    TEXT PRIMARY KEY,
    started_at  TEXT,
    finished_at TEXT,
    window      TEXT,
    top_n       INTEGER
);

CREATE TABLE IF NOT EXISTS leaderboard (
    run_date TEXT,
    rank     INTEGER,
    wallet   TEXT,
    name     TEXT,
    pnl      REAL,
    PRIMARY KEY (run_date, wallet)
);

CREATE TABLE IF NOT EXISTS positions (
    run_date      TEXT,
    wallet        TEXT,
    asset         TEXT,
    condition_id  TEXT,
    title         TEXT,
    slug          TEXT,
    event_slug    TEXT,
    outcome       TEXT,
    outcome_index INTEGER,
    size          REAL,
    avg_price     REAL,
    cur_price     REAL,
    current_value REAL,
    cash_pnl      REAL,
    end_date      TEXT,
    PRIMARY KEY (run_date, wallet, asset)
);

CREATE TABLE IF NOT EXISTS markets (
    condition_id       TEXT PRIMARY KEY,
    question           TEXT,
    slug               TEXT,
    is_sports          INTEGER,
    sports_market_type TEXT,
    closed             INTEGER,
    end_date           TEXT,
    outcome_prices     TEXT,
    fetched_at         TEXT
);

CREATE TABLE IF NOT EXISTS consensus (
    run_date      TEXT,
    asset         TEXT,
    condition_id  TEXT,
    title         TEXT,
    slug          TEXT,
    event_slug    TEXT,
    outcome       TEXT,
    outcome_index INTEGER,
    trader_count  INTEGER,
    total_value   REAL,
    avg_entry     REAL,
    cur_price     REAL,
    end_date      TEXT,
    is_sports     INTEGER,
    is_new        INTEGER,
    contested     INTEGER,
    traders       TEXT,
    PRIMARY KEY (run_date, asset)
);

CREATE TABLE IF NOT EXISTS flow (
    run_date      TEXT,
    asset         TEXT,
    condition_id  TEXT,
    title         TEXT,
    slug          TEXT,
    event_slug    TEXT,
    outcome       TEXT,
    outcome_index INTEGER,
    trader_count  INTEGER,
    total_value   REAL,
    avg_entry     REAL,
    cur_price     REAL,
    end_date      TEXT,
    is_sports     INTEGER,
    contested     INTEGER,
    systematic    INTEGER,
    fill_count    INTEGER,
    last_ts       INTEGER,
    game_start    REAL,
    started       INTEGER,
    traders       TEXT,
    PRIMARY KEY (run_date, asset)
);

CREATE TABLE IF NOT EXISTS paper_trades (
    asset         TEXT PRIMARY KEY,
    condition_id  TEXT,
    title         TEXT,
    slug          TEXT,
    outcome       TEXT,
    outcome_index INTEGER,
    is_sports     INTEGER,
    opened_date   TEXT,
    entry_price   REAL,
    stake         REAL,
    shares        REAL,
    status        TEXT,
    trader_count  INTEGER,
    last_price    REAL,
    last_marked   TEXT,
    resolved_date TEXT,
    payout        REAL,
    pnl           REAL
);

CREATE TABLE IF NOT EXISTS live_session (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    league     TEXT,
    jump       REAL,
    mode       TEXT,
    started_at TEXT,
    ended_at   TEXT
);

CREATE TABLE IF NOT EXISTS live_tick (
    session_id  INTEGER,
    game_id     TEXT,
    token_id    TEXT,
    observed_at REAL,
    best_bid    REAL,
    best_ask    REAL,
    mid         REAL,
    spread      REAL,
    bid_size    REAL,
    ask_size    REAL
);

CREATE TABLE IF NOT EXISTS live_spike (
    session_id   INTEGER,
    game_id      TEXT,
    token_id     TEXT,
    play_id      TEXT,
    observed_at  REAL,
    wallclock_ts REAL,
    home_win_pct REAL,
    delta        REAL,
    scoring      INTEGER,
    best_bid     REAL,
    best_ask     REAL,
    mid          REAL,
    text         TEXT
);

CREATE TABLE IF NOT EXISTS live_order (
    session_id INTEGER,
    ts         REAL,
    token_id   TEXT,
    label      TEXT,
    side       TEXT,
    mode       TEXT,
    price      REAL,
    shares     REAL,
    usd        REAL,
    pnl        REAL,
    reason     TEXT,
    status     TEXT
);

CREATE INDEX IF NOT EXISTS idx_tick_lookup ON live_tick(session_id, token_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_consensus_date ON consensus(run_date);
CREATE INDEX IF NOT EXISTS idx_flow_date ON flow(run_date);
CREATE INDEX IF NOT EXISTS idx_positions_date ON positions(run_date);
CREATE INDEX IF NOT EXISTS idx_paper_status  ON paper_trades(status);
"""


def connect(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn):
    """Add columns introduced after a database was first created."""
    for table, column, decl in (("consensus", "contested", "INTEGER"),
                                ("flow", "game_start", "REAL"),
                                ("flow", "started", "INTEGER")):
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    conn.commit()


def start_run(conn, run_date, started_at, window, top_n):
    """Clear any existing rows for this date so a re-run is idempotent."""
    for table in ("leaderboard", "positions", "consensus", "flow"):
        conn.execute(f"DELETE FROM {table} WHERE run_date = ?", (run_date,))
    conn.execute(
        "INSERT OR REPLACE INTO runs (run_date, started_at, window, top_n) VALUES (?,?,?,?)",
        (run_date, started_at, window, top_n),
    )
    conn.commit()


def finish_run(conn, run_date, finished_at):
    conn.execute("UPDATE runs SET finished_at = ? WHERE run_date = ?", (finished_at, run_date))
    conn.commit()


def save_leaderboard(conn, run_date, traders):
    conn.executemany(
        "INSERT OR REPLACE INTO leaderboard (run_date, rank, wallet, name, pnl) VALUES (?,?,?,?,?)",
        [(run_date, t["rank"], t["wallet"], t["name"], t["pnl"]) for t in traders],
    )
    conn.commit()


def save_positions(conn, run_date, wallet, rows):
    conn.executemany(
        """INSERT OR REPLACE INTO positions
           (run_date, wallet, asset, condition_id, title, slug, event_slug, outcome,
            outcome_index, size, avg_price, cur_price, current_value, cash_pnl, end_date)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                run_date, wallet, r.get("asset"), r.get("conditionId"), r.get("title"),
                r.get("slug"), r.get("eventSlug"), r.get("outcome"), r.get("outcomeIndex"),
                float(r.get("size") or 0), float(r.get("avgPrice") or 0),
                float(r.get("curPrice") or 0), float(r.get("currentValue") or 0),
                float(r.get("cashPnl") or 0), r.get("endDate"),
            )
            for r in rows
        ],
    )
    conn.commit()


def save_markets(conn, markets, fetched_at):
    import polymarket

    conn.executemany(
        """INSERT OR REPLACE INTO markets
           (condition_id, question, slug, is_sports, sports_market_type,
            closed, end_date, outcome_prices, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        [
            (
                cid, m.get("question"), m.get("slug"),
                int(polymarket.is_sports(m)), m.get("sportsMarketType"),
                int(bool(m.get("closed"))), m.get("endDate"),
                json.dumps(m.get("outcomePrices")), fetched_at,
            )
            for cid, m in markets.items()
        ],
    )
    conn.commit()


def save_consensus(conn, run_date, rows):
    conn.executemany(
        """INSERT OR REPLACE INTO consensus
           (run_date, asset, condition_id, title, slug, event_slug, outcome, outcome_index,
            trader_count, total_value, avg_entry, cur_price, end_date, is_sports, is_new,
            contested, traders)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                run_date, r["asset"], r["condition_id"], r["title"], r["slug"], r["event_slug"],
                r["outcome"], r["outcome_index"], r["trader_count"], r["total_value"],
                r["avg_entry"], r["cur_price"], r["end_date"], int(r["is_sports"]),
                int(r["is_new"]), int(r.get("contested", False)), json.dumps(r["traders"]),
            )
            for r in rows
        ],
    )
    conn.commit()


def save_flow(conn, run_date, rows):
    conn.executemany(
        """INSERT OR REPLACE INTO flow
           (run_date, asset, condition_id, title, slug, event_slug, outcome, outcome_index,
            trader_count, total_value, avg_entry, cur_price, end_date, is_sports,
            contested, systematic, started, fill_count, last_ts, game_start, traders)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                run_date, r["asset"], r["condition_id"], r["title"], r["slug"], r["event_slug"],
                r["outcome"], r["outcome_index"], r["trader_count"], r["total_value"],
                r["avg_entry"], r["cur_price"], r["end_date"], int(r["is_sports"]),
                int(r["contested"]), int(r["systematic"]), int(r["started"]),
                r["fill_count"], r["last_ts"], r.get("game_start"), json.dumps(r["traders"]),
            )
            for r in rows
        ],
    )
    conn.commit()


def previous_consensus_assets(conn, run_date):
    """Assets flagged on the most recent run before run_date, for the 'new today' diff."""
    prior = conn.execute(
        "SELECT MAX(run_date) AS d FROM consensus WHERE run_date < ?", (run_date,)
    ).fetchone()["d"]
    if not prior:
        return set(), None

    rows = conn.execute("SELECT asset FROM consensus WHERE run_date = ?", (prior,)).fetchall()
    return {r["asset"] for r in rows}, prior


def open_paper_trade(conn, trade):
    """Record a hypothetical stake. Ignored if this outcome was already opened."""
    cur = conn.execute(
        """INSERT OR IGNORE INTO paper_trades
           (asset, condition_id, title, slug, outcome, outcome_index, is_sports,
            opened_date, entry_price, stake, shares, status, trader_count,
            last_price, last_marked)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,'OPEN',?,?,?)""",
        (
            trade["asset"], trade["condition_id"], trade["title"], trade["slug"],
            trade["outcome"], trade["outcome_index"], int(trade["is_sports"]),
            trade["opened_date"], trade["entry_price"], trade["stake"], trade["shares"],
            trade["trader_count"], trade["entry_price"], trade["opened_date"],
        ),
    )
    conn.commit()
    return cur.rowcount > 0


def open_paper_trades(conn):
    return conn.execute("SELECT * FROM paper_trades WHERE status = 'OPEN'").fetchall()


def all_paper_trades(conn):
    return conn.execute(
        "SELECT * FROM paper_trades ORDER BY opened_date DESC, title"
    ).fetchall()


def mark_paper_trade(conn, asset, last_price, marked_on):
    conn.execute(
        "UPDATE paper_trades SET last_price = ?, last_marked = ? WHERE asset = ? AND status = 'OPEN'",
        (last_price, marked_on, asset),
    )


def settle_paper_trade(conn, asset, status, resolved_date, payout, pnl, exit_price):
    conn.execute(
        """UPDATE paper_trades
           SET status = ?, resolved_date = ?, payout = ?, pnl = ?, last_price = ?, last_marked = ?
           WHERE asset = ?""",
        (status, resolved_date, payout, pnl, exit_price, resolved_date, asset),
    )


# --------------------------------------------------------------- live session

def start_live_session(conn, league, jump, mode):
    cur = conn.execute(
        "INSERT INTO live_session (league, jump, mode, started_at) VALUES (?,?,?,?)",
        (league, jump, mode, _now()))
    conn.commit()
    return cur.lastrowid


def end_live_session(conn, session_id):
    conn.execute("UPDATE live_session SET ended_at = ? WHERE id = ?", (_now(), session_id))
    conn.commit()


def save_live_tick(conn, session_id, game_id, token_id, b):
    conn.execute(
        """INSERT INTO live_tick (session_id, game_id, token_id, observed_at,
           best_bid, best_ask, mid, spread, bid_size, ask_size)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (session_id, game_id, token_id, b["observed_at"], b["best_bid"], b["best_ask"],
         b["mid"], b["spread"], b["bid_size"], b["ask_size"]))
    conn.commit()


def save_live_spike(conn, session_id, game_id, token_id, s, book):
    conn.execute(
        """INSERT INTO live_spike (session_id, game_id, token_id, play_id, observed_at,
           wallclock_ts, home_win_pct, delta, scoring, best_bid, best_ask, mid, text)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (session_id, game_id, token_id, s["play_id"], s["observed_at"],
         s["wallclock_ts"], s["home_win_pct"], s["delta"], int(s["scoring"]),
         book.get("best_bid"), book.get("best_ask"), book.get("mid"), s["text"]))
    conn.commit()


def save_live_order(conn, session_id, o):
    conn.execute(
        """INSERT INTO live_order (session_id, ts, token_id, label, side, mode,
           price, shares, usd, pnl, reason, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (session_id, o["ts"], o["token_id"], o.get("label"), o["side"], o["mode"],
         o["price"], o["shares"], o["usd"], o.get("pnl"), o.get("reason"), o.get("status")))
    conn.commit()


def live_spikes(conn, include_flagged=False):
    """Recorded spikes, excluding sessions flagged as contaminated.

    Session modes carry a suffix when a bug made their data untrustworthy, so a
    bad night stays on disk for inspection without silently polluting results.
    """
    sql = """SELECT sp.* FROM live_spike sp
             JOIN live_session s ON s.id = sp.session_id"""
    if not include_flagged:
        sql += " WHERE s.mode NOT LIKE '%BUGGY%'"
    sql += " ORDER BY sp.observed_at"
    return conn.execute(sql).fetchall()


def live_ticks_around(conn, session_id, token_id, t0, t1):
    return conn.execute(
        """SELECT * FROM live_tick WHERE session_id = ? AND observed_at BETWEEN ? AND ?
           ORDER BY observed_at""", (session_id, t0, t1)).fetchall()


def _now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
