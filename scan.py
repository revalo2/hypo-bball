"""Scan Kalshi and Polymarket US for NBA moneyline arbs. Reads only.

The question this answers before any execution code exists: how often does a
pair of opposite contracts across the two venues cost less than $1 after
fees, with how much size behind it, and for how long? Same lesson as
booklog.py -- price the market before building on it.

    python3 scan.py                          # one snapshot, printed
    python3 scan.py --record --minutes 600   # record to data/arb.db
    python3 scan.py --analyze                # what the recording shows

With ODDS_API_KEY set, sportsbook lines are pulled as a fair-value reference
(see odds.py) and the analysis adds a section on one-legged value. That is a
different and riskier trade than the arb, and is reported separately.

**This places no orders and holds no exchange keys.**
"""

import argparse
import collections
import datetime as dt
import json
import math
import os
import sqlite3
import statistics
import sys
import time
from zoneinfo import ZoneInfo

import arb
import odds
import venues

DB = "data/arb.db"
ET = ZoneInfo("America/New_York")

SCHEMA = """
CREATE TABLE IF NOT EXISTS game (
    key TEXT PRIMARY KEY, date TEXT, away TEXT, home TEXT, start TEXT,
    kalshi_ref TEXT, pmus_ref TEXT, kalshi_rules TEXT, pmus_rules TEXT
);
CREATE TABLE IF NOT EXISTS cycle (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL);
-- Raw ladders, so the analysis can be re-run at other fee rates.
CREATE TABLE IF NOT EXISTS book (
    cycle INTEGER, game TEXT, venue TEXT, team TEXT, levels TEXT
);
CREATE TABLE IF NOT EXISTS pair (
    cycle INTEGER, game TEXT, live INTEGER, venue_a TEXT, venue_b TEXT,
    gross REAL, top_edge REAL, contracts REAL, cost REAL, profit REAL
);
-- When each venue's books for a game were true (fetch time less cache age).
CREATE TABLE IF NOT EXISTS quote (cycle INTEGER, game TEXT, venue TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS fair (
    ts REAL, game TEXT, team TEXT, p REAL, source TEXT, books INTEGER
);
CREATE INDEX IF NOT EXISTS pair_game ON pair(game, venue_a, venue_b, cycle);
CREATE INDEX IF NOT EXISTS book_cycle ON book(cycle);
"""


def horizon(days):
    today = dt.datetime.now(ET).date()
    return {(today + dt.timedelta(d)).isoformat() for d in range(days)}


def snapshot(dates):
    """Fetch every venue and group by game. Games only one venue lists are
    dropped: there is no pair to make."""
    per_venue = {}
    for name, fn in venues.VENUES.items():
        try:
            per_venue[name] = fn(dates)
        except Exception as e:                       # a venue outage is not fatal
            print(f"  {name}: {e}", file=sys.stderr)
            per_venue[name] = {}
    keys = set.intersection(*(set(g) for g in per_venue.values())) if per_venue else set()
    return {k: {v: per_venue[v][k] for v in per_venue} for k in sorted(keys)}


def start_of(games):
    return next((g.start for g in games.values() if g.start), None)


def is_live(games, now=None):
    s = start_of(games)
    if not s:
        return 0
    now = now or dt.datetime.now(dt.timezone.utc)
    return int(now >= dt.datetime.fromisoformat(s.replace("Z", "+00:00")))


# ------------------------------------------------------------------ print

def show(snap, theta, fair):
    print(f"{'game':<22}{'state':<6}{'pair (A / B)':<18}{'px A':>6}{'px B':>6}"
          f"{'gross':>7}{'net':>7}{'size':>8}{'profit':>8}")
    for key, games in snap.items():
        best = max((r for r in arb.pairs(games, theta)
                    if not r["venue_a"] == r["venue_b"] == "pmus"),
                   key=lambda r: r["top_edge"])
        state = "LIVE" if is_live(games) else "pre"
        print(f"{key:<22}{state:<6}{best['venue_a'] + ' / ' + best['venue_b']:<18}"
              f"{best['px_a']:>6.2f}{best['px_b']:>6.2f}{100 * best['gross']:>6.1f}c"
              f"{100 * best['top_edge']:>6.1f}c{best['contracts']:>8.0f}"
              f"{best['profit']:>8.2f}")
        f = fair.get(key)
        if f:
            parts = []
            for team in (best["team_a"], best["team_b"]):
                for v, g in games.items():
                    lad = g.ladders.get(team)
                    if lad:
                        e = f["p"][team] - arb.all_in(theta[v], lad[0][0])
                        parts.append(f"{team}@{v} {100 * e:+.1f}c")
            print(f"{'':<28}vs {f['source']} fair: " + "  ".join(parts))
    print("\ngross = 1 - both asks; net = after taker fees. Negative net is the "
          "gap left before an arb opens.")


# ----------------------------------------------------------------- record

def slate_over(snap, done_after, now=None):
    """True once every game on the slate tipped more than `done_after` hours
    ago. Settled games drop out of both venues' listings, so an empty
    snapshot also means over -- the caller asks for several in a row, so one
    venue outage does not end a recording early."""
    now = now or dt.datetime.now(dt.timezone.utc)
    starts = [start_of(g) for g in snap.values()]
    return all(s and now - dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
               > dt.timedelta(hours=done_after) for s in starts)


def record(path, minutes, every, odds_every, theta, dates, done_after=None):
    """Poll until `minutes` pass or, with done_after set, until the slate is
    over. Returns "done" or "time" so a scheduler can tell whether to chain
    another run."""
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    end = time.time() + 60 * minutes
    next_odds = 0
    n = over = 0
    have_odds = bool(odds.key())
    print(f"recording {', '.join(sorted(dates))} to {path} for up to {minutes} min, "
          f"every {every}s" + (f", odds every {odds_every}s" if have_odds
                               else ", no ODDS_API_KEY: arb only"))
    while time.time() < end:
        t0 = time.time()
        snap = snapshot(dates)
        if done_after is not None:
            over = over + 1 if slate_over(snap, done_after) else 0
            if over >= 3:
                print(f"{dt.datetime.now():%H:%M:%S} slate over after {n} cycles")
                db.close()
                return "done"
        cyc = db.execute("INSERT INTO cycle(ts) VALUES (?)", (t0,)).lastrowid
        hits = 0
        for key, games in snap.items():
            k, p = games.get("kalshi"), games.get("pmus")
            db.execute("INSERT OR REPLACE INTO game VALUES (?,?,?,?,?,?,?,?,?)",
                       (key, k.date, k.away, k.home, start_of(games), k.ref,
                        p.ref, k.rules, p.rules))
            for v, g in games.items():
                db.execute("INSERT INTO quote VALUES (?,?,?,?)", (cyc, key, v, g.quoted))
                for team, lad in g.ladders.items():
                    db.execute("INSERT INTO book VALUES (?,?,?,?,?)",
                               (cyc, key, v, team, json.dumps([l[:2] for l in lad])))
            live = is_live(games)
            for r in arb.pairs(games, theta):
                db.execute("INSERT INTO pair VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (cyc, key, live, r["venue_a"], r["venue_b"], r["gross"],
                            r["top_edge"], r["contracts"], r["cost"], r["profit"]))
                if r["contracts"] > 0:
                    hits += 1
                    skew = games[r["venue_a"]].quoted - games[r["venue_b"]].quoted
                    print(f"  ARB {key} {r['venue_a']}:{r['team_a']} @ {r['px_a']:.2f} + "
                          f"{r['venue_b']}:{r['team_b']} @ {r['px_b']:.2f}  "
                          f"net {100 * r['top_edge']:.1f}c  {r['contracts']:.0f} ct  "
                          f"${r['profit']:.2f}  quotes {abs(skew):.0f}s apart")
        if have_odds and t0 >= next_odds:
            try:
                for gk, f in odds.fair_lines().items():
                    for team, pr in f["p"].items():
                        db.execute("INSERT INTO fair VALUES (?,?,?,?,?,?)",
                                   (t0, gk, team, pr, f["source"], f["books"]))
            except Exception as e:
                print(f"  odds: {e}", file=sys.stderr)
            next_odds = t0 + odds_every
        db.commit()
        n += 1
        if n % 20 == 1:
            print(f"{dt.datetime.now():%H:%M:%S} cycle {n}: {len(snap)} games, "
                  f"{hits} arb pairs, {time.time() - t0:.1f}s")
        time.sleep(max(0, every - (time.time() - t0)))
    db.close()
    return "time"


def gate(lead_min, done_after):
    """Decide whether a scheduled CI run should record. Actions bills every
    minute a job runs, so a run with nothing near tip-off exits here instead
    of waiting. Only Polymarket US is asked: it carries tip-off times."""
    date = dt.datetime.now(ET).date().isoformat()
    now = dt.datetime.now(dt.timezone.utc)
    starts = sorted(dt.datetime.fromisoformat(g.start.replace("Z", "+00:00"))
                    for g in venues.pmus_games({date}).values() if g.start)
    go = any(now - dt.timedelta(hours=done_after) < s < now + dt.timedelta(minutes=lead_min)
             for s in starts)
    nxt = next((s for s in starts if s > now), None)
    print(f"{date}: {len(starts)} games, next tip {nxt:%H:%MZ}" if nxt
          else f"{date}: {len(starts)} games, none still to tip")
    print("go" if go else "skip")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"go={'true' if go else 'false'}\ndate={date}\n")


# ---------------------------------------------------------------- analyze

def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else float("nan")


def episodes(rows, every):
    """Runs of consecutive cycles in which a pair was executable. A gap of more
    than two cycles ends a run, so one dropped poll does not split it."""
    runs, cur = [], None
    for cyc, ts, profit, contracts, edge in rows:
        if contracts > 0:
            if cur and ts - cur["last"] <= 2.5 * every:
                cur["last"] = ts
                cur["profit"] = max(cur["profit"], profit)
                cur["contracts"] = max(cur["contracts"], contracts)
                cur["edge"] = max(cur["edge"], edge)
            else:
                cur = {"first": ts, "last": ts, "profit": profit,
                       "contracts": contracts, "edge": edge}
                runs.append(cur)
        elif cur and ts - cur["last"] > 2.5 * every:
            cur = None
    return runs


def load(paths):
    """One recording, or several (e.g. one per night from CI) merged into
    memory with their cycle ids shifted apart."""
    if len(paths) == 1:
        return sqlite3.connect(paths[0])
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    for i, p in enumerate(paths):
        off = db.execute("SELECT COALESCE(MAX(id), 0) FROM cycle").fetchone()[0]
        db.execute(f"ATTACH DATABASE ? AS s{i}", (p,))
        db.execute(f"INSERT INTO cycle SELECT id + {off}, ts FROM s{i}.cycle")
        db.execute(f"INSERT INTO book SELECT cycle + {off}, game, venue, team, levels "
                   f"FROM s{i}.book")
        db.execute(f"INSERT INTO pair SELECT cycle + {off}, game, live, venue_a, venue_b, "
                   f"gross, top_edge, contracts, cost, profit FROM s{i}.pair")
        db.execute(f"INSERT INTO fair SELECT * FROM s{i}.fair")
        if db.execute(f"SELECT 1 FROM s{i}.sqlite_master WHERE name='quote'").fetchone():
            db.execute(f"INSERT INTO quote SELECT cycle + {off}, game, venue, ts "
                       f"FROM s{i}.quote")
        db.execute(f"INSERT OR REPLACE INTO game SELECT * FROM s{i}.game")
        db.commit()
        db.execute(f"DETACH DATABASE s{i}")
    return db


def quote_skew(db):
    """(cycle, game) -> seconds between the moments the two venues' books were
    true. Recordings made before the quote table existed fall back to a
    guess: a Polymarket US book identical to its previous poll was served from
    the CDN cache, so it counts as stale (inf); any other counts as fresh (0),
    though it may still be up to 30s old. Returns (skews, exact cycles)."""
    skew, pm = {}, collections.defaultdict(dict)
    for c, g, t, lv in db.execute("SELECT cycle, game, team, levels FROM book "
                                  "WHERE venue='pmus'"):
        pm[(c, g)][t] = lv
    for (c, g), b in pm.items():
        skew[(c, g)] = math.inf if pm.get((c - 1, g)) == b else 0.0
    q = collections.defaultdict(dict)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='quote'").fetchone():
        for c, g, v, ts in db.execute("SELECT cycle, game, venue, ts FROM quote"):
            q[(c, g)][v] = ts
    exact = 0
    for k, d in q.items():
        if len(d) > 1 and None not in d.values():
            skew[k] = max(d.values()) - min(d.values())
            exact += 1
    return skew, exact


def analyze(paths, every, max_skew):
    db = load(paths)
    ncyc, t0, t1 = db.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM cycle").fetchone()
    if not ncyc:
        print("nothing recorded yet")
        return
    ngame = db.execute("SELECT COUNT(DISTINCT game) FROM pair").fetchone()[0]
    print(f"{ncyc} cycles over {(t1 - t0) / 3600:.1f} h, {ngame} games\n")

    # A cross-venue gap is real only if both books were true at about the same
    # moment. Polymarket US's are cached for up to 30s, so most are not.
    skew, exact = quote_skew(db)
    rows, dropped, cross = [], collections.Counter(), collections.Counter()
    for r in db.execute("SELECT cycle, game, live, venue_a, venue_b, gross, top_edge, "
                        "contracts, profit FROM pair ORDER BY cycle").fetchall():
        c, g, live, va, vb = r[:5]
        if va == vb == "pmus":
            continue                                  # one book, can never fire
        if va != vb:
            cross[live] += 1
            if skew.get((c, g), math.inf) > max_skew:
                dropped[live] += 1
                continue
        rows.append(r)
    how = (f"quotes more than {max_skew:g}s apart" if exact else
           "a Polymarket US book unchanged since the previous poll (this recording "
           "predates quote times, so that is a guess, and what is kept may still "
           "be up to 30s old)")
    for live in sorted(cross):
        print(f"{'live' if live else 'pre-game'}: dropped {dropped[live]:,} of "
              f"{cross[live]:,} cross-venue observations for {how}")
    print()

    print("Gap between the venues, top of book (gross = before fees, net = after):")
    print(f"{'pair':<16}{'state':<6}{'obs':>7}{'gross p50':>10}{'p95':>7}{'max':>7}"
          f"{'net max':>9}{'net>0':>8}")
    by = collections.defaultdict(list)
    for r in rows:
        by[(r[3], r[4], r[2])].append((r[5], r[6]))
    for (va, vb, live), obs in sorted(by.items()):
        g, n = zip(*obs)
        pos = sum(x > 0 for x in n)
        print(f"{va + '/' + vb:<16}{'live' if live else 'pre':<6}{len(g):>7}"
              f"{100 * pct(g, .5):>9.1f}c{100 * pct(g, .95):>6.1f}c{100 * max(g):>6.1f}c"
              f"{100 * max(n):>8.1f}c{100 * pos / len(n):>7.2f}%")

    print("\nExecutable episodes (net > 0 at real depth), by pair:")
    ts_of = dict(db.execute("SELECT id, ts FROM cycle"))
    allruns, series = [], collections.defaultdict(list)
    for c, g, live, va, vb, gross, edge, k, p in rows:
        series[(g, va, vb)].append((c, ts_of[c], p, k, edge))
    for (game, va, vb), ser in series.items():
        if not any(x[3] > 0 for x in ser):
            continue
        for r in episodes(ser, every):
            r.update(game=game, pair=f"{va}/{vb}")
            allruns.append(r)
    if not allruns:
        print("  none. Every pair cost at least $1 after fees for the whole recording.")
    else:
        dur = [r["last"] - r["first"] + every for r in allruns]
        print(f"  {len(allruns)} episodes; lasted median {statistics.median(dur):.0f}s "
              f"(max {max(dur):.0f}s); best edge median "
              f"{100 * statistics.median(r['edge'] for r in allruns):.1f}c")
        print(f"  sum of each episode's peak profit: ${sum(r['profit'] for r in allruns):,.2f} "
              f"(an upper bound: it assumes you hit every one, first, at full size)")
        for r in sorted(allruns, key=lambda r: -r["profit"])[:10]:
            print(f"    {r['game']:<22}{r['pair']:<14}{100 * r['edge']:>5.1f}c "
                  f"{r['contracts']:>8.0f} ct  ${r['profit']:>8.2f}  "
                  f"{r['last'] - r['first'] + every:>5.0f}s")
        print(f"  Episodes shorter than ~{every}s are invisible at this poll rate; "
              f"they are also too short for a person to take. Durations count only "
              f"polls with fresh quotes on both venues, so gaps between those split "
              f"episodes.")

    fair_rows = db.execute("SELECT ts, game, team, p, source FROM fair ORDER BY ts").fetchall()
    if fair_rows:
        value_section(db, fair_rows)
    db.close()


def value_section(db, fair_rows):
    """Prediction-market ask vs de-vigged sportsbook fair, at the cycle nearest
    each odds pull. One-legged: this is expected value, not an arb."""
    print("\nValue vs sportsbook fair (one leg, can lose):")
    edges = collections.defaultdict(list)
    for ts, game, team, p, src in fair_rows:
        cyc = db.execute("SELECT id FROM cycle WHERE ts BETWEEN ? AND ? ORDER BY "
                         "ABS(ts - ?) LIMIT 1", (ts - 60, ts + 60, ts)).fetchone()
        if not cyc:
            continue
        for venue, levels in db.execute("SELECT venue, levels FROM book WHERE cycle=? "
                                        "AND game=? AND team=?", (cyc[0], game, team)):
            lv = json.loads(levels)
            if lv:
                edges[venue].append(p - arb.all_in(arb.THETA[venue], lv[0][0]))
    for venue, e in edges.items():
        print(f"  {venue:<8} {len(e):>5} quotes   median {100 * statistics.median(e):+.1f}c   "
              f">= +2c: {100 * sum(x >= .02 for x in e) / len(e):.1f}%   "
              f"max {100 * max(e):+.1f}c")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--minutes", type=float, default=600)
    ap.add_argument("--every", type=float, default=15, help="seconds between polls")
    ap.add_argument("--odds-every", type=float, default=1800,
                    help="seconds between sportsbook pulls (2 API credits each)")
    ap.add_argument("--days", type=int, default=2, help="ET dates ahead to scan")
    ap.add_argument("--slate", metavar="YYYY-MM-DD", nargs="?", const="today",
                    help="record one ET date's games and stop once they are over")
    ap.add_argument("--done-after", type=float, default=3.0,
                    help="with --slate: hours after a game's tip that it counts as over")
    ap.add_argument("--gate", type=float, metavar="MINUTES",
                    help="CI pre-check: is a game today tipping within MINUTES, or live?")
    ap.add_argument("--db", nargs="+", default=[DB],
                    help="recording(s); --analyze merges several")
    ap.add_argument("--max-skew", type=float, default=3.0,
                    help="analyze: drop cross-venue gaps whose quotes are further "
                         "apart than this many seconds")
    ap.add_argument("--theta-kalshi", type=float, default=arb.THETA["kalshi"])
    ap.add_argument("--theta-pmus", type=float, default=arb.THETA["pmus"])
    a = ap.parse_args()
    theta = {"kalshi": a.theta_kalshi, "pmus": a.theta_pmus}
    arb.THETA.update(theta)

    if a.gate is not None:
        gate(a.gate, a.done_after)
    elif a.analyze:
        analyze(a.db, a.every, a.max_skew)
    elif a.record:
        if a.slate:
            date = dt.datetime.now(ET).date().isoformat() if a.slate == "today" else a.slate
            status = record(a.db[0], a.minutes, a.every, a.odds_every, theta, {date},
                            a.done_after)
        else:
            date = None
            status = record(a.db[0], a.minutes, a.every, a.odds_every, theta,
                            horizon(a.days))
        # Under GitHub Actions, tell the workflow whether to chain another run.
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"status={status}\ndate={date or ''}\n")
    else:
        fair = {}
        if odds.key():
            fair = odds.fair_lines()
        show(snapshot(horizon(a.days)), theta, fair)


if __name__ == "__main__":
    main()
