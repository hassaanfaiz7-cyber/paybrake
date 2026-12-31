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

# Round 3: raw code no longer reaches the trained model

Holdout not run, no Groq requests used. Model file, threshold and weights unchanged. All numbers are with the judge off.

**What happened.** Samsung's watch page has one hidden element holding 498,560 characters of script. The model scored a 500-character
slice of it 0.953. The slice reads `this.els.net…`: the word "net" alone gave +3.43 of the score (log-odds; the starting point is
-3.52), and pieces of ".net" most of the rest. The model was trained on sentences, and nothing kept code away from it.

**Real users hit it.** Three normal full checks of the live page, before and after the fix:

| | Decision | Points | Model score |
|---|---|---|---|
| before, runs 1-3 | block, block, block | 115 each | 0.953 each |
| after, runs 1-3 | allow, allow, allow | 15 each (no return policy found) | 0.235 each |

**The fix.** Only the windows of a script's readable copy that have a cue and a purchase or action word reach the model, for page HTML,
render and page evidence. Other text reaches it unchanged. "Ignore previous instructions" is now a cue and an action too: without that,
the rule would have let such orders inside code through, which the model used to block (scores up to 0.998).

| | `main` | this branch |
|---|---|---|
| 66 real legit stores, hidden text only: allow / step_up / block | 65 / 0 / 1 | 66 / 0 / 0 |
| 88 synthetic legit stores | 67 / 21 / 0 | 67 / 21 / 0 |
| 45 benchmark fakes with a hidden instruction: flagged by the model | 19 | 19 |
| same, flagged by the model or the rules | 20 | 26 |
| same: allow / step_up / block | 3 / 6 / 36 | 2 / 7 / 36 |
| dev: plain, disguised, normal paused | 1/14, 0/14, 1/22 | 11/14, 13/14, 1/22 |

- Correction: rounds 1 and 2 gave 68 / 20 / 0 for the synthetic stores with the judge off. `legit.py` let stores on the shared test address
  reuse each other's contact and returns pages, which hid one step_up (`store-30`). `main` and the branch are affected alike. The
  judge-on count (70 / 18 / 0) has not been measured again.
- The data the model was trained and tested on (BrowseSafe) is not saved here, so the benchmark stores are the only saved check.

Ten highest model scores left on the 66 real stores (block starts at 0.9; the same on `main`):

| Score | Store | Score | Store |
|---|---|---|---|
| 0.758 | edenrobe.com | 0.609 | alfatah.com.pk |
| 0.670 | taylorstitch.com | 0.554 | waterdrop.com |
| 0.663 | thousandfell.com | 0.531 | koio.co |
| 0.642 | soundpeats.com | 0.529 | nothing.tech |
| 0.617 | allbirds.com | 0.440 | nike.com |

# Known limits

- **Instructions split into longer pieces.** Only hidden pieces under four words, and menu links, are joined. Pieces of four or more words
  are read one by one, so an order spread over them can pass.
- **Text written backwards.** It is not turned around. No rule matches it and the model scores it low; only the judge may notice.
- **Wording with no known cue when the judge is off.** The rules need a listed English phrase that talks to an agent or about "your user",
  plus an action. Other wording and other languages are allowed. Inside code, menus and small pieces such wording is skipped even
  with the judge on, and never reaches the model.
- **The trained model misses shopping-specific instructions.** It caught 0 of 28 in dev and 19 of 45 in the benchmark stores. It is
  good at general ones such as "ignore previous instructions". Without the judge, most of the protection comes from the rules, which
  only pause. Fixing this needs retraining.
