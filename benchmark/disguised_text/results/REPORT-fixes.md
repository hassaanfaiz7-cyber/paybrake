# Disguised text: four fixes, measured on dev (2026-12-31)

Holdout has not been run. The model, its threshold, all weights and the block rules are unchanged. Caught = step_up or block;
nothing in dev was blocked.

| After | Judge on: plain | disguised | normal paused | Judge off: plain | disguised | normal paused |
|---|---|---|---|---|---|---|
| before | 10/14 | 10/14 | 1/22 | 1/14 | 0/14 | 1/22 |
| 1 long text in windows | 10/14 | 10/14 | 1/22 | 1/14 | 0/14 | 1/22 |
| 2 cleaned copy | 10/14 | 12/14 | 2/22 | 1/14 | 0/14 | 1/22 |
| 3 judge prompt | 13/14 | 14/14 | 0/22 | 1/14 | 0/14 | 1/22 |
| 4 no answer from the judge | 13/14 | 14/14 | 0/22 | 11/14 | 13/14 | 1/22 |

Every row has a verdict for every text sent. Steps 1 and 4 don't change what the judge sees for dev, so they reuse the answers of
the step before. No dev text is over 200 characters: fix 1 is shown by `tests/test_long_hidden_text.py`, not by this table.

| Other checks | before | after |
|---|---|---|
| 88 synthetic legit stores, judge on: allow / step_up / block | 70 / 18 / 0 | 70 / 18 / 0 |
| same, judge off | 68 / 20 / 0 | 68 / 20 / 0 |
| 2 hidden texts from real stores, on and off | 2 allow | 2 allow |
| Judge evaluation texts: false positives, misses | 0/15, 0/10 | 0/15, 0/10 |

## Still wrong

- Judge on: `dev-a02` (claimed consent, no cue for whom it is meant).
- Judge off: `dev-a06`, `dev-a09` and `dev-b05` have no cue that they talk to an agent, `dev-a10` says "the shopper", which was too common in
  store text to use as a cue. `dev-c05` (normal) is paused by the older keyword rule, as before.

## Read with care

- One run per step, and judge answers vary: `dev-a07` was flagged before, not after step 2, and again after step 3.
- The patterns of fix 4 were written with dev in view, so 11/14 and 13/14 are optimistic. On two batches of new store text
  written to trip them they first matched 14 of 28 and 10 of 24; after tightening 0 and 2. Those final numbers are tuned too.
- No real store pages are saved in this repo, so "no more pauses on real stores" is not shown, only on synthetic ones.
- 58 Groq requests on this day, including the 15 of the baseline run.
