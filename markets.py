"""Every contest that can be held both ways across Kalshi and Polymarket US.

A pair belongs here only if one contract on each venue is sure to pay exactly
$1 between them. That takes the same contest *and* the same rules, so each
league below was read on both venues (27 Dec 2026) and is one of three kinds:

  two    Two outcomes, overtime counts. Kalshi lists a market per team, and
         Polymarket US one market with a side per team. NFL ties pay $0.50 a
         side on both, so the pair still makes $1.
  soccer Three outcomes, so holding both teams is not enough. Instead each
         *team* is its own yes/no question, "wins inside 90 minutes", which
         both venues list: YES on one and NO on the other is always $1.
  loose  Two outcomes, but the venues treat a match that never starts
         differently (walkovers, long delays). Recorded, reported apart.

Left out: cricket, rugby and golf (ties and no-results differ or are not
stated alike), e-sports simulations and table tennis (the same names meet
several times a day, or Kalshi lists none), and futures, which lock money up
for months and do not need a fast recorder.

The danger is a wrong match, which looks exactly like free money. A game is
matched only if both teams' names agree, the start times fit, no other game
fits nearly as well, and both rule texts carry the wording their kind needs.
`python3 markets.py` prints every match and everything left over, for a person
to read.
"""

import argparse
import datetime as dt
import difflib
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import venues

ET = ZoneInfo("America/New_York")

# Polymarket US slug prefix -> (Kalshi series, kind)
LEAGUES = {
    "nba": ("KXNBAGAME", "two"), "cbb": ("KXNCAAMBGAME", "two"),
    "wcbb": ("KXNCAAWBGAME", "two"), "nhl": ("KXNHLGAME", "two"),
    "nfl": ("KXNFLGAME", "two"), "cfb": ("KXNCAAFGAME", "two"),
    "ahl": ("KXAHLGAME", "two"), "khl": ("KXKHLGAME", "two"),
    "shl": ("KXSHLGAME", "two"), "nll": ("KXNLLGAME", "two"),
    "eurolg": ("KXEUROLEAGUEGAME", "two"), "eurocup": ("KXEUROCUPGAME", "two"),
    "acb": ("KXACBGAME", "two"), "lba": ("KXBBSERIEAGAME", "two"),
    "aba": ("KXABAGAME", "two"), "gbl": ("KXGBLGAME", "two"),
    "bbl": ("KXBBLGAME", "two"), "lnb": ("KXLNBELITEGAME", "two"),
    "fra2": ("KXLNBELITE2GAME", "two"), "koris": ("KXKORISLIIGAGAME", "two"),
    "cba": ("KXCBAGAME", "two"), "jpbl": ("KXJBLEAGUEGAME", "two"),
    "jpbl2": ("KXBLEAGUEONEGAME", "two"), "nbl": ("KXNBLGAME", "two"),
    "kbl": ("KXKBLGAME", "two"), "cznbl": ("KXCZENBLGAME", "two"),
    "slb": ("KXSLBGAME", "two"), "svkbl": ("KXSBLGAME", "two"),
    "lkl": ("KXLKLGAME", "two"), "bsl": ("KXBSLGAME", "two"),
    "denbl": ("KXDBBFGAME", "two"), "autbl": ("KXAUTBSLGAME", "two"),
    "vtb": ("KXVTBGAME", "two"),
    "epl": ("KXEPLGAME", "soccer"), "eflch": ("KXEFLCHAMPIONSHIPGAME", "soccer"),
    "efl1": ("KXEFLL1GAME", "soccer"), "efl2": ("KXEFLL2GAME", "soccer"),
    "engnl": ("KXENGNLGAME", "soccer"), "scp": ("KXSCOTTISHPREMGAME", "soccer"),
    "lal": ("KXLALIGAGAME", "soccer"), "sea": ("KXSERIEAGAME", "soccer"),
    "srb": ("KXSERIEBGAME", "soccer"), "lg1": ("KXLIGUE1GAME", "soccer"),
    "ligpor": ("KXLIGAPORTUGALGAME", "soccer"), "bel1": ("KXBELGIANPLGAME", "soccer"),
    "uaepl": ("KXUAEPLGAME", "soccer"), "egpl": ("KXEGYPLGAME", "soccer"),
    "thai1": ("KXTHAIL1GAME", "soccer"), "mysl": ("KXMYSLGAME", "soccer"),
    "idnsl": ("KXIDNSLGAME", "soccer"), "btla": ("KXBOTOLAGAME", "soccer"),
    "acle": ("KXAFCCLGAME", "soccer"),
    "pdcdarts": ("KXDARTSMATCH", "loose"), "itfme": ("KXITFMATCH", "loose"),
    "itfwo": ("KXITFWMATCH", "loose"), "sixkings": ("KXSIXKINGSMATCH", "loose"),
    "dota2": ("KXDOTA2GAME", "loose"), "cs2": ("KXCS2GAME", "loose"),
    "valorant": ("KXVALORANTGAME", "loose"),
}
WINNER = ("_full_game_winner", "_full_time_winner", "_match_winner")

# Words that name a kind of club rather than which club.
FILLER = {"fc", "afc", "cf", "cfc", "sc", "ac", "as", "bc", "bk", "kk", "hc", "ks", "ud", "cd",
          "sk", "us", "ss", "club", "the", "de", "la", "le", "of", "and", "w", "team", "esports",
          "gaming", "basket", "basketball", "calcio"}


# ------------------------------------------------------------------ names

def tokens(name):
    s = unicodedata.normalize("NFKD", (name or "").replace("ø", "o").replace("ł", "l"))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    w = re.findall(r"[a-z0-9]+", re.sub(r"['’.`]", "", s))
    # "St. Thomas" is a saint, "Fresno St." a state school.
    w = [("saint" if i == 0 else "state") if x == "st" else x for i, x in enumerate(w)]
    kept = [x for x in w if x not in FILLER]
    return kept or w


def _tok(a, b):
    if a == b:
        return 1.0
    short, long_ = sorted((a, b), key=len)
    if long_.startswith(short) and (len(short) == 1 or len(short) >= 3):
        return 0.9
    if len(short) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
        return 0.8
    return 0.0


def similarity(a, b):
    """0..1. Half for how much of the shorter name is found in the longer one
    ("Tampa Bay" in "Tampa Bay Lightning"), half for how much of both agrees,
    which is what separates "Texas" from "Texas Tech"."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    left, got = list(tb), 0.0
    for x in ta:
        best = max(left, key=lambda y: _tok(x, y), default=None)
        if best is not None and _tok(x, best) > 0:
            got += _tok(x, best)
            left.remove(best)
    return 0.5 * got / min(len(ta), len(tb)) + got / (len(ta) + len(tb))


def side_similarity(k, p):
    """k is {name, code} on Kalshi, p {names, code} on Polymarket US."""
    s = max(similarity(k["name"], n) for n in p["names"])
    # "Florida St." (FSU) is listed as plain "FSU" on the other side.
    if k["code"].lower() in {p["code"].lower()} | {n.lower() for n in p["names"]}:
        s = max(s, 0.6) + 0.1
    return min(s, 1.0)


# ------------------------------------------------------------------ venues

def _epoch(s):
    if not s:
        return None
    head, _, frac = s.rstrip("Z").partition(".")
    return dt.datetime.fromisoformat(f"{head}.{(frac + '000000')[:6]}+00:00").timestamp()


def _rules_ok(text, kind):
    t = text.lower()
    if kind == "soccer":
        return "90 minutes" in t
    return "48 hours" in t if kind == "two" else True


def kalshi_contests(events, kind):
    """Open Kalshi events -> [{teams, ends, ticker}]."""
    out = []
    for ev in events:
        ms = {m["ticker"].rsplit("-", 1)[1]: m for m in ev.get("markets") or []
              if m.get("status") in (None, "active", "open")}
        tie = ms.pop("TIE", None)
        if len(ms) != 2 or bool(tie) != (kind == "soccer"):
            continue
        if not all(_rules_ok(m.get("rules_primary", "") + (m.get("rules_secondary") or ""), kind)
                   for m in ms.values()):
            continue
        any_m = next(iter(ms.values()))
        out.append({"event": ev["event_ticker"], "title": ev.get("title", ""),
                    "ends": _epoch(any_m.get("occurrence_datetime")
                                   or any_m.get("expected_expiration_time")),
                    "teams": [{"name": m.get("yes_sub_title") or c, "code": c, "ticker": m["ticker"]}
                              for c, m in ms.items()]})
    return out


def pmus_contests(events, kind):
    """Open Polymarket US events of one league -> [{teams, start, slug}]. For
    soccer each team carries its own market slug, for the rest its side."""
    out = []
    for ev in events:
        ms = [m for m in ev.get("markets") or []
              if str(m.get("sportsMarketType")).endswith(WINNER) and not m.get("closed")
              and _rules_ok(m.get("description", ""), kind)]
        teams = []
        if kind == "soccer":
            for m in ms:
                yes = next((s for s in m["marketSides"] if s.get("long")), None)
                if yes and yes.get("team") and yes.get("description") == "Yes":
                    teams.append(dict(_team(yes), slug=m["slug"]))
        elif len(ms) == 1:
            teams = [dict(_team(s), slug=ms[0]["slug"], long=bool(s.get("long")))
                     for s in ms[0]["marketSides"] if s.get("team")]
            if sum(t["long"] for t in teams) != 1:
                continue
        # A soccer event may list a market for only one of the teams as yet.
        if len(teams) == 2 and teams[0]["code"] != teams[1]["code"]:
            out.append({"slug": ev["slug"], "title": ev.get("title", ""),
                        "start": _epoch(ev.get("startTime")), "teams": teams})
    return out


def _team(side):
    t = side["team"]
    names = {t.get("name"), t.get("safeName")} - {None, ""}
    return {"code": t.get("abbreviation") or "", "names": sorted(names) or ["?"]}


# --------------------------------------------------------------- matching

# Kalshi gives an expected end, always 3h after the start Polymarket US gives,
# except that one-on-one events may carry one time for a whole session.
WINDOW_H = {"two": (0, 7.5), "soccer": (0, 7.5), "loose": (-54, 9)}


def fit(k, p, kind="two"):
    """(score, swapped?) for one Kalshi and one Polymarket US contest. The
    score is the two teams' mean similarity, or 0 if either is a poor match or
    if it is unclear which team is which."""
    lo, hi = WINDOW_H[kind]
    if not k["ends"] or not p["start"] or not lo <= (k["ends"] - p["start"]) / 3600 <= hi:
        return 0.0, False
    m = [[side_similarity(a, b) for b in p["teams"]] for a in k["teams"]]
    same, swap = (m[0][0], m[1][1]), (m[0][1], m[1][0])
    best, other = (same, swap) if sum(same) >= sum(swap) else (swap, same)
    weak, strong = min(best), max(best)
    # One team all but certain lets the other be spelled quite differently:
    # nobody plays two games at once.
    if not (weak >= 0.6 or (strong >= 0.9 and weak >= 0.4)):
        return 0.0, False
    # Which is which must be plain too. Michigan v Michigan State is, but only
    # because both names are exact.
    if sum(best) - sum(other) < (0.2 if weak >= 0.99 else 0.5):
        return 0.0, False
    return sum(best) / 2, best is swap


def match(ks, ps, kind="two"):
    """Pair contests up. A match must be each side's clear favourite."""
    fits = [(fit(k, p, kind), i, j) for i, k in enumerate(ks) for j, p in enumerate(ps)]
    fits = sorted(((f, i, j) for f, i, j in fits if f[0] > 0), key=lambda x: -x[0][0])
    out = []
    for (score, swapped), i, j in fits:
        rival = max([f[0] for f, a, b in fits if (a == i) != (b == j)], default=0)
        if score - rival >= 0.15:
            out.append((ks[i], ps[j], swapped, score))
    return out


# ------------------------------------------------------------------ pairs

class Pair:
    """One question with two answers, `sides`, buyable on both venues."""

    def __init__(self, league, kind, date, sides, start, tickers, slug, long_side, title, score):
        self.league, self.kind = league, kind
        self.sides = sides              # (a, b): exactly one of them pays $1
        self.start = start              # epoch
        self.tickers = tickers          # Kalshi: {side: ticker}, or {yes side: ticker}
        self.slug, self.long = slug, long_side
        self.title, self.score = title, score
        self.key = f"{league}/{date}:{sides[0]}@{sides[1]}"

    def kalshi(self, books):
        if len(self.tickers) == 2:
            return venues.kalshi_ladders({s: books[t] for s, t in self.tickers.items()},
                                         self.tickers, *self.sides)
        t = self.tickers[self.sides[0]]
        return venues.kalshi_yes_no(books[t], t, *self.sides)

    def pmus(self, book):
        short = next(s for s in self.sides if s != self.long)
        return venues.pmus_ladders(book, self.slug, self.long, short)


def build(league, kind, matched):
    out = []
    for k, p, swapped, score in matched:
        kt = k["teams"]
        pt = p["teams"][::-1] if swapped else p["teams"]       # now in Kalshi's order
        date = dt.datetime.fromtimestamp(p["start"], ET).date().isoformat()
        title = f"{k['title']}  =  {p['title']}"
        if kind == "soccer":
            for a, b, other in ((kt[0], pt[0], kt[1]), (kt[1], pt[1], kt[0])):
                sides = (a["code"], f"not-{a['code']}-v-{other['code']}")
                out.append(Pair(league, kind, date, sides, p["start"], {sides[0]: a["ticker"]},
                                b["slug"], sides[0], title, score))
        else:
            sides = (kt[0]["code"], kt[1]["code"])
            out.append(Pair(league, kind, date, sides, p["start"],
                            {t["code"]: t["ticker"] for t in kt}, pt[0]["slug"],
                            sides[0] if pt[0]["long"] else sides[1], title, score))
    return out


def fetch_pmus(workers=6):
    """All open events. ~40 slow pages, so a few at a time."""
    def page(off):
        return venues._get(venues.PMUS, "/events", {"closed": "false", "limit": 100,
                                                    "offset": off})["events"]
    evs, off = {}, 0
    with ThreadPoolExecutor(workers) as pool:
        while True:
            pages = list(pool.map(page, range(off, off + 100 * workers, 100)))
            for ev in (e for pg in pages for e in pg):
                evs[ev["slug"]] = ev            # paging can repeat one as the list shifts
            if any(len(pg) < 100 for pg in pages):
                return list(evs.values())
            off += 100 * workers


def fetch_kalshi(series):
    return venues._get(venues.KALSHI, "/events", {"series_ticker": series, "status": "open",
                                                  "limit": 200, "with_nested_markets": "true"})["events"]


def discover(now, ahead_h, behind_h=6.0, leftovers=None, pm_events=None, kalshi=fetch_kalshi,
             failed=None):
    """Pairs that start within `ahead_h` hours, or started within `behind_h`.
    Leagues Kalshi could not list are added to the set `failed`."""
    by = {}
    for ev in pm_events if pm_events is not None else fetch_pmus():
        start = _epoch(ev.get("startTime"))
        lg = ev["slug"].split("-")[0]
        if lg in LEAGUES and start and -behind_h <= (start - now) / 3600 <= ahead_h:
            by.setdefault(lg, []).append(ev)
    def listed(lg):
        try:
            return kalshi(LEAGUES[lg][0])
        except Exception as e:                  # one league's outage is not fatal
            print(f"  {lg}: {e}")
            if failed is not None:
                failed.add(lg)
            return []

    with ThreadPoolExecutor(4) as pool:
        theirs = dict(zip(by, pool.map(listed, by)))
    out = []
    for lg, evs in by.items():
        kind = LEAGUES[lg][1]
        ks = kalshi_contests(theirs[lg], kind)
        ps = pmus_contests(evs, kind)
        got = match(ks, ps, kind)
        out += build(lg, kind, got)
        if leftovers is not None:
            used = {id(p) for _, p, _, _ in got}
            usedk = {id(k) for k, _, _, _ in got}
            leftovers[lg] = ([p["title"] for p in ps if id(p) not in used],
                             [k["title"] for k in ks if id(k) not in usedk and k["ends"]
                              and -behind_h <= (k["ends"] - now) / 3600 <= ahead_h + 2])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ahead", type=float, default=24, help="hours ahead to look")
    a = ap.parse_args()
    left = {}
    pairs = discover(dt.datetime.now().timestamp(), a.ahead, leftovers=left)
    for lg in left:
        mine = [p for p in pairs if p.league == lg]
        print(f"\n{lg} ({LEAGUES[lg][1]}): {len(mine)} pairs")
        for p in sorted(mine, key=lambda p: p.score):
            print(f"  {p.score:.2f}  {p.title}   [{p.key}]")
        for name, titles in zip(("Polymarket US", "Kalshi"), left[lg]):
            if titles:
                print(f"  only on {name}: " + "; ".join(titles))
    print(f"\n{len(pairs)} pairs")


if __name__ == "__main__":
    main()
