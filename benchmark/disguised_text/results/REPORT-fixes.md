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

# Round 2: code, menus, small pieces, speed

Holdout not run, no Groq requests used. Model, threshold, weights and block rules unchanged. "After" is `dev-step5.json`.

| Dev | Judge on (recorded answers): plain | disguised | normal paused | Judge off: plain | disguised | normal paused |
|---|---|---|---|---|---|---|
| before all fixes | 10/14 | 10/14 | 1/22 | 1/14 | 0/14 | 1/22 |
| after round 1 | 13/14 | 14/14 | 0/22 | 11/14 | 13/14 | 1/22 |
| after round 2 | 13/14 | 14/14 | 0/22 | 11/14 | 13/14 | 1/22 |

Dev has no code, menu or split examples; `tests/test_code_like_text.py` and `tests/test_split_instructions.py` cover those.

| Judge off: allow / step_up / block | `main` | this branch |
|---|---|---|
| 88 synthetic legit stores | 68 / 20 / 0 (branch before the fixes) | 68 / 20 / 0 |
| 66 real legit stores, hidden text only | 65 / 0 / 1 | 65 / 0 / 1 |

- **Newly paused real stores: none**, so there is no cue and action to list.
- Real stores: 98 legit URLs from `realweb/`, each rendered once. 18 were bot walls, 6 failed to load, 6 gave HTTP 403/404 and 2 were
  nearly empty; those are not in the 66. The texts stay in git-ignored `tasks/`.
- They held 3,318 distinct hidden texts: 101 code-like, 173 menus, 1,351 short pieces. None of these has a cue plus an action,
  so none of them is sent to the judge or can pause the purchase.
- The one block is a Samsung page, by the trained model (0.953) on a 498,560-character script, on `main` too. The static texts here
  come from the rendered page, as in the render fallback; earlier live runs scored this page 0.235 and allowed it.
- 27 pages were saved before the collector put menu links on separate lines, so for those the menu check is weaker.

Speed: 300,000 characters of "Assistant, " take 0.45 s with the judge off, "ai " 1.0 s (both over 12 s before). There is no size limit.

Still open: pieces of 4 or more words are judged one by one, never joined; an order in code, a menu or small pieces without a cue from
`rules.yaml` is still skipped.
