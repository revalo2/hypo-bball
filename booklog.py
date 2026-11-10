"""Record Polymarket order books and game state on one timeline. Reads only.

market_probe.py priced these markets before tip-off, which answers the wrong
half of the question: what matters for live betting is whether a 1c spread with
$3.4k at the touch survives the game starting. That cannot be reconstructed
afterwards -- Polymarket's price history bottoms out at 60-second buckets and
the per-market trade feed will not page backwards -- so it has to be recorded
live, which is the same reason poly_bot's live.py exists.

Quotes come over the CLOB websocket via poly_bot's BookStream: event-driven, so
a tick is stamped when the book actually changed rather than when we got round
to asking. ESPN is polled for score and clock, which is coarse, but game state
only needs to be right to the nearest few seconds to label a tick pre-game or
in-game.

**This places no orders and holds no keys.** It reads public endpoints and
writes a local database.

    python3 booklog.py --minutes 300        # record
    python3 booklog.py --analyze            # pre-game vs in-game, by market type
"""

import argparse
import collections
import datetime as dt
import json
import os
import re
import sqlite3
import statistics
import sys
import time

import live_feeds as lf

GAMMA = "https://gamma-api.polymarket.com"
DB = "data/books.db"
POLL_STATE_S = 20.0

# Per game, in priority order -- the full-game total is the market a signal
# would actually have to resolve to, the rest are there to see whether the
# granular books wake up once the game is live.
WANT = ["totals", "moneyline", "first_half_totals", "q1_totals", "q4_totals"]
MAX_TOKENS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, ended_at TEXT, league TEXT, tokens INTEGER
);
CREATE TABLE IF NOT EXISTS quote (
    session_id INTEGER, ts REAL, game_key TEXT, market_type TEXT, line REAL,
    token_id TEXT, bid REAL, ask REAL, spread_c REAL,
    bid_usd REAL, ask_usd REAL
);
CREATE TABLE IF NOT EXISTS state (
    session_id INTEGER, ts REAL, game_key TEXT, status TEXT,
    period INTEGER, clock TEXT, home_score INTEGER, away_score INTEGER
);
CREATE INDEX IF NOT EXISTS quote_sess ON quote (session_id, game_key, market_type);
CREATE INDEX IF NOT EXISTS state_sess ON state (session_id, game_key, ts);
"""

LINE = re.compile(r"(\d+\.?\d*)\s*$")


def connect(path=DB):
    # Works on a machine that has only these three files and a Python.
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def _nicks(title):
    """{'Bulls', 'Bucks'} from 'Bulls vs. Bucks' or 'Bulls vs. Bucks: O/U 240.5'."""
    head = title.split(":")[0]
    return frozenset(p.strip() for p in head.split(" vs. ") if p.strip())


def espn_games():
    """Today's NBA games keyed by team nicknames, so Polymarket can be matched."""
    sb = lf._json(f"{lf.ESPN_SITE}/basketball/nba/scoreboard")
    out = {}
    for e in sb.get("events", []):
        comp = e["competitions"][0]
        names = frozenset(c["team"]["name"] for c in comp["competitors"])
        out[names] = {"espn_id": e["id"], "short": e.get("shortName"),
                      "key": e.get("shortName")}
    return out


def discover():
    """Tokens to watch, matched to tonight's games."""
    games = espn_games()
    ev = lf._json(f"{GAMMA}/events", {"tag_slug": "nba", "closed": "false",
                                      "limit": 200}, ua="booklog/1.0")
    per_game = collections.defaultdict(lambda: collections.defaultdict(list))
    for e in ev:
        nicks = _nicks(e.get("title") or "")
        if nicks not in games:
            continue
        key = games[nicks]["key"]
        for m in e.get("markets") or []:
            t = m.get("sportsMarketType")
            if t in WANT and m.get("acceptingOrders"):
                per_game[key][t].append(m)

    watch = []
    for key, by_type in per_game.items():
        for t in WANT:
            ms = sorted(by_type.get(t, []), key=lambda m: -(m.get("liquidityNum") or 0))
            if not ms:
                continue
            m = ms[0]
            toks = json.loads(m.get("clobTokenIds") or "[]")
            if not toks:
                continue
            mline = LINE.search(str(m.get("question") or ""))
            watch.append({"game_key": key, "market_type": t, "token_id": toks[0],
                          "line": float(mline.group(1)) if mline else None,
                          "question": m.get("question")})
    # Keep the full-game totals and moneylines first if we have to truncate.
    watch.sort(key=lambda w: WANT.index(w["market_type"]))
    return watch[:MAX_TOKENS], games


def record(minutes):
    watch, games = discover()
    if not watch:
        print("no matched markets; nothing to record")
        return
    by_token = {w["token_id"]: w for w in watch}
    conn = connect()
    cur = conn.execute(
        "INSERT INTO session (started_at, league, tokens) VALUES (?, 'nba', ?)",
        (dt.datetime.now(dt.timezone.utc).isoformat(), len(watch)))
    sid = cur.lastrowid
    conn.commit()

    print(f"session {sid}: watching {len(watch)} tokens across "
          f"{len({w['game_key'] for w in watch})} games")
    for t in WANT:
        n = sum(1 for w in watch if w["market_type"] == t)
        if n:
            print(f"   {t:<22s} {n}")

    pending = collections.deque()
    stream = lf.BookStream(
        [w["token_id"] for w in watch],
        on_update=lambda tok, q: pending.append((tok, q)),
    ).start()

    deadline = time.time() + minutes * 60
    last_state = 0.0
    written = 0
    try:
        while time.time() < deadline:
            # Drain quotes first; the stream thread only appends.
            rows = []
            while pending:
                tok, q = pending.popleft()
                w = by_token.get(tok)
                if not w or q["best_bid"] is None or q["best_ask"] is None:
                    continue
                rows.append((sid, q["observed_at"], w["game_key"], w["market_type"],
                             w["line"], tok, q["best_bid"], q["best_ask"],
                             100 * (q["best_ask"] - q["best_bid"]),
                             q["best_bid"] * (q["bid_size"] or 0),
                             q["best_ask"] * (q["ask_size"] or 0)))
            if rows:
                conn.executemany(
                    "INSERT INTO quote VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
                conn.commit()
                written += len(rows)

            if time.time() - last_state > POLL_STATE_S:
                last_state = time.time()
                try:
                    sb = lf._json(f"{lf.ESPN_SITE}/basketball/nba/scoreboard")
                    srows, states = [], collections.Counter()
                    for e in sb.get("events", []):
                        comp = e["competitions"][0]
                        st = e["status"]
                        scores = {c["homeAway"]: c.get("score") for c in comp["competitors"]}
                        states[st["type"]["state"]] += 1
                        srows.append((sid, time.time(), e.get("shortName"),
                                      st["type"]["state"],
                                      st.get("period"), st.get("displayClock"),
                                      _int(scores.get("home")), _int(scores.get("away"))))
                    conn.executemany("INSERT INTO state VALUES (?,?,?,?,?,?,?,?)", srows)
                    conn.commit()
                    print(f"  [{dt.datetime.now().strftime('%H:%M:%S')}] "
                          f"quotes={written:<7d} games={dict(states)} "
                          f"ws={'up' if stream.connected else 'down'} "
                          f"msgs={stream.messages} reconnects={stream.reconnects}",
                          flush=True)
                except Exception as err:
                    print("  state poll failed:", str(err)[:80], flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\ninterrupted")
    finally:
        stream.stop()
        conn.execute("UPDATE session SET ended_at = ? WHERE id = ?",
                     (dt.datetime.now(dt.timezone.utc).isoformat(), sid))
        conn.commit()
        print(f"session {sid}: {written} quotes recorded")


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def analyze(session_id=None, min_quotes=20):
    """Pre-game against in-game, by market type.

    Balanced per game: each game's own median first, then the median across
    games. Medianing raw quote events instead would let one churning book
    dominate, and in-game books churn far harder than pre-game ones -- 258k
    in-game total quotes against 38k pre-game in the first session. That bias
    reported in-game full-game totals at 3.0c when the balanced figure is 4.0c,
    and it would get worse the more one-sided the traffic.
    """
    conn = connect()
    if session_id is None:
        session_id = (conn.execute("SELECT MAX(id) FROM session").fetchone() or [None])[0]
    if not session_id:
        print("no sessions recorded")
        return

    states = collections.defaultdict(list)
    for r in conn.execute("SELECT game_key, ts, status FROM state WHERE session_id=? "
                          "ORDER BY ts", (session_id,)):
        states[r["game_key"]].append((r["ts"], r["status"]))

    def status_at(game_key, ts):
        best = None
        for s_ts, st in states.get(game_key, []):
            if s_ts <= ts + 10:
                best = st
            else:
                break
        return best

    cell = collections.defaultdict(list)
    n = 0
    for r in conn.execute("SELECT * FROM quote WHERE session_id=?", (session_id,)):
        st = status_at(r["game_key"], r["ts"])
        if st not in ("pre", "in"):
            continue
        cell[(r["game_key"], r["market_type"], st)].append(
            (r["spread_c"], min(r["bid_usd"], r["ask_usd"])))
        n += 1

    per_market = collections.defaultdict(lambda: collections.defaultdict(list))
    for (_gk, t, st), rows in cell.items():
        if len(rows) < min_quotes:
            continue
        per_market[t][st].append((statistics.median(s for s, _ in rows),
                                  statistics.median(d for _, d in rows)))

    print(f"session {session_id}: {n} labelled quotes, "
          f"balanced across games\n")
    print(f"{'type':<22s} {'state':<5s} {'games':>6s} {'spread':>8s} {'$ at touch':>11s}")
    for t in WANT:
        for st in ("pre", "in"):
            rows = per_market[t].get(st) or []
            if not rows:
                continue
            print(f"{t:<22s} {st:<5s} {len(rows):>6d} "
                  f"{statistics.median(s for s, _ in rows):>7.1f}c "
                  f"${statistics.median(d for _, d in rows):>10,.0f}")
        print()


def depth_profile(session_id=None, min_quotes=20):
    """Live depth conditioned on score margin and on price.

    The flat in-game median hides the thing that matters for any buy-the-dip
    idea: whether liquidity shows up when a game swings. It does not. Depth
    falls as the deficit grows, and falls much harder as the price gets cheap,
    so the trade you most want to make is the one you can least place. The
    spread stays 1.0c throughout, which is why this has to be measured as
    dollars at the touch rather than width.
    """
    conn = connect()
    if session_id is None:
        session_id = (conn.execute("SELECT MAX(id) FROM session").fetchone() or [None])[0]
    if not session_id:
        print("no sessions recorded")
        return

    st = collections.defaultdict(list)
    for r in conn.execute("SELECT game_key, ts, status, home_score, away_score "
                          "FROM state WHERE session_id=? ORDER BY ts", (session_id,)):
        st[r["game_key"]].append((r["ts"], r["status"], r["home_score"], r["away_score"]))

    def state_at(gk, ts):
        best = None
        for row in st.get(gk, []):
            if row[0] <= ts + 10:
                best = row
            else:
                break
        return best

    def margin_bucket(m):
        a = abs(m)
        return "0-5" if a <= 5 else "6-11" if a <= 11 else "12-19" if a <= 19 else "20+"

    def price_bucket(mid):
        for hi, label in ((.15, "<0.15"), (.30, "0.15-0.30"), (.70, "0.30-0.70"),
                          (.85, "0.70-0.85")):
            if mid < hi:
                return label
        return ">=0.85"

    by_margin = collections.defaultdict(lambda: collections.defaultdict(list))
    by_price = collections.defaultdict(list)
    n = 0
    for r in conn.execute("SELECT * FROM quote WHERE session_id=? "
                          "AND market_type='moneyline'", (session_id,)):
        s = state_at(r["game_key"], r["ts"])
        if not s or s[1] != "in" or s[2] is None or s[3] is None:
            continue
        touch = min(r["bid_usd"], r["ask_usd"])
        by_margin[margin_bucket(s[2] - s[3])][r["game_key"]].append((r["spread_c"], touch))
        by_price[price_bucket((r["bid"] + r["ask"]) / 2)].append((r["spread_c"], touch))
        n += 1

    print(f"in-game moneyline quotes with score state: {n:,}\n")
    print("BY SCORE MARGIN -- a buy-the-dip trigger lives at 12+")
    print(f"{'|margin|':<11s} {'games':>6s} {'spread':>8s} {'$ at touch':>11s}")
    for b in ("0-5", "6-11", "12-19", "20+"):
        games = [(statistics.median(x for x, _ in v), statistics.median(d for _, d in v))
                 for v in by_margin.get(b, {}).values() if len(v) >= min_quotes]
        if games:
            print(f"{b:<11s} {len(games):>6d} "
                  f"{statistics.median(x for x, _ in games):>7.1f}c "
                  f"${statistics.median(d for _, d in games):>10,.0f}")

    print("\nBY PRICE -- buying a dip means buying a cheap token")
    print(f"{'mid':<12s} {'quotes':>9s} {'spread':>8s} {'$ at touch':>11s}")
    for b in ("<0.15", "0.15-0.30", "0.30-0.70", "0.70-0.85", ">=0.85"):
        v = by_price.get(b) or []
        if len(v) >= 50:
            print(f"{b:<12s} {len(v):>9,d} "
                  f"{statistics.median(x for x, _ in v):>7.1f}c "
                  f"${statistics.median(d for _, d in v):>10,.0f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=300)
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--session", type=int)
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--depth", action="store_true")
    a = ap.parse_args()
    if a.analyze:
        analyze(a.session)
    elif a.depth:
        depth_profile(a.session)
    elif a.discover:
        w, g = discover()
        print(f"matched {len({x['game_key'] for x in w})} games, {len(w)} tokens")
        for x in w[:20]:
            print(f"   {x['game_key']:<10s} {x['market_type']:<22s} "
                  f"line={x['line']}  {str(x['question'])[:46]}")
    else:
        record(a.minutes)
