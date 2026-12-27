"""Read-only order books for NBA game winners on Kalshi and Polymarket US.

Both venues are CFTC-regulated and open to Texans 18+, which is the whole
reason they are the two legs here. Everything comes from public endpoints;
nothing in this module holds a key, signs anything or places an order.

Every game is normalised to the same shape: for each team, a ladder of the
prices at which you could *buy* "this team wins", cheapest first. That is the
only thing arb math needs, and it hides two venue quirks:

  Kalshi lists one market per team, and its book holds only bids. Buying
  "BOS wins" can be done two ways -- buy YES on the BOS market (lifting the
  best NO bid there, at 1 - that bid) or buy NO on the BKN market (lifting the
  best YES bid there). Both pay $1 if Boston wins, so both go in the ladder.

  Polymarket US lists one market per game with a `long` team. Buying the long
  team lifts the offers; buying the other team is selling the long side, which
  costs 1 - the long bid.

Note that this is Polymarket *US* (gateway.polymarket.us), not the
international clob.polymarket.com this repo recorded earlier. The
international venue cannot be traded from the US, so its prices are not
opportunities for us.

Polymarket US's public gateway is behind a CDN that caches each book for up to
30s (`cache-control: max-age=30`), so a book fetched now may show the market
as it was half a minute ago. Kalshi's is not cached. Each Game therefore
carries `quoted`: the moment its book was true, which is the fetch time less
the cache's `age` header. A cross-venue gap means something only when both
books were true at about the same moment.
"""

import datetime as dt
import re
import time
import urllib.error

import live_feeds as lf

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
PMUS = "https://gateway.polymarket.us/v1"
UA = "arbscan/0.1 (read-only)"
DEPTH = 10          # ladder levels kept per source; deeper never matters at these sizes

# Kalshi uses the NBA's own codes. Polymarket US differs on five teams.
PMUS_ALIAS = {"gs": "GSW", "no": "NOP", "ny": "NYK", "pho": "PHX", "sa": "SAS"}

MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

_last = {}


def _get(base, path, params=None, min_gap=0.06, quoted=False):
    """GET with per-host pacing and a retry on 429/5xx. Kalshi's public tier
    allows ~20 reads/s; 0.06s keeps us well under it. With quoted=True,
    return (data, when the response was true): the fetch time less however
    long a cache in between had held it."""
    gap = time.time() - _last.get(base, 0)
    if gap < min_gap:
        time.sleep(min_gap - gap)
    for attempt in range(3):
        try:
            _last[base] = time.time()
            if not quoted:
                return lf._json(base + path, params, ua=UA, timeout=20)
            data, hdr = lf._json(base + path, params, ua=UA, timeout=20, headers=True)
            try:
                age = float(hdr.get("Age") or 0)
            except ValueError:
                age = 0.0
            return data, time.time() - age
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed: {base}{path}")


class Game:
    """One game as one venue sees it."""

    def __init__(self, venue, date, away, home, ref, rules, start=None):
        self.venue = venue
        self.date = date            # local (ET) calendar date, as both venues key it
        self.away, self.home = away, home
        self.ref = ref              # venue's own id, for a human to find it
        self.rules = rules
        self.start = start          # ISO UTC tip-off, when the venue states it
        self.ladders = {away: [], home: []}   # team -> [(price, qty, leg)] ascending
        self.quoted = None          # epoch seconds at which the books were true
        self.markets = {}           # Kalshi: team -> ticker. Polymarket US: long/short -> team

    @property
    def key(self):
        return f"{self.date}:{self.away}@{self.home}"


# ----------------------------------------------------------------- Kalshi

def _kalshi_date(event_ticker):
    # KXNBAGAME-26DEC13BOSBKN -> 2026-12-13
    m = re.search(r"-(\d\d)([A-Z]{3})(\d\d)", event_ticker)
    return dt.date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))).isoformat()


def _kalshi_side(book_side):
    """Kalshi book side -> [(price, qty)] best (highest) bid first."""
    lv = [(float(p), float(q)) for p, q in (book_side or [])]
    return sorted(lv, key=lambda x: -x[0])


def kalshi_ladders(books, tickers, away, home):
    """{team: orderbook_fp} for a game's two markets -> {team: buy ladder}."""
    out = {}
    for team, other in ((away, home), (home, away)):
        lad = []
        # YES on this team's market: lift the NO bids there.
        for p, q in _kalshi_side(books[team].get("no_dollars"))[:DEPTH]:
            lad.append((round(1 - p, 4), q, f"YES {tickers[team]}"))
        # NO on the other team's market: lift the YES bids there.
        for p, q in _kalshi_side(books[other].get("yes_dollars"))[:DEPTH]:
            lad.append((round(1 - p, 4), q, f"NO {tickers[other]}"))
        out[team] = sorted(lad, key=lambda x: x[0])
    return out


def kalshi_yes_no(book, ticker, yes, no):
    """One Kalshi market as a question of its own -> {yes: ladder, no: ladder}."""
    return {yes: [(round(1 - p, 4), q, f"YES {ticker}")
                  for p, q in _kalshi_side(book.get("no_dollars"))[:DEPTH]],
            no: [(round(1 - p, 4), q, f"NO {ticker}")
                 for p, q in _kalshi_side(book.get("yes_dollars"))[:DEPTH]]}


def kalshi_books(tickers):
    """{ticker: orderbook_fp} for up to 100 markets in one uncached request."""
    got = _get(KALSHI, "/markets/orderbooks", {"tickers": tickers})["orderbooks"]
    return {b["ticker"]: b["orderbook_fp"] for b in got}


def kalshi_games(dates=None):
    """NBA game-winner books on Kalshi, keyed by Game.key."""
    events = _get(KALSHI, "/events", {"series_ticker": "KXNBAGAME", "status": "open",
                                      "limit": 200, "with_nested_markets": "true"})["events"]
    out = {}
    for ev in events:
        date = _kalshi_date(ev["event_ticker"])
        if dates and date not in dates:
            continue
        mk = {m["ticker"].rsplit("-", 1)[1]: m for m in ev.get("markets") or []}
        if len(mk) != 2:
            continue
        # Title is "Away vs Home", and the ticker tail is AWAYHOME.
        tail = ev["event_ticker"].split("-", 1)[1][7:]
        teams = list(mk)
        away = next((t for t in teams if tail.startswith(t)), teams[0])
        home = next(t for t in teams if t != away)
        any_m = next(iter(mk.values()))
        g = Game("kalshi", date, away, home, ev["event_ticker"],
                 any_m.get("rules_primary", "") + "\n" + any_m.get("rules_secondary", ""))
        books, when = {}, []
        for t, m in mk.items():
            data, q = _get(KALSHI, f"/markets/{m['ticker']}/orderbook", quoted=True)
            books[t] = data["orderbook_fp"]
            when.append(q)
        g.quoted = min(when)
        g.markets = {t: m["ticker"] for t, m in mk.items()}
        g.ladders = kalshi_ladders(books, g.markets, away, home)
        out[g.key] = g
    return out


# ---------------------------------------------------------- Polymarket US

def _pmus_events():
    evs, off = [], 0
    while True:
        page = _get(PMUS, "/events", {"tagSlug": "nba", "closed": "false",
                                      "limit": 100, "offset": off})["events"]
        evs += page
        if len(page) < 100:
            return evs
        off += 100


def _px(level):
    return float(level["px"]["value"]), float(level["qty"])


def pmus_ladders(book, slug, long_team, short_team):
    """A marketData book -> {team: buy ladder}. A market that is not open
    (suspended, halted, settling) still shows its last book, but nothing in it
    can be bought, so it yields empty ladders."""
    if book.get("state", "MARKET_STATE_OPEN") != "MARKET_STATE_OPEN":
        return {long_team: [], short_team: []}
    offers = sorted((_px(l) for l in book.get("offers") or []), key=lambda x: x[0])
    bids = sorted((_px(l) for l in book.get("bids") or []), key=lambda x: -x[0])
    return {long_team: [(p, q, f"BUY {slug}") for p, q in offers[:DEPTH]],
            short_team: [(round(1 - p, 4), q, f"SELL {slug}") for p, q in bids[:DEPTH]]}


def pmus_games(dates=None):
    """NBA game-winner books on Polymarket US, keyed by Game.key."""
    out = {}
    for ev in _pmus_events():
        if not re.match(r"^nba-[a-z]+-[a-z]+-\d{4}-\d\d-\d\d$", ev["slug"]):
            continue
        date = ev["slug"][-10:]
        if dates and date not in dates:
            continue
        mkt = next((m for m in ev["markets"]
                    if m.get("sportsMarketType") == "basketball_team_full_game_winner"), None)
        if not mkt or mkt.get("closed"):
            continue
        sides = {}
        for s in mkt["marketSides"]:
            ab = s["team"]["abbreviation"]
            sides[PMUS_ALIAS.get(ab, ab.upper())] = s
        if len(sides) != 2:
            continue
        away = next((t for t, s in sides.items() if s["team"].get("ordering") == "away"), None)
        if away is None:
            # Fall back to the slug's order, which is away-home.
            a = ev["slug"].split("-")[1]
            away = PMUS_ALIAS.get(a, a.upper())
        home = next(t for t in sides if t != away)
        long_team = next(t for t, s in sides.items() if s.get("long"))
        short_team = home if long_team == away else away

        g = Game("pmus", date, away, home, mkt["slug"], mkt.get("description", ""),
                 start=ev.get("startTime"))
        data, g.quoted = _get(PMUS, f"/markets/{mkt['slug']}/book", quoted=True)
        g.markets = {"long": long_team, "short": short_team}
        g.ladders = pmus_ladders(data["marketData"], mkt["slug"], long_team, short_team)
        out[g.key] = g
    return out


VENUES = {"kalshi": kalshi_games, "pmus": pmus_games}
