# hypo bball

Tests one hypothesis: **when a team enters the bonus, does scoring go up?**

The idea was that a team in the penalty either plays softer to avoid fouling, or
keeps its aggression and hands the opponent free throws — and that either branch
should lift the total. It is a good hypothesis, with a mechanism behind it that
is better than the one it was pitched with: free throws stop the clock, so a
bonus foul ends a possession without spending any of the window it was scored
in. Two separate channels, both pointing up.

**Verdict: scoring does not go up. The hypothesis is dead in both leagues.**
And separately: the venue could not have taken the bet anyway. See
[the venue section](#the-venue-cannot-take-the-bet-either-market_probepy-booklogpy).

Scoring rises with a team's foul count, smoothly and continuously, but nothing
steps at the threshold. If anything the threshold is very slightly *negative* —
about four tenths of a point over the rest of the period — and whether even that
is real depends on which design you trust. Either way it is far too small to
bet, and the sign is backwards.

| | games | effect at the threshold | 95% CI | upper bound |
|---|---|---|---|---|
| NBA, 5th foul | 601 | −0.48 pts / 6 min of quarter | [−1.18, +0.23] | 0.23 pts |
| college, 7th foul | 6,250 | −0.31 pts / 10 min of half | [−0.65, +0.02] | **0.02 pts** |

## Run it

```bash
python3 nba_load.py 2024-25 2023-24          # NBA play-by-play into data/pbp.db
python3 cbb_load.py 2025-11-03 2026-04-06    # men's college, from ESPN
python3 ftstep.py cbb                        # find the threshold from free throws
python3 calibrate.py nba                     # cross-check it against witnessed onsets
python3 study.py nba                         # naive before/after (contaminated; see below)
python3 rd.py nba                            # the two designs that actually work
python3 power.py                             # what the null rules out
python3 cluster.py                           # the same test, one observation per game
```

`nba_api` is the only real dependency. Both loaders resume: a game already in
the database is never re-fetched, so an interrupted pull picks up where it
stopped.

## The rules are measured, not quoted

Which fouls count toward a period total, and which foul puts a team in the
penalty, differ by league and change between seasons. Rather than hardcode a
rule, derive it: below the threshold only shooting fouls shoot, at or above it
every common foul does, so the share of a team's *n*th foul that draws free
throws steps hard exactly where the rule bites.

| nth team foul | NBA → FTs | college → FTs |
|---|---|---|
| 1–4 | 57–60% | 43–46% |
| 5 | **98.8%** | 44.3% |
| 6 | 99.1% | 46.6% |
| 7 | 98.9% | **87.2%** |
| 8–10 | 98–100% | 89–92% |

The college step is +40.7 percentage points on 18,353 fouls. So the NBA penalty
starts on the **5th** team foul and men's college on the **7th** — meaning
college still runs the 7th-foul 1-and-1; it was not replaced by a fifth-foul
double bonus. Worth knowing before trusting any secondhand summary of the rule.

This diagnostic needs no foul typing at all, which is why it is the method of
record. Cross-checked a second way for the NBA, against *witnessed* onsets — a
non-shooting defensive foul that produced free throws is proof the penalty was
live:

| fouls standing before the first witness | share of NBA periods |
|---|---|
| 4 (i.e. the 5th foul is the first penalised one) | **87%** |
| fewer than 4, inside the last 2:00 | 13% → the two-minute rule |
| fewer than 4, unexplained | 2% (18 of 909) |

Together: penalty from the 5th team foul, or from the 2nd foul inside the last
two minutes. That covers 98% of onsets we can see directly.

## The naive design is contaminated, and the placebo proves it

Comparing the two minutes after a team enters the bonus to the two minutes
before it looks devastating — and it is measuring the wrong thing.

| 2:00 window, NBA | before | after | diff | t |
|---|---|---|---|---|
| total points | 5.37/min | 4.63/min | **−0.75/min** | −10.45 |
| fouls by that team | 1.12/min | 0.35/min | −0.76/min | −38.22 |
| **placebo**: same, around the 2nd foul | 4.97/min | 4.51/min | −0.46/min | −10.98 |

Anchoring on a team's *n*th foul selects the foul-densest stretch of the period
— that is how they got to the *n*th foul. Foul rate then mean-reverts by a
factor of three, and scoring follows it down. The placebo moves most of the way
with the treatment, which is the tell: this is regression to the mean, not a
rule. Without that placebo this project ships a confident, backwards finding at
t = −10.

## Two designs that separate the rule from the state

**Design 1 — discontinuity in foul number.** Mean reversion is smooth in *n*.
The rule is not: nothing changes at the 4th foul and everything changes at the
5th. Points in the 2:00 after a team's *n*th foul:

| nth foul | NBA pts/min | college pts/min |
|---|---|---|
| thr−3 | 4.53 | 3.51 |
| thr−2 | 4.54 | 3.57 |
| thr−1 | 4.71 | 3.74 |
| **threshold** | **4.63** | **3.71** |
| +1 | 4.79 | 3.77 |
| +2 | 5.02 | 3.89 |

Smooth, rising, no break where the rule bites. Extrapolating the pre-threshold
trend: NBA −0.17 pts/min at the break, college −0.14.

**Design 2 — stratified on the foul total.** Split each period into minute bins
and compare bins where the fouls so far are *concentrated* on one team (so it is
in the penalty) against bins with the same total *spread* across both teams (so
neither is). Six fouls as 5–1 means penalty; as 3–3 it does not. Period, clock
and foul count all held fixed.

| | effect | t | bins |
|---|---|---|---|
| NBA | +0.08 pts/min | −0.30 | 5,807 |
| college | −0.03 pts/min | +0.23 | 62,223 |

## Where the two designs disagree, and what to believe

On the full college season design 1's threshold difference reaches significance
and design 2 still reads zero. That disagreement is the most interesting thing
left in the project, so it gets reported rather than resolved by preference.

| college, foul #7 vs #6 | effect over 10 min | t | note |
|---|---|---|---|
| design 1, pooled team-periods | −0.31 pts | −2.45 | overstates precision |
| design 1, clustered by game | −0.44 pts | **−2.91** | 5,969 games, CI excludes 0 |
| design 1, matched on period + 2:00 clock band | −0.44 pts | −1.12 | 13 cells, low power |
| design 2, stratified on foul total | ~−0.03 pts/min | +0.23 | holds the most fixed |

Pooling every team-period overstates design 1's precision — four quarters times
two teams out of one game are not eight independent draws on how that game was
officiated or paced. Clustering by game was expected to kill the t-stat and did
not; it rose. Matching on clock did not move the point estimate either, so the
effect is not simply that the 7th foul arrives later in the half than the 6th.

But design 1 compares the window after one *foul event* to the window after
another, so it inherits whatever comes with a foul: the stoppage, the free
throws, the substitutions. Design 2 compares *being in the penalty* to *not
being in it* at the same clock with the same number of fouls on the board, which
is the state the hypothesis is actually about, and it sees nothing.

Best reading: there may be a real effect of roughly −0.4 points, not of the
magnitude or the sign the hypothesis needed, and not robust across designs. It
is not established, and nothing about it is tradeable.

## What this means for betting it

Nothing to bet. The tradeable claim was never "fouls correlate with scoring" —
that is real here (NBA 4.53 → 5.02 pts/min across foul counts) and any live
total already carries it through pace and points so far. The claim was that
*crossing the threshold* is an event the market under-reacts to. There is no
such event, and the largest effect any design can find is a few tenths of a
point in the wrong direction — against a ~1¢ round trip and a line that is not
quoted at that resolution.

This was the likeliest way for the idea to fail, for a reason worth keeping:
team fouls are the most visible state in basketball, on every scoreboard and in
every feed, with no latency advantage available to anyone. An edge there would
have had to come from the market mispricing the *size* of an adjustment. The
size is about zero.

Related, from `poly_bot`: a free ESPN feed arrives ~45s after the play's own
wallclock and the book has already moved in 15 of 15 cases. That killed the
reaction trade. This kills the state trade, by a different route — not "we are
too slow" but "there is nothing to be fast about."

## The venue cannot take the bet either (market_probe.py, booklog.py)

Worth checking before any of the above, and checked after: can you trade these
markets at all? Priced pre-game, Polymarket's NBA books look fine. Recorded
live across a full 12-game slate -- 4.25 million quotes, every game captured in
both states -- they do not.

| market | pre-game | live |
|---|---|---|
| full-game totals | 1.0c, $784 at touch | **4.0c, $36** |
| moneyline | 1.0c, $28,940 | 1.0c, **$162** |
| half totals | 3.5c, $47 | 10.0c, $11 |
| Q1 totals | 6.0c, $20 | **51.0c**, $5 |
| Q4 totals | 11.0c, $18 | 49.5c, $7 |

The market that looks real pre-game stops being real once the ball is up: the
full-game total quadruples in width and loses 95% of its depth, and moneyline
depth falls 178-fold while keeping its 1c touch, which is how a book can look
healthy and be untradeable at the same time. A 4c round trip needs a 4+ point
edge on a 230-point total just to break even, in $36 clips.

So live betting on this venue is structurally dead, independent of any signal.
That is the most portable thing this project found, and it cost one evening:
**price the market before building the model, not after.** Both the bonus idea
and a within-period signal of any kind would have died here on market structure
alone, whatever the measurement had said.

The one door this leaves open is pre-game, where depth is 500x better and the
60-second price-history limit stops mattering. Different problem entirely --
forecast a closing line rather than react to a game -- and the most efficient
market there is.

## Cross-venue arbitrage: Kalshi vs Polymarket US (scan.py)

Next question, priced before anything gets built on it: do two regulated
venues ever disagree on the same NBA game by more than their fees? Hold one
contract on each team across the two and the pair pays exactly $1, since there
is no draw and both venues count overtime. If it costs less than that after
fees, that's an arb.

```bash
python3 test_arb.py                          # the math, against hand-worked cases
python3 scan.py                              # one snapshot of every matched game
python3 scan.py --record --minutes 720       # record to data/arb.db
python3 scan.py --analyze                    # gaps, executable episodes, durations
```

**Why these two venues.** The arb has to be legal for a trader in Texas, 18+.
Sports betting is illegal in Texas, so no sportsbook can be a leg. Kalshi and
Polymarket US are CFTC-regulated and open there. The other apps that offer
game picks mostly can't be a separate leg: they're front ends for someone
else's exchange or clearing firm (Underdog → Crypto.com's CDNA; DraftKings
Predictions → CME and CDNA contracts so far; Onyx → Polymarket partnership
and Payward clearing), and two apps on the same exchange share one book. None
of them publishes a book feed. ProphetX runs its own exchange and has a market
data API, but its keys are issued by email, so it is not wired in yet.
`venues.VENUES` is where it would go.

**Polymarket US, not Polymarket.** `gateway.polymarket.us` is a separate
exchange from the `clob.polymarket.com` books recorded above, and the
international one can't be traded from the US. Its gateway is public for
events and books; `api.polymarket.us` wants keys and is not needed.

**Each venue lays out the same game differently.** Kalshi lists one market
per team, and its book holds only bids. "Celtics win" can be bought as YES on
BOS (lifting the NO bids) or NO on BKN (lifting the YES bids), so both go into
one ladder. Polymarket US lists one market per game with a `long` team. Buying
the other team means selling long at 1 − bid. Both venues key games by the
ET date with the away team first. Five team codes differ (GS, NO, NY, PHO, SA).

**Fees decide it.** Both charge the taker θ·p·(1−p) per contract. Kalshi's
θ is 0.07 on sports series. Polymarket US charges API orders
a flat 0.0695 (0.11 for a new account trading by hand in the app), and until
31 Dec 2026 rebates 70% of it. Defaults are the API rates before the rebate;
`--theta-kalshi` / `--theta-pmus` override them, and raw ladders are
stored so the analysis can be redone at other rates. At a 50/50 game a
taker pays about 3.5c a pair, so a 1c disagreement is nowhere near enough.

**First read, 17 games pre-game, 13 Dec:** the two venues agreed to within a
cent at the touch on every game. The best pair was still 2.4c short of an arb
after fees. Depth is real on both sides ($10k–$150k at the touch on
Polymarket US), so if a gap opens it can be taken at size. The open question is
whether one ever opens, and whether it lasts longer than one 15s poll. That
needs a full slate recorded through tip-off, which is what `--record` is for.

**Recording without a laptop.** (Switched off 26 Dec 2026: `live.py`, below,
covers the same games with fresher prices. `gh workflow enable
record-slate.yml` turns it back on.) `.github/workflows/record-slate.yml` runs the
recorder on GitHub's machines. Hourly triggers (10:17am–11:17pm ET) each run
a ~30s pre-check (`scan.py --gate 120`) and record only if a game tips within
two hours or is in progress. The recording stops when every game on the slate
is 3h past tip, and a slate that outlasts the 6h job limit continues in a
second job. Recordings come back as run artifacts (kept 90 days):

```bash
gh run download -R revalo2/hypo-bball --pattern 'arb-*' -D data/ci
python3 scan.py --analyze --db data/ci/arb-*/*.db
```

The schedule fires hourly from 10am to 11pm ET because GitHub drops
scheduled runs without warning; once a date has a recording, later triggers
that day skip. If a night is missed anyway, `gh workflow run record-slate.yml`
starts one by hand. The repo is public, so runner minutes are free. `gh workflow disable
record-slate.yml` stops it once there is enough data.

**Polymarket US's public books are up to 30s old.** The gateway sits behind
a CDN that caches each book (`cache-control: max-age=30`); Kalshi's is not
cached. The first full slate (14 Dec, 11 games) showed no gap at all before
tip-off, and during games a headline "226 episodes, $78k". That headline was
the cache: half the live Polymarket US polls were byte-identical to the one
15s earlier, and nearly all the large gaps were Kalshi moving at the end of a
game while Polymarket US still showed the cached price (Brooklyn at Detroit:
Kalshi 0.97, Polymarket US still 0.51). The recorder now stores when each
book was true (fetch time less the cache's `Age` header), and `--analyze`
drops cross-venue gaps whose two quotes are more than `--max-skew` seconds
apart (default 3). Recordings from before this have no quote times, so for
them the analysis drops only books unchanged since the previous poll, which is
a weaker guess. Seeing live gaps reliably needs Polymarket US's keyed API or
websocket, which is not cached.

**Nine nights later (16–25 Dec, 74 games).** Before tip-off: 15,062 checks
with quotes within 3s of each other, and not one gap, even at the rebated fee
(best −1.0c). During games: 81 gaps in 14,230 checks at the API fee, 138 at the
rebated one, and only 1 of 76 (4 of 131) was still there at the next look,
usually 30s later. So gaps are real but brief, and how brief decides
everything.

**Timing the live gaps (`live.py`).** (Nightly recording switched off 29 Dec
2026, with the answer: not worth trading. Over about 61 hours and 513 contests,
96% of the 2,327 gaps in leagues with matching rules were gone within two
seconds. At $1,000 a trade and the API fee, taking every one would have made at
most $203 a second late, $67 two seconds late and $4 five seconds late. `gh
workflow enable record-live.yml` turns it back on.) It takes Polymarket US's books from its WebSocket, polls Kalshi's twice
a second (uncached, no key), and writes down when every gap opens and closes
with the books behind it. The analysis reports how long gaps last and how much
is left if both orders land 0.25, 0.5, 1, 2 or 5 seconds after one opens. A
halted market or a silent feed counts as no price, not as a gap. Below about a
second a gap may only be Kalshi not having been polled yet.

The WebSocket needs a Polymarket US API key: verify an account in the app, then
create one at polymarket.us/developer. The docs describe no read-only option,
so treat it as able to trade and leave the account unfunded. Put it in `.env`
(gitignored) as `POLYMARKET_KEY_ID=` and `POLYMARKET_SECRET_KEY=`, then:

```bash
venv/bin/pip install -r requirements.txt     # adds cryptography, for signing
venv/bin/python live.py --check              # is the key accepted?
venv/bin/python live.py --record             # everything on now, to data/live.db
venv/bin/python live.py --analyze
```

`.github/workflows/record-live.yml` does it nightly once the repo has both as
secrets (`gh secret set POLYMARKET_KEY_ID`, then `POLYMARKET_SECRET_KEY`), and
skips until then. Fetch with `gh run download -R revalo2/hypo-bball --pattern
'live-*' -D data/ci`.

**Every contest that pairs up (`markets.py`).** `live.py` follows 59
leagues: NBA, NFL, NHL, men's and women's college basketball, college football,
minor-league and European hockey, 20-odd basketball leagues abroad, 19 soccer
leagues, and some darts, tennis and e-sports. A pair must pay exactly $1
whatever happens, so the rules were read on both venues league by league.
Soccer can be drawn, so there each team is its own question: YES on one venue
against NO on the other. Darts, tennis and e-sports treat matches that never
start differently on the two venues and are reported apart. Left out: cricket,
rugby, golf, table tennis, simulated games, crypto and index prices (other
clocks and price sources) and season-long futures.

A wrong match looks exactly like free money, so both teams, the start time and
the rule wording must agree, and nothing else may fit nearly as well. On 27 Dec
2026, 598 pairs matched for the coming 84 hours; the 566 with prices on both
venues had mid prices a median 0.5c or less apart in nearly every league, and
the few far apart all had almost no one quoting. `python3 markets.py` prints
every match for a person to read. The analysis also sets aside any gap of 5c or
more that sits for ten minutes, to be checked by hand.

**What the pair does not protect against:** a game cancelled outright settles
at a "fair price" on both venues, not $1, and their wording differs. Capital
sits on both venues until settlement. Kalshi rounds fills to your balance
precision.

**Sportsbook lines as a reference only (odds.py).** With `ODDS_API_KEY` set
(the-odds-api.com, free tier 500 credits/month, 2 per pull), the recorder
de-vigs the books, using Pinnacle where quoted and the median otherwise, and
the analysis reports how often a venue's all-in ask sits below that fair
price. That is a one-legged value bet, which can lose, and it is reported
separately from the arb for that reason. The parsing is tested against a fixture
in the API's documented shape. It hasn't been run against the live API yet.

## Things worth knowing

**`actionNumber` is not unique** in NBA play-by-play v3 — 544 distinct values
across 582 rows of one game. Rows are keyed by feed order instead.

**The NBA states the team foul count on the play.** `"F. Wagner P.FOUL (P3.T1)"`
is the player's 3rd personal and the team's 1st foul of the period. It appears
on ~72% of fouls, and is authoritative where it does, so counting from scratch
is a fallback rather than the method. Using it lifted rule agreement from 61% to
87%.

**`"Defense 3 Second"`, not `"Defensive 3 Seconds"`.** Guessing the spelling put
85 technical free throws into the evidence pile as early-penalty onsets, which
was most of an unexplained 15% before it was found. The same foul is also spelled
both `Personal` and `PersonalFoul` across the feed, and missing the second
spelling undercounted every team total.

**ESPN's college feed omits missed free throws entirely.** 168 `MadeFreeThrow`
and zero missed across four games; a trip that went 1-of-2 shows one row and its
partner is simply absent. College rows also say only `"made Free Throw."` with no
"1 of 2", so the number *awarded* is unrecoverable — which is why the
double-bonus transition at the 10th foul is invisible here, while the NBA's is
not. It also means the college free-throw step tops out near 87% rather than the
NBA's 99%: a trip where everything missed leaves no trace at all.

**Every college foul is typed `PersonalFoul`.** No shooting / loose ball /
offensive distinction, so a shooting foul and a bonus foul look identical. The
witness method needs that distinction and degrades badly without it: 36% of
"onsets" fired on a team's first foul of the half. `ftstep.py` replaced it and
needs no such distinction.

**cbbpy is broken** against ESPN as it stands (2.1.2): empty frames for dates
with 132 D1 games. The loader talks to ESPN directly.

**Homebrew Python ships no CA bundle for `urllib`**, so every HTTPS call through
the stdlib fails verification while `requests`-based libraries in the same venv
work. `live_feeds._ssl_context()` borrows certifi's.

**stats.nba.com stalls** on long pulls — read timeouts that retries do not
clear. The NBA sample stopped at 601 games for this reason. It mattered less
than it looks: 601 games bound the effect below a quarter point, and the college
season at 6,250 games is where the precision came from anyway.

## Files

| File | Role |
|---|---|
| `pbp_db.py` | SQLite store; both leagues normalise into the same two tables |
| `nba_load.py` | NBA play-by-play via `nba_api`, paced and resumable |
| `cbb_load.py` | Men's college play-by-play, straight from ESPN |
| `bonus.py` | Foul counting, penalty onsets, score lookup |
| `ftstep.py` | Finds the threshold from the free-throw rate by foul number |
| `calibrate.py` | Cross-checks it against witnessed onsets |
| `study.py` | Naive before/after, kept because its placebo is the lesson |
| `rd.py` | The two designs that separate the rule from the state |
| `power.py` | The interval: how big an effect the null rules out |
| `cluster.py` | Design 1 again, one observation per game |
| `market_probe.py` | Prices every open market type off the real order book |
| `booklog.py` | Records books and game state live; pre-game against in-game |
| `venues.py` | Kalshi and Polymarket US NBA moneyline books, one shape for both |
| `arb.py` | Taker fees and the depth walk that sizes a two-leg arb |
| `odds.py` | Sportsbook lines, de-vigged, as a fair-value reference |
| `scan.py` | Snapshot, record and analyze cross-venue gaps |
| `live.py` | Time how long live gaps last, from Polymarket US's stream |
| `markets.py` | Match the same contest across both venues, league by league |
| `test_arb.py` | The arb math and odds parsing against hand-worked cases |
| `test_live.py` | The gap tracker, and a full recording against a fake server |
| `test_markets.py` | Look-alike teams and flipped sides must not be paired |
| `live_feeds.py`, `wsclient.py`, `polymarket.py`, `db.py` | From `poly_bot`, unchanged except the SSL fix |
