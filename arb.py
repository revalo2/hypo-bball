"""Fee- and depth-aware arbitrage math for two-outcome games.

An NBA game has exactly two outcomes and no draw (overtime counts on both
venues), so holding one contract on each team pays exactly $1 whatever
happens. The trade is an arb when the pair costs less than that *after* the
taker fee on each leg, which both venues charge as

    fee per contract = theta * p * (1 - p)

so it peaks at 50c and vanishes at the extremes. Defaults are what an account
trading through the APIs pays, and are overridable from the command line:

  Kalshi         theta 0.07    (sports series carry fee multiplier 1)
  Polymarket US  theta 0.0695  (flat for API orders, docs.polymarket.us/fees,
                                read 26 Dec 2026; by hand in the app a new
                                account pays 0.11)

Until 31 Dec 2026 Polymarket US also rebates 70% of API taker fees, paid daily,
which makes its effective theta 0.0209 (PMUS_REBATED).

A top-of-book number is not an opportunity: the size behind it is the other
half. `walk` eats both ladders level by level while the *marginal* pair still
clears, and reports how many contracts that is and what they earn.

What this does not price: Kalshi rounds each fill to its balance precision
(1c for FCM accounts, 0.01c for direct ones), capital is locked on both
venues until settlement, and a game cancelled outright settles at a "fair"
price on both venues -- not $1 -- so the pair is only riskless for games that
are played.
"""

THETA = {"kalshi": 0.07, "pmus": 0.0695}
PMUS_REBATED = 0.0695 * 0.30


def fee(theta, p):
    return theta * p * (1 - p)


def all_in(theta, p):
    """Cost of one contract bought at p, fee included."""
    return p + fee(theta, p)


def walk(lad_a, theta_a, lad_b, theta_b, min_edge=0.0):
    """Buy team A off lad_a and team B off lad_b, one-for-one, while each
    marginal pair still costs less than 1 - min_edge.

    Ladders are [(price, qty, leg)] ascending. Returns a dict with the
    top-of-book net edge (which may be negative: that is the gap), and the
    contracts, dollars in and profit the depth actually supports.
    """
    if not lad_a or not lad_b:
        return None
    top = 1 - all_in(theta_a, lad_a[0][0]) - all_in(theta_b, lad_b[0][0])
    i = j = 0
    ra, rb = lad_a[0][1], lad_b[0][1]
    contracts = cost = profit = 0.0
    worst = None
    while i < len(lad_a) and j < len(lad_b):
        pa, pb = lad_a[i][0], lad_b[j][0]
        unit = all_in(theta_a, pa) + all_in(theta_b, pb)
        edge = 1 - unit
        if edge <= min_edge:
            break
        q = min(ra, rb)
        contracts += q
        cost += q * unit
        profit += q * edge
        worst = edge
        ra -= q
        rb -= q
        if ra <= 1e-9:
            i += 1
            ra = lad_a[i][1] if i < len(lad_a) else 0
        if rb <= 1e-9:
            j += 1
            rb = lad_b[j][1] if j < len(lad_b) else 0
    return {"top_edge": top, "gross": 1 - lad_a[0][0] - lad_b[0][0],
            "contracts": contracts, "cost": cost, "profit": profit,
            "worst_edge": worst, "px_a": lad_a[0][0], "px_b": lad_b[0][0],
            "leg_a": lad_a[0][2], "leg_b": lad_b[0][2]}


def pairs(games, theta=THETA, min_edge=0.0):
    """Every way to hold both sides of one game across the venues given.

    `games` maps venue -> Game for a single matched game. Same-venue pairs are
    included on purpose: Kalshi's two team markets are separate books and can
    disagree with each other. (On Polymarket US both teams come from one book,
    so that pair is always >= $1 and simply never fires.)
    """
    out = []
    any_g = next(iter(games.values()))
    a, b = any_g.away, any_g.home
    for va, ga in games.items():
        for vb, gb in games.items():
            r = walk(ga.ladders.get(a), theta[va], gb.ladders.get(b), theta[vb], min_edge)
            if r:
                r.update(venue_a=va, venue_b=vb, team_a=a, team_b=b)
                out.append(r)
    return out


def devig(prices):
    """Decimal odds for both outcomes -> fair probabilities, margin removed
    proportionally. Proportional over-weights the favourite slightly versus
    power or Shin methods; at NBA margins (~2-4%) the difference is a few
    tenths of a cent."""
    inv = [1 / p for p in prices]
    s = sum(inv)
    return [x / s for x in inv]
