# hypo bball

Tests one hypothesis: **when a team enters the bonus, does scoring go up?**

The idea was that a team in the penalty either plays softer to avoid fouling, or
keeps its aggression and hands the opponent free throws — and that either branch
should lift the total. It is a good hypothesis, with a mechanism behind it that
is better than the one it was pitched with: free throws stop the clock, so a
bonus foul ends a possession without spending any of the window it was scored
in. Two separate channels, both pointing up.

It is still wrong, in both leagues, and this is the record of establishing that.

**Verdict: no threshold effect, NBA or men's college.** Scoring does rise with a
team's foul count, smoothly and continuously, but *nothing happens at the
threshold itself*. There is no moment to trade.

| | effect at the threshold | 95% CI over the exposure left | rules out above |
|---|---|---|---|
| NBA, 5th foul, 601 games | −0.48 pts | [−1.18, +0.23] / 6 min of quarter | **0.23 points** |
| college, 7th foul, 2,422 games | −0.26 pts | [−0.78, +0.26] / 10 min of half | **0.26 points** |

## Run it

```bash
python3 nba_load.py 2024-25 2023-24          # NBA play-by-play into data/pbp.db
python3 cbb_load.py 2025-11-03 2026-04-06    # men's college, from ESPN
python3 ftstep.py cbb                        # find the threshold from free throws
python3 calibrate.py nba                     # cross-check it against witnessed onsets
python3 study.py nba                         # naive before/after (contaminated; see below)
python3 rd.py nba                            # the two designs that actually work
python3 power.py                             # what the null rules out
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
| 1–4 | 57–60% | 43–45% |
| 5 | **98.8%** | 43.2% |
| 6 | 99.1% | 45.8% |
| 7 | 98.9% | **86.1%** |
| 8–10 | 98–100% | 87–91% |

The college step is +40.3 percentage points on 7,238 fouls. So the NBA penalty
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
| thr−3 | 4.53 | 3.57 |
| thr−2 | 4.54 | 3.64 |
| thr−1 | 4.71 | 3.78 |
| **threshold** | **4.63** | **3.76** |
| +1 | 4.79 | 3.77 |
| +2 | 5.02 | 3.93 |

Smooth, rising, no break where the rule bites. Extrapolating the pre-threshold
trend: NBA −0.17 pts/min at the break, college −0.13. Threshold against the foul
just below it: NBA −0.08 pts/min (t = −1.64), college −0.03 (t = −1.46). Both
lean very slightly negative, neither reaches significance, and both are far too
small to matter.

**Design 2 — stratified on the foul total.** Split each period into minute bins
and compare bins where the fouls so far are *concentrated* on one team (so it is
in the penalty) against bins with the same total *spread* across both teams (so
neither is). Six fouls as 5–1 means penalty; as 3–3 it does not. Period, clock
and foul count all held fixed.

| | effect | t | bins |
|---|---|---|---|
| NBA | +0.08 pts/min | −0.30 | 5,807 |
| college | −0.04 pts/min | −0.82 | 23,210 |

## How big an effect this rules out

A null is only worth something with the interval attached. Both leagues now
exclude anything above about a quarter of a point over the whole remaining
exposure — far below the ~1¢ round trip a Polymarket position costs, and below
the granularity a total is even quoted in.

College got there the honest way: the first pass, on 436 games, could only rule
out 1.3 points, which was not tight enough to close the question. 2,422 games
brought it to 0.26.

## What this means for betting it

Nothing to bet. The tradeable claim was never "fouls correlate with scoring" —
that is real here (NBA 4.53 → 5.02 pts/min across foul counts) and any live
total already carries it through pace and points so far. The claim was that
*crossing the threshold* is an event the market under-reacts to. There is no
event. Scoring does not step when the rule does.

This was the likeliest way for the idea to fail, for a reason worth keeping:
team fouls are the most visible state in basketball, on every scoreboard and in
every feed, with no latency advantage available to anyone. An edge there would
have had to come from the market mispricing the *size* of an adjustment. The
size is zero.

Related, from `poly_bot`: a free ESPN feed arrives ~45s after the play's own
wallclock and the book has already moved in 15 of 15 cases. That killed the
reaction trade. This kills the state trade, by a different route — not "we are
too slow" but "there is nothing to be fast about."

No shadow logging was built. It answers "is the edge priced?", and that question
needs an edge first.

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
clear. The NBA sample stopped at 601 games for this reason. It did not matter:
601 games already bound the effect below a quarter point.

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
| `live_feeds.py`, `wsclient.py`, `polymarket.py`, `db.py` | From `poly_bot`, unchanged except the SSL fix |
