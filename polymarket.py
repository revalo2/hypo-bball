"""Read-only client for Polymarket's public endpoints.

Three hosts are involved:
  lb-api    -- the leaderboard (who is winning)
  data-api  -- per-wallet positions (what they hold)
  gamma-api -- market metadata (category, resolution status)

None of these require auth. This module never writes, trades, or signs anything.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

LB_API = "https://lb-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"

VALID_WINDOWS = ("1d", "7d", "30d", "all")

# Polite pacing. 20 wallets came back in ~8s unthrottled, so this costs little.
_MIN_INTERVAL = 0.15
_last_call = 0.0


def _get(url, params=None, retries=3, timeout=30):
    """GET returning parsed JSON, with backoff on transient failures."""
    global _last_call

    if params:
        url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"

    last_err = None
    for attempt in range(retries):
        gap = time.time() - _last_call
        if gap < _MIN_INTERVAL:
            time.sleep(_MIN_INTERVAL - gap)

        req = urllib.request.Request(url, headers={"User-Agent": "poly-bot/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                _last_call = time.time()
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError) as err:
            _last_call = time.time()
            last_err = err
            # 4xx other than 429 means the request itself is wrong; retrying won't help.
            status = getattr(err, "code", None)
            if status is not None and 400 <= status < 500 and status != 429:
                raise
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"GET failed after {retries} attempts: {url} ({last_err})")


def fetch_leaderboard(window="30d", top_n=20):
    """Top traders by realized+unrealized profit over the window.

    Returns [{rank, wallet, name, pnl}], rank 1 = most profitable.
    """
    if window not in VALID_WINDOWS:
        raise ValueError(f"window must be one of {VALID_WINDOWS}, got {window!r}")

    rows = _get(f"{LB_API}/profit", {"window": window, "limit": top_n})
    return [
        {
            "rank": i,
            "wallet": r["proxyWallet"],
            "name": r.get("name") or r.get("pseudonym") or r["proxyWallet"][:10],
            "pnl": float(r.get("amount") or 0.0),
        }
        for i, r in enumerate(rows, start=1)
    ]


def fetch_positions(wallet, min_value=0.0, page_size=500, max_pages=20):
    """Current open positions for one wallet, largest first.

    Sorted by current USD value descending, so once a page drops below
    min_value every remaining position does too and we can stop early.
    That sidesteps the 500-row page cap for most wallets.
    """
    out = []
    for page in range(max_pages):
        rows = _get(
            f"{DATA_API}/positions",
            {
                "user": wallet,
                "limit": page_size,
                "offset": page * page_size,
                "sortBy": "CURRENT",
                "sortDirection": "DESC",
            },
        )
        if not rows:
            break

        stop = False
        for r in rows:
            if float(r.get("currentValue") or 0.0) < min_value:
                stop = True
                break
            out.append(r)

        if stop or len(rows) < page_size:
            break

    return out


# data-api rejects offsets past this with HTTP 400.
MAX_TRADE_OFFSET = 10000


def fetch_trades(wallet, since_ts, page_size=500, max_pages=20):
    """Every fill for one wallet newer than since_ts (unix seconds).

    Results come back newest-first, so we stop as soon as a page runs past the
    cutoff rather than pulling the wallet's whole history.

    Returns (rows, complete). `complete` is False when the wallet traded so much
    that we hit the offset ceiling before reaching since_ts -- the rows are still
    valid, they just don't cover the full window. The busiest traders on the
    leaderboard hit this, and dropping them entirely would silently bias any
    analysis toward quieter accounts.
    """
    out = []
    complete = False

    for page in range(max_pages):
        offset = page * page_size
        if offset > MAX_TRADE_OFFSET:
            break
        try:
            rows = _get(
                f"{DATA_API}/trades",
                {"user": wallet, "limit": page_size, "offset": offset},
            )
        except (urllib.error.HTTPError, RuntimeError):
            break  # keep whatever we already have

        if not rows:
            complete = True
            break

        stop = False
        for r in rows:
            if r.get("timestamp", 0) < since_ts:
                stop = True
                break
            out.append(r)

        if stop or len(rows) < page_size:
            complete = True
            break

    return out, complete


def fetch_markets(condition_ids, chunk_size=20):
    """Market metadata keyed by conditionId, for the ids given.

    Gamma's condition_ids filter silently omits closed markets unless closed=true
    is passed -- a resolved market returns an empty list. Every settled market
    therefore needs a second lookup, without which resolutions are invisible and
    nothing ever settles.
    """
    ids = [c for c in dict.fromkeys(condition_ids) if c]
    markets = {}

    for i in range(0, len(ids), chunk_size):
        chunk = ids[i : i + chunk_size]
        for m in _get(f"{GAMMA_API}/markets", {"condition_ids": chunk}):
            cid = m.get("conditionId")
            if cid:
                markets[cid] = m

        missing = [c for c in chunk if c not in markets]
        if missing:
            for m in _get(f"{GAMMA_API}/markets",
                          {"condition_ids": missing, "closed": "true"}):
                cid = m.get("conditionId")
                if cid:
                    markets[cid] = m

    return markets


def is_sports(market):
    """Sports markets carry a sportsMarketType and/or a scheduled game start."""
    return bool(market.get("sportsMarketType")) or bool(market.get("gameStartTime"))


def game_start(market):
    """Scheduled start as a unix timestamp, or None for non-scheduled markets."""
    raw = market.get("gameStartTime")
    if not raw:
        return None
    import datetime as _dt

    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed.timestamp()


def resolution(market):
    """Final settlement for a closed market.

    Returns (status, prices) where status is one of:
      "open"     -- not settled yet
      "resolved" -- prices is the per-outcome payout, e.g. [0.0, 1.0]
      "void"     -- closed but all outcomes pay zero (invalidated market)
    """
    if not market.get("closed"):
        return "open", None

    raw = market.get("outcomePrices")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return "open", None
    if not raw:
        return "open", None

    prices = [float(p) for p in raw]
    if sum(prices) <= 0.0:
        return "void", prices
    return "resolved", prices
