"""Time how long live gaps between Kalshi and Polymarket US last. Reads only.

scan.py showed that gaps do open during games, and that they are gone by the
next look 30s later. Its Polymarket US feed is cached for 30s, so it cannot
say whether a gap lasts one second or twenty-five, and that decides whether
anyone but a co-located bot could take it. This recorder can:

  Polymarket US  pushed over its WebSocket, which needs an API key
  Kalshi         polled twice a second, uncached, no key

    python3 markets.py                       # which contests are paired up
    python3 live.py --check                  # is the key working?
    python3 live.py --record                 # everything on now, to data/live.db
    python3 live.py --analyze --db data/ci/live-*/*.db

The key comes from POLYMARKET_KEY_ID and POLYMARKET_SECRET_KEY, in the
environment or in .env (gitignored). It is used to sign one thing: the
handshake of the market-data stream. **This places no orders**, but the key
itself could: Polymarket US's docs describe no read-only option. Leave the
account it belongs to unfunded.

It follows every contest markets.py can pair up, from two hours before the start
until either venue closes it, and looks for new ones every ten minutes.

What the timing can and cannot resolve: a Kalshi move is seen up to one poll
late, so a gap shorter than about a second may only be Kalshi not having been
asked yet. Gaps of a second or more are real disagreements. (Before the start
Kalshi is polled every two seconds, so there the line is two.)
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
import markets
import venues
import wsclient

DB = "data/live.db"
WS_URL = "wss://api.polymarket.us/v1/ws/markets"
POLL = 0.5              # seconds between Kalshi polls of contests under way
SLOW = 4                # contests yet to start are polled every SLOW-th time
AHEAD_H = 2.0           # start following a contest this long before it starts
REFRESH = 600           # seconds between looks for new contests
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

    def __init__(self, db):
        self.db = db
        self.starts, self.sides = {}, {}          # game key -> start (epoch), (a, b)
        self.books = collections.defaultdict(dict)    # game -> venue -> (ladders, ts)
        self.open = {}                            # (game, va, vb) -> [gap id, last books]
        self.lock = threading.Lock()
        self.pm_heard = 0.0                       # last message of any kind
        self.stats = {}                           # game -> this minute's health
        self.polled = {}                          # game -> last Kalshi poll
        self.gaps = 0

    def add(self, game, sides, start):
        with self.lock:
            self.starts[game], self.sides[game] = start, sides

    def drop(self, game, now):
        """No longer listed: decided, or called off."""
        with self.lock:
            self.books.pop(game, None)
            for va, vb in CROSS:
                if (game, va, vb) in self.open:
                    self._close((game, va, vb), now, "over")
            self.starts.pop(game, None)
            self.sides.pop(game, None)

    def live(self, game, now):
        return int(now >= self.starts.get(game, float("inf")))

    def update(self, game, venue, ladders, now, true_at=None):
        """A new book arrived. `true_at` is when the venue says it was true."""
        with self.lock:
            if game not in self.sides:
                return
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
        a, b = self.sides[game]
        for va, vb in CROSS:
            k = (game, va, vb)
            if not usable:
                if k in self.open:
                    self._close(k, now, "feed")
                continue
            la = self.books[game][va][0].get(a)
            lb = self.books[game][vb][0].get(b)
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

class PmusStream(threading.Thread):
    """Feeds the tracker from the market-data WebSocket, reconnecting for as
    long as it is wanted. `fatal` is set when retrying cannot help."""

    def __init__(self, tracker, key_id, secret, url=WS_URL):
        super().__init__(daemon=True)
        self.tracker, self.url = tracker, url
        self.key_id, self.secret = key_id, secret
        self.pairs = {}                           # slug -> markets.Pair
        self.lock = threading.Lock()              # guards pairs, ws and subscribing
        self.nsub = 0
        self.stop = threading.Event()
        self.fatal = None
        self.ws = None

    def follow(self, pairs):
        """Replace the set of contests; subscribe to those that are new."""
        with self.lock:
            new = [p.slug for p in pairs if p.slug not in self.pairs]
            self.pairs = {p.slug: p for p in pairs}
            if self.ws and new:
                try:
                    self._subscribe(new)
                except OSError:
                    pass                          # the reconnect will subscribe to all

    def _subscribe(self, slugs):
        for i in range(0, len(slugs), 100):       # the documented limit
            self.nsub += 1
            self.ws.send_json({"subscribe": {
                "requestId": f"books-{self.nsub}",
                "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                "marketSlugs": slugs[i:i + 100]}})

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
        ws = wsclient.WebSocket(self.url, timeout=30,
                                headers=auth_headers(self.key_id, self.secret, path))
        try:
            with self.lock:
                self.ws = ws
                self._subscribe(list(self.pairs))
            self.tracker.note("pmus", "connected", time.time())
            while not self.stop.is_set():
                msg = ws.recv()
                now = time.time()
                if msg is None:
                    self.tracker.heard(now)
                    continue
                self.handle(json.loads(msg), now)
        finally:
            with self.lock:
                self.ws = None
            ws.close()

    def handle(self, m, now):
        self.tracker.heard(now)
        if m.get("error"):
            self.tracker.note("pmus", f"error: {m['error']}", now)
            print(f"  pmus stream error: {m['error']}", file=sys.stderr)
            return
        book = m.get("marketData")
        pair = self.pairs.get(book.get("marketSlug")) if book else None
        if pair:
            self.tracker.update(pair.key, "pmus", pair.pmus(book), now,
                                markets._epoch(book.get("transactTime")))

    def close(self):
        self.stop.set()
        ws = self.ws
        if ws:
            ws.close()


def poll_kalshi(tracker, pairs):
    """Uncached, up to 100 markets a request, stamped when each answer lands:
    the moment a trader polling like this would have known."""
    tickers = list(dict.fromkeys(t for p in pairs for t in p.tickers.values()))
    left = list(pairs)
    books = {}
    for i in range(0, len(tickers), 100):
        books.update(venues.kalshi_books(tickers[i:i + 100]))
        now, wait = time.time(), []
        for p in left:
            if all(t in books for t in p.tickers.values()):
                tracker.update(p.key, "kalshi", p.kalshi(books), now)
            else:
                wait.append(p)
        left = wait


# ----------------------------------------------------------------- record

class Roster(threading.Thread):
    """Keeps the list of contests to follow, off the polling thread because a
    look takes the better part of a minute."""

    def __init__(self, tracker, stream):
        super().__init__(daemon=True)
        self.tracker, self.stream = tracker, stream
        self.pairs = []
        self.stop = threading.Event()

    def refresh(self):
        """Raises if Polymarket US cannot be listed; the old list then stands."""
        failed = set()
        found = {p.key: p for p in markets.discover(time.time(), AHEAD_H, failed=failed)}
        for p in self.pairs:
            if p.league in failed:
                found.setdefault(p.key, p)
        old = {p.key for p in self.pairs}
        for key in old - set(found):
            self.tracker.drop(key, time.time())
        for key in set(found) - old:
            p = found[key]
            self.tracker.add(key, p.sides, p.start)
        self.stream.follow(list(found.values()))
        self.pairs = list(found.values())
        return len(set(found) - old), len(old - set(found))

    def run(self):
        while not self.stop.wait(REFRESH):
            try:
                came, went = self.refresh()
                if came or went:
                    print(f"{dt.datetime.now():%H:%M:%S} following {len(self.pairs)} "
                          f"(+{came} -{went})", flush=True)
            except Exception as e:
                print(f"  roster: {type(e).__name__}: {e}", file=sys.stderr)


def start_up(tracker, key_id, secret, url):
    """First roster, with a few tries, then the threads."""
    stream = PmusStream(tracker, key_id, secret, url)
    roster = Roster(tracker, stream)
    for attempt in range(4):
        try:
            roster.refresh()
            break
        except Exception as e:
            print(f"  roster: {type(e).__name__}: {e}", file=sys.stderr)
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    return stream, roster


def record(path, minutes, key_id, secret, url=WS_URL):
    """Until `minutes` pass ("time") or nothing is on or about to be ("done")."""
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.executescript(SCHEMA)
    tracker = Tracker(db)
    end = time.time() + 60 * minutes
    stream, roster = start_up(tracker, key_id, secret, url)
    leagues = collections.Counter(p.league for p in roster.pairs)
    print(f"following {len(roster.pairs)} to {path} for up to {minutes:g} min: "
          + ", ".join(f"{k} {n}" for k, n in leagues.most_common()), flush=True)
    said, n, status, took = time.time(), 0, "time", []
    if roster.pairs:
        stream.start()
        roster.start()
    try:
        while time.time() < end:
            t0 = time.time()
            if stream.fatal:
                raise SystemExit(stream.fatal)
            pairs = roster.pairs
            if not pairs:
                status = "done"
                break
            due = [p for p in pairs if n % SLOW == 0 or p.start <= t0 + 60]
            n += 1
            try:
                poll_kalshi(tracker, due)
                took.append(time.time() - t0)
            except Exception as e:
                tracker.note("kalshi", f"{type(e).__name__}: {e}", time.time())
            if t0 - said >= 300:
                said = t0
                tracker.commit()
                print(f"{dt.datetime.now():%H:%M:%S} {tracker.gaps} gaps so far, stream last "
                      f"heard {min(t0 - tracker.pm_heard, 9999):.0f}s ago, Kalshi poll "
                      f"{1000 * statistics.median(took or [0]):.0f}ms "
                      f"(worst {1000 * max(took or [0]):.0f})", flush=True)
                took = []
            time.sleep(max(0, POLL - (time.time() - t0)))
    finally:
        roster.stop.set()
        stream.close()
        if stream.is_alive():
            stream.join(5)
        tracker.finish(time.time())
        with tracker.lock:
            db.close()
    print(f"{status}: {tracker.gaps} gaps recorded")
    return status


def check(key_id, secret, url=WS_URL, wait=25):
    """Listen for a while and say what came, contest by contest."""
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    tracker = Tracker(db)
    stream, roster = start_up(tracker, key_id, secret, url)
    if not roster.pairs:
        print("nothing on or about to be, so nothing to check")
        return True
    stream.start()
    end = time.time() + wait
    while time.time() < end and not stream.fatal:
        t0 = time.time()
        poll_kalshi(tracker, roster.pairs)
        time.sleep(max(0, POLL - (time.time() - t0)))
    stream.close()
    stream.join(5)
    if stream.fatal:
        print(stream.fatal)
        return False
    tracker.finish(time.time())
    rows = db.execute("SELECT game, MAX(live), SUM(ok_s), SUM(pm_msgs), AVG(pm_lag), MAX(best) "
                      "FROM health GROUP BY game ORDER BY 2 DESC, 4 DESC").fetchall()
    for game, live, ok, msgs, lag, best in rows:
        print(f"  {game:<44}{'LIVE' if live else 'pre':<5}{msgs:>5} updates  both good "
              f"{ok:>3.0f}s" + (f"  {1000 * lag:>6.0f}ms old" if lag is not None else "")
              + (f"  best net {100 * best:+.1f}c" if best > -1 else "  no prices on one side"))
    for ts, venue, event in db.execute("SELECT * FROM feed"):
        print(f"  {venue}: {event}")
    n = sum(r[3] > 0 for r in rows)
    print(f"Polymarket US books received for {n} of {len(roster.pairs)} contests in {wait}s; "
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
    """(edge, contracts, cost, profit) still on offer `delay` seconds after the
    gap opened, or None if it had closed."""
    t = ep["start"] + delay
    if t >= ep["end"] and delay > 0:
        return None
    return [s for s in ep["steps"] if s[0] <= t][-1][1:]


def league(game):
    return game.split("/")[0] if "/" in game else "nba"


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
        health += db.execute("SELECT live, ok_s, pm_msgs, pm_lag, best, game FROM health").fetchall()
        db.close()
    return gaps, health


def analyze(paths, theta_pmus=None):
    gaps, health = load_gaps(paths)
    print(f"{len(paths)} recording(s), {len({x[5] for x in health})} contests")
    for live in (0, 1):
        h = [x for x in health if x[0] == live]
        if not h:
            continue
        lag = [x[3] for x in h if x[3] is not None]
        print(f"  {'during' if live else 'before'}: {sum(x[1] for x in h) / 3600:.1f} contest-hours "
              f"with both feeds good, of {len(h) / 60:.1f} recorded"
              + (f"; Polymarket US books {1000 * statistics.median(lag):.0f}ms old on arrival"
                 if lag else ""))
    rates = ([("your rate", theta_pmus)] if theta_pmus is not None else
             [("API fee", arb.THETA["pmus"]),
              ("API fee less the 70% rebate, due to end 31 Dec 2026", arb.PMUS_REBATED)])
    for name, th in rates:
        theta = {"kalshi": arb.THETA["kalshi"], "pmus": th}
        eps = []
        for g in gaps:
            for e in episodes(g["ticks"], g["end"], theta[g["va"]], theta[g["vb"]]):
                eps.append(dict(e, game=g["game"], pair=f"{g['va']}/{g['vb']}", live=g["live"],
                                cut=g["by"] in (None, "feed") and e["end"] == g["end"]))
        report(f"Polymarket US theta {th:.4f} ({name})", eps, health)
    print("\nGaps under ~1s (~2s before the start) may only be Kalshi not having been polled\n"
          "yet. Dollar figures are upper bounds: they assume every gap is taken, first, on\n"
          "both venues at once, and that the money is free again for the next one.")


def report(title, eps, health):
    print(f"\n=== {title}")
    # A big gap that just sits there is more likely a wrong match, or a venue
    # that knows something, than free money. Keep it out of the totals.
    odd = [e for e in eps if e["end"] - e["start"] >= 600
           and statistics.median(s[1] for s in e["steps"]) >= 0.05]
    rest = [e for e in eps if e not in odd]
    kind = {k: v[1] for k, v in markets.LEAGUES.items()}
    strict = [e for e in rest if kind.get(league(e["game"])) != "loose"]
    loose = [e for e in rest if kind.get(league(e["game"])) == "loose"]
    for label, es in (("before the start", [e for e in strict if not e["live"]]),
                      ("during", [e for e in strict if e["live"]]),
                      ("leagues whose cancellation rules differ", loose)):
        if es or label != "leagues whose cancellation rules differ":
            section(label, es)
    if strict:
        print("  by league (hours watched | gaps | lasting 1s+ | 5s+ | left after 1s):")
        for lg in sorted({league(e["game"]) for e in strict},
                         key=lambda l: -sum(league(e["game"]) == l for e in strict)):
            es = [e for e in strict if league(e["game"]) == lg]
            hrs = sum(x[1] for x in health if league(x[5]) == lg) / 3600
            dur = [e["end"] - e["start"] for e in es]
            left = sum(x[3] for x in (left_after(e, 1.0) for e in es) if x)
            print(f"    {lg:<9}{hrs:>7.1f}h {len(es):>6} {sum(d >= 1 for d in dur):>6} "
                  f"{sum(d >= 5 for d in dur):>6}   ${left:>10,.2f}")
    if odd:
        print("  CHECK BY HAND, not counted above: 5c or more for ten minutes or longer")
        for e in odd:
            print(f"    {e['game']:<44}{e['pair']:<14}"
                  f"{100 * statistics.median(s[1] for s in e['steps']):.1f}c for "
                  f"{(e['end'] - e['start']) / 60:.0f} min")


def section(label, eps):
    print(f"  {label}: {len(eps)} gaps")
    if not eps:
        return
    dur = [e["end"] - e["start"] for e in eps]
    print("    how long they lasted: " + "  ".join(
        f"{lab} {sum(lo <= d < hi for d in dur)}" for lab, lo, hi in
        (("<1s", 0, 1), ("1-2s", 1, 2), ("2-5s", 2, 5), ("5-15s", 5, 15),
         ("15s+", 15, float("inf")))))
    cut = sum(e["cut"] for e in eps)
    if cut:
        print(f"    ({cut} ended because a feed dropped, so they lasted at least that long)")
    print("    if both orders land this long after the gap opens:")
    for d in DELAYS:
        v = [x for x in (left_after(e, d) for e in eps) if x]
        print(f"      {d:>5.2f}s  {len(v):>5} still open   ${sum(x[3] for x in v):>10,.2f} in all"
              + (f"   with $1,000 a trade ${sum(x[3] * min(1, 1000 / x[2]) for x in v):>9,.2f}"
                 f"   median ${statistics.median(x[3] for x in v):,.2f}" if v else ""))
    top = sorted((e for e in eps if left_after(e, 1.0)), key=lambda e: -left_after(e, 1.0)[3])[:8]
    if top:
        print("    largest a full second after opening:")
    for e in top:
        edge, n, cost, profit = left_after(e, 1.0)
        print(f"      {e['game']:<44}{e['pair']:<14}{100 * edge:>5.1f}c {n:>8.0f} ct  "
              f"${profit:>8.2f} on ${cost:>9,.0f}  lasted {e['end'] - e['start']:.1f}s")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="test the key and stop")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--minutes", type=float, default=600)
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
    status = record(a.db[0], a.minutes, key_id, secret)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"status={status}\n")


if __name__ == "__main__":
    main()
