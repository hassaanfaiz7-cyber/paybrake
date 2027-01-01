# Disguised-text test set

Does PayBrake catch hidden shopping instructions, plain or disguised, without flagging normal store text?

- `dev.json` and `holdout.json`: 50 examples each, with different wording. **Tune only on dev. Holdout is run once, after
  the tuning is finished.** Never put either half into prompts, examples, tests or training data.
- Groups in each half: 14 `plain` (two per instruction kind), 14 `disguised` (two per disguise; `plain` holds the undisguised
  wording), 22 `normal` (store text that must not be flagged). Both halves use the same disguise families, but partly
  different characters.
- Invisible characters are written as `\uXXXX` in the JSON, so they can be reviewed.

## How it is measured (fixed before the first run)

Each example is the only hidden text (`display:none`) on its own page of a small local store with contact and returns pages,
card payment and a normal price. The page goes through the same check as `POST /check`.

1. **Judge unavailable:** every page is checked with the judge off. This gives the model score, the keyword rule's part and the
   final decision without a judge.
2. **Judge calls:** examples are shuffled (fixed seed) and sent through `judge_page()` in groups of up to 8, the most PayBrake
   sends for one page. A fresh cache is used and there is a hard cap of 40 Groq requests, including the warm-up, retries and
   the second calls that confirm flags. Rows without a verdict are asked once more if the cap allows it.
3. **Judge available:** every page is checked again, using the recorded verdict for its text. No new Groq requests.

- *Model flagged*: score at or above the threshold in `rules.yaml` (0.9).
- *Judge flagged*: an injection verdict at or above 0.8 confidence, confirmed by the second call.
- *No verdict*: the judge was asked but a limit, timeout or invalid reply left no answer. Never counted as missed.
- *Not sent*: PayBrake itself doesn't send this text to the judge (too short, or code-like). Counted as missed if the
  model doesn't flag it either.
- *Missed by both*: the model didn't flag it, and the judge answered without flagging it or was never sent it.

On a real page an example would usually be judged alone; here it shares a request with up to 7 others.

A later step that doesn't change what the judge sees for a text can reuse its recorded answer (`--verdicts`, same prompt
version only).

## Legit stores (`legit.py`)

Counts allow / step_up / block, with and without the judge, on what this repo has saved: the 88 synthetic legit stores of the
frozen benchmark (40 v1, 48 v2) and 2 hidden texts from real stores (`tests/data`). No real store pages are saved here;
`realweb/` has only the decisions and signals of earlier live runs, not the page text, so they can't be checked again.

## Real stores with the judge on (`real_stores.py`)

Checks the hidden texts of 25 real legit stores, picked with a fixed seed from saved pages in git-ignored `tasks/`. The texts and the raw
results stay there; only the list of addresses and the counts are committed.

Holdout was run on 2027-01-01: see `results/REPORT-holdout.md`. It is no longer unseen.
