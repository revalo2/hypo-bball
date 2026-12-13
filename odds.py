"""Sportsbook moneylines as a fair-value reference. Read-only, optional.

Sports betting is not legal in Texas, so nothing here is a leg to trade. The
books are used the way a desk uses a sharp line: remove the margin, call the
result the fair probability, and ask whether a prediction-market ask is below
it. That is a one-legged value bet, not an arb -- it can lose.

Pinnacle is the reference when it is quoted, since it is the book that takes
sharp action and moves on it; otherwise the median of every book's de-vigged
price. Odds come from The Odds API (the-odds-api.com). Its free tier is 500
credits a month and one call here costs 2 (h2h x two regions), so the
recorder polls it far less often than the exchanges.

    export ODDS_API_KEY=...      # from the-odds-api.com; never commit it
"""

import datetime as dt
import os
import statistics
from zoneinfo import ZoneInfo

import arb
import live_feeds as lf

URL = "https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
ET = ZoneInfo("America/New_York")

NBA = {
    "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
    "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
    "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
    "Los Angeles Clippers": "LAC", "LA Clippers": "LAC", "Los Angeles Lakers": "LAL",
    "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NOP", "New York Knicks": "NYK",
    "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI",
    "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC",
    "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR", "Utah Jazz": "UTA",
    "Washington Wizards": "WAS",
}


def key():
    return os.environ.get("ODDS_API_KEY")


def fair_lines(api_key=None):
    """{game_key: {"p": {team: fair_prob}, "source": str, "books": n}}.

    The game key matches venues.Game.key: ET calendar date, away@home.
    """
    api_key = api_key or key()
    if not api_key:
        return {}
    data = lf._json(URL, {"apiKey": api_key, "regions": "us,eu", "markets": "h2h",
                          "oddsFormat": "decimal"}, ua="arbscan/0.1")
    out = {}
    for ev in data:
        home, away = NBA.get(ev["home_team"]), NBA.get(ev["away_team"])
        if not home or not away:
            continue
        start = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        gkey = f"{start.astimezone(ET).date().isoformat()}:{away}@{home}"
        per_book = {}
        for bk in ev.get("bookmakers", []):
            m = next((m for m in bk.get("markets", []) if m["key"] == "h2h"), None)
            if not m:
                continue
            px = {NBA.get(o["name"]): o["price"] for o in m["outcomes"]}
            if away in px and home in px:
                pa, ph = arb.devig([px[away], px[home]])
                per_book[bk["key"]] = {away: pa, home: ph}
        if not per_book:
            continue
        if "pinnacle" in per_book:
            p, src = per_book["pinnacle"], "pinnacle"
        else:
            pa = statistics.median(b[away] for b in per_book.values())
            p, src = {away: pa, home: 1 - pa}, "median"
        out[gkey] = {"p": p, "source": src, "books": len(per_book)}
    return out
