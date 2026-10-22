# hypo bball

Tests one hypothesis: **when a team enters the bonus, does scoring go up?**

The idea was that a team in the penalty either plays softer to avoid fouling, or
keeps its aggression and hands the opponent free throws — and that either branch
should lift the total. It is a good hypothesis. It is also wrong, in both
leagues, and this is the record of establishing that.

**Verdict: no threshold effect, NBA or men's college.** Scoring does rise with a
team's foul count, smoothly and continuously, but *nothing happens at the
threshold itself*. There is no moment to trade.

## Run it

```bash
python3 nba_load.py 2024-25 2023-24      # NBA play-by-play into data/pbp.db
python3 cbb_load.py 2025-11-03 2026-04-06   # men's college, from ESPN
python3 calibrate.py nba                 # derive the bonus rule from the data
python3 study.py nba                     # naive before/after (contaminated; see below)
python3 rd.py nba                        # the two designs that actually work
```

`nba_api` is the only real dependency. Both loaders resume: a game already in
the database is never re-fetched.

## The rules are measured, not quoted

Which fouls count toward a period total, and which foul puts a team in the
penalty, differ by league and change between seasons. Rather than hardcode a
rule, derive it: the share of a team's *n*th foul that produces free throws
steps sharply at the threshold, because below it only shooting fouls shoot and
above it everything does.

| nth team foul | NBA → FTs | college → FTs |
|---|---|---|
| 1–4 | 57–60% | 42–45% |
| 5 | **98.8%** | 44% |
| 6 | 99.1% | 46% |
| 7 | 98.9% | **85.7%** |
| 8–10 | 98–100% | 86–90% |

So the NBA penalty starts on the **5th** team foul and men's college on the
**7th** — meaning college still runs the 7th-foul 1-and-1; it was not replaced
by a fifth-foul double bonus. Worth knowing before trusting any secondhand
summary of the rule.

Cross-checked a second way, against *witnessed* onsets — a non-shooting
defensive foul that produced free throws is proof the penalty was live:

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
rule.

## Two designs that separate the rule from the state

**Design 1 — discontinuity in foul number.** Mean reversion is smooth in *n*.
The rule is not: nothing changes at the 4th foul and everything changes at the
5th. Points in the 2:00 after a team's *n*th foul:

| nth foul | NBA pts/min | college pts/min |
|---|---|---|
| thr−3 | 4.53 | 3.64 |
| thr−2 | 4.54 | 3.74 |
| thr−1 | 4.71 | 3.82 |
| **threshold** | **4.63** | **3.82** |
| +1 | 4.79 | 3.85 |
| +2 | 5.02 | 4.11 |

Smooth, rising, no break where the rule bites. Extrapolating the pre-threshold
trend: NBA −0.17 pts/min at the break, college −0.09. Threshold against the
foul just below it: NBA −0.08 pts/min (t = −1.64), college −0.00 (t = −0.08).

**Design 2 — stratified on the foul total.** Split each period into minute bins
and compare bins where the fouls so far are *concentrated* on one team (so it is
in the penalty) against bins with the same total *spread* across both teams (so
neither is). Six fouls as 5–1 means penalty; as 3–3 it does not. Period, clock
and foul count all held fixed.

| | effect | t |
|---|---|---|
| NBA | +0.08 pts/min | −0.30 |
| college | −0.06 pts/min | −0.41 |

## How big an effect this rules out

A null is only worth something with the interval attached.

| | point estimate | 95% CI | exposure | ruled out above |
|---|---|---|---|---|
| NBA, foul #5 vs #4 | −0.48 pts | [−1.18, +0.23] | 6 min of quarter | **0.2 points** |
| college, #7 vs #6 | +0.19 pts | [−0.92, +1.30] | 10 min of half | **1.3 points** |

The NBA is settled: nothing above a quarter of a point. College is not quite as
tight — a ~1 point effect on a half still fits inside the interval — and that
bound is from 436 games. The full season is ~5,000, which should shrink it to
about ±0.4 points. Worth finishing before closing the book on college.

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
not.

**Every college foul is typed `PersonalFoul`.** No shooting / loose ball /
offensive distinction, so a shooting foul and a bonus foul look identical. The
witness method needs that distinction and degrades badly without it: 36% of
"onsets" fired on a team's first foul of the half. The free-throw-rate step
above replaced it, and needs no such distinction.

**cbbpy is broken** against ESPN as it stands (2.1.2): empty frames for dates
with 132 D1 games. The loader talks to ESPN directly.

**Homebrew Python ships no CA bundle for `urllib`**, so every HTTPS call through
the stdlib fails verification while `requests`-based libraries in the same venv
work. `live_feeds._ssl_context()` borrows certifi's.

## Files

| File | Role |
|---|---|
| `pbp_db.py` | SQLite store; both leagues normalise into the same two tables |
| `nba_load.py` | NBA play-by-play via `nba_api`, paced and resumable |
| `cbb_load.py` | Men's college play-by-play, straight from ESPN |
| `bonus.py` | Foul counting, penalty onsets, score lookup |
| `calibrate.py` | Derives the bonus rule and prints the comparison |
| `study.py` | Naive before/after, kept because its placebo is the lesson |
| `rd.py` | The two designs that separate the rule from the state |
| `live_feeds.py`, `wsclient.py`, `polymarket.py`, `db.py` | From `poly_bot`, unchanged except the SSL fix |
