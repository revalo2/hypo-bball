"""Live feeds: ESPN win-probability spikes and Polymarket order books.

Both pollers stamp every observation with local wall-clock at the moment the
response lands, so the recorder can line them up afterwards and answer the
question the historical data could not: does the game feed move first, and by
how much?

Polling adds jitter -- roughly the poll interval -- so a measured lead is only
trustworthy well above that. Treat sub-2s readings as noise.
"""

import datetime as dt
import json
import ssl
import time
import urllib.parse
import urllib.request

ESPN_WEB = "https://site.web.api.espn.com/apis/site/v2/sports"
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports"
CLOB = "https://clob.polymarket.com"

LEAGUE_PATH = {"mlb": "baseball/mlb", "wnba": "basketball/wnba",
               "nfl": "football/nfl", "nba": "basketball/nba"}


def _ssl_context():
    """A context with a real CA bundle.

    Homebrew's Python ships no root certificates for urllib, so every HTTPS
    call here fails verification even though `requests`-based libraries in the
    same venv work (they carry certifi). Borrow certifi's bundle when it is
    installed and fall back to the system default otherwise, which is what
    /usr/bin/python3 does on its own.
    """
    global _SSL_CTX
    if _SSL_CTX is None:
        try:
            import certifi
            _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


_SSL_CTX = None


def _json(url, params=None, ua="Mozilla/5.0", timeout=15, headers=False):
    """GET and parse JSON; with headers=True, return (data, response headers)."""
    if params:
        url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        data = json.loads(resp.read().decode())
        return (data, resp.headers) if headers else data


def live_games(league):
    """Games currently in progress."""
    sb = _json(f"{ESPN_SITE}/{LEAGUE_PATH[league]}/scoreboard")
    out = []
    for e in sb.get("events", []):
        if e["status"]["type"]["state"] != "in":
            continue
        comp = e["competitions"][0]
        teams = {c["homeAway"]: c["team"]["abbreviation"].lower() for c in comp["competitors"]}
        out.append({"id": e["id"], "name": e["name"], "date": e["date"][:10],
                    "home": teams.get("home"), "away": teams.get("away"),
                    "short": e.get("shortName", e["name"])})
    return out


class EspnFeed:
    """Polls one game and emits win-probability jumps as they appear."""

    # A play older than this when first seen is history, not news.
    MAX_STALENESS_S = 90

    def __init__(self, league, game_id, jump_threshold):
        self.league = league
        self.game_id = game_id
        self.jump = jump_threshold
        self.last_wp = None
        self.seen = set()
        self.last_poll = 0.0
        self.primed = False   # first poll absorbs the game so far, silently
        self.history = {}     # order_key -> home_win_pct, every entry ever seen

    @staticmethod
    def _wallclock_ts(play):
        wall = play.get("wallclock")
        if not wall:
            return None
        try:
            return dt.datetime.strptime(wall, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=dt.timezone.utc).timestamp()
        except ValueError:
            return None

    @classmethod
    def _order_key(cls, play, index):
        """Chronological position of a play within its game.

        Wallclock first, with the play's index in plays[] breaking ties -- both
        are monotonic along the win-probability array. `sequenceNumber` is NOT:
        it counts pitches within an at-bat and restarts, so ordering by it
        scrambles the game and every delta gets the wrong baseline.
        """
        return (cls._wallclock_ts(play) or 0.0, index)

    def _predecessor_pct(self, key):
        """Win probability at the closest known play before `key`."""
        if key is None:
            return None
        best_key = None
        for k in self.history:
            if k < key and (best_key is None or k > best_key):
                best_key = k
        return None if best_key is None else self.history[best_key]

    def poll(self):
        """Returns (observed_at, [spikes]). Spikes are new since the last call."""
        s = _json(f"{ESPN_WEB}/{LEAGUE_PATH[self.league]}/summary",
                  {"event": self.game_id})
        observed_at = time.time()

        play_list = s.get("plays", [])
        plays = {p["id"]: p for p in play_list}
        index_of = {p["id"]: i for i, p in enumerate(play_list)}
        wps = s.get("winprobability") or []
        spikes = []

        # Index everything first, so a predecessor is available even when the
        # array arrives out of order.
        fresh = []
        for entry in wps:
            pid = entry.get("playId")
            if not pid:
                continue
            play = plays.get(pid)
            key = self._order_key(play, index_of[pid]) if play else None
            try:
                pct = float(entry["homeWinPercentage"])
            except (KeyError, TypeError, ValueError):
                continue
            if key is not None and key not in self.history:
                fresh.append((key, pid, pct))
            if key is not None:
                self.history[key] = pct

        for key, pid, home_pct in sorted(fresh):
            if pid in self.seen:
                continue
            self.seen.add(pid)
            self.last_wp = home_pct

            # The first poll sees the whole game at once. Absorb it without
            # emitting -- otherwise every play since first pitch reads as a
            # fresh spike and gets traded at the current price.
            if not self.primed:
                continue

            play = plays.get(pid)
            if play is None:
                continue   # cannot attribute it to a play; do not act on it

            # Diff against this play's CHRONOLOGICAL predecessor, found by the
            # play's own sequence -- not by array position and not by whatever
            # we processed last. ESPN backfills entries for earlier plays after
            # later ones are already published, and it does not always deliver
            # the array in order; either one makes a routine out look like a
            # 30-point swing when the baseline is the wrong moment.
            prev_pct = self._predecessor_pct(key)
            if prev_pct is None:
                continue
            delta = home_pct - prev_pct
            if abs(delta) < self.jump:
                continue
            wall = play.get("wallclock")
            wall_ts = None
            if wall:
                try:
                    wall_ts = dt.datetime.strptime(wall, "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=dt.timezone.utc).timestamp()
                except ValueError:
                    pass

            # Second guard: if ESPN backfills an old play, its wallclock gives
            # it away. Record it, but never treat it as actionable.
            stale = False
            if wall_ts is not None and observed_at - wall_ts > self.MAX_STALENESS_S:
                stale = True

            spikes.append({
                "stale": stale,
                "play_id": pid,
                "observed_at": observed_at,     # when WE saw it
                "wallclock_ts": wall_ts,        # when ESPN says it happened
                "home_win_pct": home_pct,
                "delta": delta,
                "text": str(play.get("text", ""))[:140],
                "scoring": bool(play.get("scoringPlay")),
            })

        if not self.primed:
            self.primed = True
            spikes = []

        self.last_poll = observed_at
        return observed_at, spikes

    def status(self):
        try:
            s = _json(f"{ESPN_WEB}/{LEAGUE_PATH[self.league]}/summary",
                      {"event": self.game_id})
            comp = s.get("header", {}).get("competitions", [{}])[0]
            return comp.get("status", {}).get("type", {}).get("state", "unknown")
        except Exception:
            return "unknown"


class BookFeed:
    """Polls the order book for one outcome token."""

    def __init__(self, token_id, label=""):
        self.token_id = token_id
        self.label = label

    def poll(self):
        """Best bid/ask plus the observation timestamp, or None if unavailable."""
        try:
            b = _json(f"{CLOB}/book", {"token_id": self.token_id}, ua="poly-bot/1.0")
        except Exception:
            return None
        observed_at = time.time()

        bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids", [])]
        asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks", [])]
        if not bids and not asks:
            return None

        best_bid = max((p for p, _ in bids), default=None)
        best_ask = min((p for p, _ in asks), default=None)
        mid = None
        if best_bid is not None and best_ask is not None:
            mid = (best_bid + best_ask) / 2

        return {
            "observed_at": observed_at,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid": mid,
            "spread": None if mid is None else best_ask - best_bid,
            # depth available at the touch, for sizing and fill realism
            "bid_size": sum(s for p, s in bids if p == best_bid) if best_bid else 0.0,
            "ask_size": sum(s for p, s in asks if p == best_ask) if best_ask else 0.0,
        }


class BookStream:
    """Event-driven order books over the CLOB websocket.

    Polling the book once a second puts a second of jitter on every timestamp,
    which is most of the error bar when the effect being measured is 5-15
    seconds wide. This pushes updates instead, so a quote is stamped when it
    actually changed.

    Runs a background thread and reconnects on failure. `latest()` returns the
    same shape as BookFeed.poll(), so callers can use either.
    """

    URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    READ_TIMEOUT = 20      # a quiet book is normal; see _run
    PING_EVERY = 25        # keepalive so the server does not drop us

    def __init__(self, token_ids, on_update=None):
        import threading

        self.token_ids = list(token_ids)
        self.on_update = on_update or (lambda token_id, quote: None)
        self._state = {}
        self._books = {}          # token -> {"bids": {px: sz}, "asks": {px: sz}}
        self._lock = threading.Lock()
        self._thread = None
        self._stop = False
        self.connected = False
        self.messages = 0
        self.reconnects = 0
        self.last_error = None

    # ------------------------------------------------------------------ thread

    def start(self):
        import threading

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop = True

    def _run(self):
        import socket as _socket

        import wsclient

        backoff = 1.0
        while not self._stop:
            ws = None
            try:
                ws = wsclient.WebSocket(self.URL, timeout=self.READ_TIMEOUT)
                ws.send_json({"assets_ids": self.token_ids, "type": "market"})
                self.connected = True
                backoff = 1.0
                last_ping = time.time()
                while not self._stop:
                    try:
                        msg = ws.recv()
                    except (_socket.timeout, TimeoutError):
                        # Quiet book, not a dead socket. Between innings there
                        # is simply nothing to send; tearing the connection
                        # down here caused a reconnect every 20 seconds.
                        if time.time() - last_ping > self.PING_EVERY:
                            ws.ping()
                            last_ping = time.time()
                        continue
                    if msg is None:
                        continue
                    self.messages += 1
                    self._handle(msg)
                    if time.time() - last_ping > self.PING_EVERY:
                        ws.ping()
                        last_ping = time.time()
            except Exception as err:
                self.last_error = str(err)[:120]
                self.connected = False
                if not self._stop:
                    self.reconnects += 1
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
            finally:
                if ws:
                    try:
                        ws.close()
                    except Exception:
                        pass

    # ----------------------------------------------------------------- parsing

    def _handle(self, raw):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        for item in (data if isinstance(data, list) else [data]):
            kind = item.get("event_type")
            if kind == "book":
                self._on_book(item)
            elif kind == "price_change":
                self._on_price_change(item)

    def _on_book(self, item):
        token = item.get("asset_id")
        if token not in self.token_ids:
            return
        bids = {float(x["price"]): float(x["size"]) for x in item.get("bids", [])}
        asks = {float(x["price"]): float(x["size"]) for x in item.get("asks", [])}
        with self._lock:
            self._books[token] = {"bids": bids, "asks": asks}
        self._publish(token, self._derive(token))

    def _on_price_change(self, item):
        # Each entry carries the resulting best bid/ask, so the touch is
        # authoritative even if our level bookkeeping drifts.
        for ch in item.get("price_changes") or []:
            token = ch.get("asset_id")
            if token not in self.token_ids:
                continue
            try:
                price = float(ch["price"])
                size = float(ch["size"])
            except (KeyError, TypeError, ValueError):
                continue

            with self._lock:
                book = self._books.setdefault(token, {"bids": {}, "asks": {}})
                side = "bids" if str(ch.get("side", "")).upper() == "BUY" else "asks"
                if size <= 0:
                    book[side].pop(price, None)
                else:
                    book[side][price] = size

            quote = self._derive(token)
            for field, key in (("best_bid", "best_bid"), ("best_ask", "best_ask")):
                if ch.get(key) is not None:
                    try:
                        quote[field] = float(ch[key])
                    except (TypeError, ValueError):
                        pass
            if quote["best_bid"] is not None and quote["best_ask"] is not None:
                quote["mid"] = (quote["best_bid"] + quote["best_ask"]) / 2
                quote["spread"] = quote["best_ask"] - quote["best_bid"]
            self._publish(token, quote)

    def _derive(self, token):
        with self._lock:
            book = self._books.get(token, {"bids": {}, "asks": {}})
            bids, asks = book["bids"], book["asks"]
            best_bid = max(bids) if bids else None
            best_ask = min(asks) if asks else None
            return {
                "observed_at": time.time(),
                "best_bid": best_bid,
                "best_ask": best_ask,
                "mid": None if None in (best_bid, best_ask) else (best_bid + best_ask) / 2,
                "spread": None if None in (best_bid, best_ask) else best_ask - best_bid,
                "bid_size": bids.get(best_bid, 0.0) if best_bid else 0.0,
                "ask_size": asks.get(best_ask, 0.0) if best_ask else 0.0,
            }

    def _publish(self, token, quote):
        if quote["best_bid"] is None and quote["best_ask"] is None:
            return
        with self._lock:
            self._state[token] = quote
        try:
            self.on_update(token, quote)
        except Exception:
            pass

    def latest(self, token_id):
        with self._lock:
            q = self._state.get(token_id)
            return dict(q) if q else None
