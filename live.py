"""Time how long live gaps between Kalshi and Polymarket US last. Reads only.

scan.py showed that gaps do open during games, and that they are gone by the
next look 30s later. Its Polymarket US feed is cached for 30s, so it cannot
say whether a gap lasts one second or twenty-five, and that decides whether
anyone but a co-located bot could take it. This recorder can:

  Polymarket US  pushed over its WebSocket, which needs an API key
  Kalshi         polled twice a second, uncached, no key

    python3 live.py --check                  # is the key working?
    python3 live.py --record --slate         # tonight's games, to data/live.db
    python3 live.py --analyze --db data/ci/live-*/*.db

The key comes from POLYMARKET_KEY_ID and POLYMARKET_SECRET_KEY, in the
environment or in .env (gitignored). It is used to sign one thing: the
handshake of the market-data stream. **This places no orders**, but the key
itself could: Polymarket US's docs describe no read-only option. Leave the
account it belongs to unfunded.

What the timing can and cannot resolve: a Kalshi move is seen up to one poll
late, so a gap shorter than about a second may only be Kalshi not having been
asked yet. Gaps of a second or more are real disagreements.
"""

import argparse
import base64
import collections
import datetime as dt
import json
import os
import sqlite3
import statistics
import sys
import threading
import time

import arb
import scan
import venues
import wsclient

DB = "data/live.db"
WS_URL = "wss://api.polymarket.us/v1/ws/markets"
POLL = 0.5              # seconds between Kalshi polls
KALSHI_STALE = 3.0      # a Kalshi book older than this is not a price
PMUS_SILENT = 10.0      # nor is a stream that has said nothing for this long
CROSS = (("kalshi", "pmus"), ("pmus", "kalshi"))
# Gaps are tracked at the lowest fee anyone could pay and stored with their
# books, so the analysis can re-price them at any higher one.
TRACK = {"kalshi": arb.THETA["kalshi"], "pmus": arb.PMUS_REBATED}
DELAYS = (0.0, 0.25, 0.5, 1.0, 2.0, 5.0)

SCHEMA = """
CREATE TABLE IF NOT EXISTS gap (
    id INTEGER PRIMARY KEY, game TEXT, venue_a TEXT, venue_b TEXT, live INTEGER,
    opened REAL, opened_by TEXT, closed REAL, closed_by TEXT
);
-- Both ladders each time they changed while a gap was open.
CREATE TABLE IF NOT EXISTS tick (gap INTEGER, ts REAL, lad_a TEXT, lad_b TEXT);
-- Per game and minute: how long both books were usable, so that "no gaps"
-- can be told apart from "no data". best = best net edge at TRACK fees.
CREATE TABLE IF NOT EXISTS health (
    minute INTEGER, game TEXT, live INTEGER, ok_s REAL, pm_msgs INTEGER,
    pm_lag REAL, best REAL
);
CREATE TABLE IF NOT EXISTS feed (ts REAL, venue TEXT, event TEXT);
CREATE INDEX IF NOT EXISTS tick_gap ON tick(gap);
"""


# ------------------------------------------------------------------- keys

def load_env(path=".env"):
    """KEY=value lines from .env, without overriding the real environment."""
    if os.path.exists(path):
        for line in open(path):
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def keys():
    load_env()
    return (os.environ.get("POLYMARKET_KEY_ID", "").strip(),
            os.environ.get("POLYMARKET_SECRET_KEY", "").strip())


def auth_headers(key_id, secret, path, now_ms=None):
    from cryptography.hazmat.primitives.asymmetric import ed25519
    ts = str(now_ms or int(time.time() * 1000))
    key = ed25519.Ed25519PrivateKey.from_private_bytes(base64.b64decode(secret)[:32])
    sig = base64.b64encode(key.sign(f"{ts}GET{path}".encode())).decode()
    return {"X-PM-Access-Key": key_id, "X-PM-Timestamp": ts, "X-PM-Signature": sig}


# ---------------------------------------------------------------- tracker

class Tracker:
    """Holds the latest book per game and venue, and writes down every stretch
    of time in which a cross-venue pair costs less than $1 after fees. Times
    are passed in, never read, so tests can drive it."""

    def __init__(self, db, starts):
        self.db = db
        self.starts = starts                      # game key -> tip-off, epoch
        self.books = collections.defaultdict(dict)    # game -> venue -> (ladders, ts)
        self.open = {}                            # (game, va, vb) -> [gap id, last books]
        self.lock = threading.Lock()
        self.pm_heard = 0.0                       # last message of any kind
        self.stats = {}                           # game -> this minute's health
        self.polled = {}                          # game -> last Kalshi poll
        self.gaps = 0

    def live(self, game, now):
        return int(now >= self.starts.get(game, float("inf")))

    def update(self, game, venue, ladders, now, true_at=None):
        """A new book arrived. `true_at` is when the venue says it was true."""
        with self.lock:
            self.books[game][venue] = (ladders, now)
            s = self._minute(game, now)
            if venue == "pmus":
                self.pm_heard = now
                s["msgs"] += 1
                if true_at:
                    s["lag"].append(now - true_at)
            usable = self._usable(game, now)
            if venue == "kalshi":
                if usable:
                    s["ok"] += min(now - self.polled.get(game, now), KALSHI_STALE)
                self.polled[game] = now
            self._evaluate(game, now, venue, usable)

    def heard(self, now):
        self.pm_heard = now

    def lose(self, venue, now, why):
        """A feed dropped: its books are no longer prices."""
        with self.lock:
            self.db.execute("INSERT INTO feed VALUES (?,?,?)", (now, venue, why))
            for game in list(self.books):
                if self.books[game].pop(venue, None):
                    self._evaluate(game, now, "feed", False)

    def note(self, venue, event, now):
        with self.lock:
            self.db.execute("INSERT INTO feed VALUES (?,?,?)", (now, venue, event))

    def finish(self, now):
        with self.lock:
            for k in list(self.open):
                self._close(k, now, "feed")
            for game in list(self.stats):
                self._flush(game)
            self.db.commit()

    def commit(self):
        with self.lock:
            self.db.commit()

    # -- all below run with the lock held

    def _usable(self, game, now):
        b = self.books[game]
        return ("kalshi" in b and "pmus" in b
                and now - b["kalshi"][1] <= KALSHI_STALE
                and now - self.pm_heard <= PMUS_SILENT)

    def _evaluate(self, game, now, by, usable):
        away, home = game.split(":")[1].split("@")
        for va, vb in CROSS:
            k = (game, va, vb)
            if not usable:
                if k in self.open:
                    self._close(k, now, "feed")
                continue
            la = self.books[game][va][0].get(away)
            lb = self.books[game][vb][0].get(home)
            r = arb.walk(la, TRACK[va], lb, TRACK[vb])
            if r:
                s = self._minute(game, now)
                s["best"] = max(s["best"], r["top_edge"])
            if not r or r["contracts"] <= 0:
                if k in self.open:
                    self._close(k, now, by)
                continue
            books = (json.dumps([l[:2] for l in la]), json.dumps([l[:2] for l in lb]))
            if k not in self.open:
                gid = self.db.execute(
                    "INSERT INTO gap(game, venue_a, venue_b, live, opened, opened_by) "
                    "VALUES (?,?,?,?,?,?)",
                    (game, va, vb, self.live(game, now), now, by)).lastrowid
                self.open[k] = [gid, None]
                self.gaps += 1
            if books != self.open[k][1]:
                self.open[k][1] = books
                self.db.execute("INSERT INTO tick VALUES (?,?,?,?)",
                                (self.open[k][0], now) + books)

    def _close(self, k, now, by):
        gid, _ = self.open.pop(k)
        self.db.execute("UPDATE gap SET closed=?, closed_by=? WHERE id=?", (now, by, gid))

    def _minute(self, game, now):
        m = int(now // 60)
        s = self.stats.get(game)
        if s and s["minute"] != m:
            self._flush(game)
            s = None
        if not s:
            s = self.stats[game] = {"minute": m, "live": self.live(game, now), "ok": 0.0,
                                    "msgs": 0, "lag": [], "best": -1.0}
        return s

    def _flush(self, game):
        s = self.stats.pop(game)
        self.db.execute("INSERT INTO health VALUES (?,?,?,?,?,?,?)",
                        (s["minute"], game, s["live"], s["ok"], s["msgs"],
                         statistics.median(s["lag"]) if s["lag"] else None, s["best"]))


# ------------------------------------------------------------------ feeds

def iso_epoch(s):
    """ISO time to epoch seconds. Polymarket US sends nanoseconds, which
    Python before 3.11 cannot parse, so keep six digits."""
    if not s:
        return None
    head, dot, frac = s.rstrip("Z").partition(".")
    return dt.datetime.fromisoformat(f"{head}.{(frac + '000000')[:6]}+00:00").timestamp()


class PmusStream(threading.Thread):
    """Feeds the tracker from the market-data WebSocket, reconnecting for as
    long as it is wanted. `fatal` is set when retrying cannot help."""

    def __init__(self, tracker, games, key_id, secret, url=WS_URL):
        super().__init__(daemon=True)
        self.tracker, self.url = tracker, url
        self.key_id, self.secret = key_id, secret
        # slug -> (game key, long team, short team)
        self.slugs = {g.ref: (g.key, g.markets["long"], g.markets["short"]) for g in games}
        self.stop = threading.Event()
        self.fatal = None
        self.ws = None

    def run(self):
        wait = 1.0
        while not self.stop.is_set():
            try:
                self._session()
            except wsclient.WebSocketError as e:
                if e.status in (400, 401, 403):
                    self.fatal = f"Polymarket US refused the key ({e})"
                    return
                why = str(e)
            except Exception as e:
                why = f"{type(e).__name__}: {e}"
            else:
                why = "ended"
            if self.stop.is_set():
                return
            if self.tracker.pm_heard > time.time() - 60:
                wait = 1.0                        # it was working: try again soon
            self.tracker.lose("pmus", time.time(), why)
            print(f"  pmus stream: {why}; retrying in {wait:.0f}s", file=sys.stderr)
            self.stop.wait(wait)
            wait = min(wait * 2, 30)

    def _session(self):
        path = "/" + self.url.split("://", 1)[1].split("/", 1)[1]
        self.ws = wsclient.WebSocket(self.url, timeout=30,
                                     headers=auth_headers(self.key_id, self.secret, path))
        try:
            slugs = list(self.slugs)
            for i in range(0, len(slugs), 100):       # the documented limit
                self.ws.send_json({"subscribe": {
                    "requestId": f"books-{i // 100}",
                    "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                    "marketSlugs": slugs[i:i + 100]}})
            self.tracker.note("pmus", "connected", time.time())
            while not self.stop.is_set():
                msg = self.ws.recv()
                now = time.time()
                if msg is None:
                    self.tracker.heard(now)
                    continue
                self.handle(json.loads(msg), now)
        finally:
            self.ws.close()

    def handle(self, m, now):
        self.tracker.heard(now)
        if m.get("error"):
            self.tracker.note("pmus", f"error: {m['error']}", now)
            print(f"  pmus stream error: {m['error']}", file=sys.stderr)
            return
        book = m.get("marketData")
        if not book or book.get("marketSlug") not in self.slugs:
            return
        key, long_team, short_team = self.slugs[book["marketSlug"]]
        self.tracker.update(key, "pmus",
                            venues.pmus_ladders(book, book["marketSlug"], long_team, short_team),
                            now, iso_epoch(book.get("transactTime")))

    def close(self):
        self.stop.set()
        if self.ws:
            self.ws.close()


def poll_kalshi(tracker, games):
    """One uncached request for every market, stamped when the answer lands:
    the moment a trader polling like this would have known."""
    tickers = [t for g in games for t in g.markets.values()]
    for i in range(0, len(tickers), 100):
        books = venues.kalshi_books(tickers[i:i + 100])
        now = time.time()
        for g in games:
            if all(t in books for t in g.markets.values()):
                tracker.update(g.key, "kalshi", venues.kalshi_ladders(
                    {team: books[t] for team, t in g.markets.items()},
                    g.markets, g.away, g.home), now)


# ----------------------------------------------------------------- record

def find_games(date):
    """Tonight's games on both venues. A venue that is briefly down looks the
    same as an empty slate, so ask a few times."""
    for attempt in range(5):
        snap = scan.snapshot({date})
        if snap:
            return snap
        time.sleep(10 * attempt)
    return {}


def record(path, date, minutes, done_after, key_id, secret, url=WS_URL):
    snap = find_games(date)
    if not snap:
        print(f"{date}: no games listed on both venues")
        return "done"
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.executescript(SCHEMA)
    starts = {k: iso_epoch(scan.start_of(g)) for k, g in snap.items() if scan.start_of(g)}
    tracker = Tracker(db, starts)
    stream = PmusStream(tracker, [g["pmus"] for g in snap.values()], key_id, secret, url)
    kalshi = [g["kalshi"] for g in snap.values()]
    print(f"recording {len(snap)} games of {date} to {path} for up to {minutes:g} min")
    stream.start()
    end, said, status = time.time() + 60 * minutes, 0, "time"
    try:
        while time.time() < end:
            t0 = time.time()
            if stream.fatal:
                raise SystemExit(stream.fatal)
            if starts and all(t0 - s > 3600 * done_after for s in starts.values()):
                status = "done"
                break
            try:
                poll_kalshi(tracker, kalshi)
            except Exception as e:
                tracker.note("kalshi", f"{type(e).__name__}: {e}", time.time())
            if t0 - said >= 300:
                said = t0
                tracker.commit()
                print(f"{dt.datetime.now():%H:%M:%S} {tracker.gaps} gaps so far, stream "
                      f"last heard {min(t0 - tracker.pm_heard, 9999):.0f}s ago", flush=True)
            time.sleep(max(0, POLL - (time.time() - t0)))
    finally:
        stream.close()
        stream.join(5)
        tracker.finish(time.time())
        with tracker.lock:
            db.close()
    print(f"{status}: {tracker.gaps} gaps recorded")
    return status


def check(key_id, secret, url=WS_URL, wait=20):
    """Listen for a while and say what came, game by game."""
    snap = {}
    for d in sorted(scan.horizon(3)):
        snap = scan.snapshot({d})
        if snap:
            break
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    tracker = Tracker(db, {k: iso_epoch(scan.start_of(g)) for k, g in snap.items()
                           if scan.start_of(g)})
    stream = PmusStream(tracker, [g["pmus"] for g in snap.values()], key_id, secret, url)
    kalshi = [g["kalshi"] for g in snap.values()]
    stream.start()
    end = time.time() + wait
    while time.time() < end and not stream.fatal:
        poll_kalshi(tracker, kalshi)
        time.sleep(POLL)
    stream.close()
    stream.join(5)
    if stream.fatal:
        print(stream.fatal)
        return False
    tracker.finish(time.time())
    rows = db.execute("SELECT game, MAX(live), SUM(ok_s), SUM(pm_msgs), AVG(pm_lag), MAX(best) "
                      "FROM health GROUP BY game").fetchall()
    for game, live, ok, msgs, lag, best in rows:
        print(f"  {game:<22}{'LIVE' if live else 'pre':<6}{msgs:>5} updates  both feeds good "
              f"{ok:>4.0f}s" + (f"  {1000 * lag:>5.0f}ms old" if lag is not None else "")
              + f"  best net {100 * best:+.1f}c")
    for ts, venue, event in db.execute("SELECT * FROM feed"):
        print(f"  {venue}: {event}")
    n = sum(r[3] > 0 for r in rows)
    print(f"Polymarket US books received for {n} of {len(snap)} games in {wait}s; "
          f"{tracker.gaps} gaps")
    return n > 0


# ---------------------------------------------------------------- analyze

def episodes(ticks, end, theta_a, theta_b):
    """Re-price one stored gap at other fees. `ticks` is [(ts, ladder a,
    ladder b)]. Returns the stretches that still clear, each as {start, end,
    steps: [(ts, edge, contracts, cost, profit)]}."""
    out, cur = [], None
    for ts, la, lb in ticks:
        r = arb.walk([(p, q, "") for p, q in la], theta_a,
                     [(p, q, "") for p, q in lb], theta_b)
        if r and r["contracts"] > 0:
            if cur is None:
                cur = {"start": ts, "end": end, "steps": []}
                out.append(cur)
            cur["steps"].append((ts, r["top_edge"], r["contracts"], r["cost"], r["profit"]))
        elif cur is not None:
            cur["end"] = ts
            cur = None
    return out


def left_after(ep, delay):
    """Profit still on the table `delay` seconds after the gap opened."""
    t = ep["start"] + delay
    if t >= ep["end"] and delay > 0:
        return 0.0
    return [s for s in ep["steps"] if s[0] <= t][-1][4]


def load_gaps(paths):
    gaps, health = [], []
    for p in paths:
        db = sqlite3.connect(p)
        ticks = collections.defaultdict(list)
        for g, ts, a, b in db.execute("SELECT gap, ts, lad_a, lad_b FROM tick ORDER BY ts"):
            ticks[g].append((ts, json.loads(a), json.loads(b)))
        for gid, game, va, vb, live, closed, by in db.execute(
                "SELECT id, game, venue_a, venue_b, live, closed, closed_by FROM gap"):
            if ticks[gid]:
                gaps.append({"game": game, "va": va, "vb": vb, "live": live, "by": by,
                             "end": closed or ticks[gid][-1][0], "ticks": ticks[gid]})
        health += db.execute("SELECT live, ok_s, pm_msgs, pm_lag, best FROM health").fetchall()
        db.close()
    return gaps, health


def analyze(paths, theta_pmus=None):
    gaps, health = load_gaps(paths)
    print(f"{len(paths)} recording(s)")
    for live in (0, 1):
        h = [x for x in health if x[0] == live]
        if not h:
            continue
        lag = [x[3] for x in h if x[3] is not None]
        print(f"  {'live' if live else 'pre-game'}: {sum(x[1] for x in h) / 3600:.1f} game-hours "
              f"with both feeds good, of {len(h) / 60:.1f} recorded; best net edge "
              f"{100 * max(x[4] for x in h):.1f}c at the lowest fees"
              + (f"; Polymarket US books {1000 * statistics.median(lag):.0f}ms old on arrival"
                 if lag else ""))
    hours = sum(x[1] for x in health if x[0] == 1) / 3600
    rates = ([("your rate", theta_pmus)] if theta_pmus is not None else
             [("API fee", arb.THETA["pmus"]),
              ("API fee less the 70% rebate, ends 31 Dec 2026", arb.PMUS_REBATED)])
    for name, th in rates:
        theta = {"kalshi": arb.THETA["kalshi"], "pmus": th}
        eps = []
        for g in gaps:
            for e in episodes(g["ticks"], g["end"], theta[g["va"]], theta[g["vb"]]):
                eps.append(dict(e, game=g["game"], pair=f"{g['va']}/{g['vb']}", live=g["live"],
                                cut=g["by"] in (None, "feed") and e["end"] == g["end"]))
        print(f"\nPolymarket US theta {th:.4f} ({name}):")
        pre = sum(not e["live"] for e in eps)
        eps = [e for e in eps if e["live"]]
        print(f"  {pre} gaps before tip-off, {len(eps)} during games"
              + (f" ({len(eps) / hours:.1f} per game-hour)" if hours and eps else ""))
        if not eps:
            continue
        dur = [e["end"] - e["start"] for e in eps]
        print("  how long they lasted: " + "  ".join(
            f"{lab} {sum(lo <= d < hi for d in dur)}" for lab, lo, hi in
            (("<1s", 0, 1), ("1-2s", 1, 2), ("2-5s", 2, 5), ("5-15s", 5, 15),
             ("15s+", 15, float("inf")))))
        cut = sum(e["cut"] for e in eps)
        if cut:
            print(f"  ({cut} ended because a feed dropped, so they lasted at least that long)")
        print("  if both orders land this long after the gap opens:")
        for d in DELAYS:
            v = [x for x in (left_after(e, d) for e in eps) if x > 0]
            print(f"    {d:>5.2f}s  {len(v):>5} still open   ${sum(v):>10,.2f} in all"
                  + (f"   median ${statistics.median(v):,.2f}" if v else ""))
        print("  largest a full second after opening:")
        top = sorted(eps, key=lambda e: -left_after(e, 1.0))[:8]
        for e in top:
            if left_after(e, 1.0) > 0:
                s = [x for x in e["steps"] if x[0] <= e["start"] + 1.0][-1]
                print(f"    {e['game']:<22}{e['pair']:<14}{100 * s[1]:>5.1f}c {s[2]:>8.0f} ct  "
                      f"${s[4]:>8.2f} on ${s[3]:>9,.0f}  lasted {e['end'] - e['start']:.1f}s")
    print("\nGaps under ~1s may only be Kalshi not having been polled yet. Dollar figures are\n"
          "upper bounds: they assume every gap is taken, first, on both venues at once.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="test the key and stop")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--slate", metavar="YYYY-MM-DD", nargs="?", const="today", default="today")
    ap.add_argument("--minutes", type=float, default=600)
    ap.add_argument("--done-after", type=float, default=3.0,
                    help="hours after a game's tip that it counts as over")
    ap.add_argument("--db", nargs="+", default=[DB])
    ap.add_argument("--theta-pmus", type=float, help="analyze at this fee rate only")
    a = ap.parse_args()
    if a.analyze:
        return analyze(a.db, a.theta_pmus)
    if not (a.check or a.record):
        ap.error("choose --check, --record or --analyze")
    key_id, secret = keys()
    if not (key_id and secret):
        sys.exit("no key: set POLYMARKET_KEY_ID and POLYMARKET_SECRET_KEY in .env "
                 "(see README, 'Timing the live gaps')")
    if a.check:
        sys.exit(0 if check(key_id, secret) else 1)
    date = dt.datetime.now(scan.ET).date().isoformat() if a.slate == "today" else a.slate
    status = record(a.db[0], date, a.minutes, a.done_after, key_id, secret)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"status={status}\n")


if __name__ == "__main__":
    main()
