# Part L: what's left (resume here)

Branch `part-l`. Steps 1–5 of `realweb/TASK-L.md` are done and committed, all tests pass (216).
Step 6 (measurement) is part done.

## Done in Step 6

- **Dev run 1:** `dev1` in `realweb/results_l.json`, 2026-12-01 18:37–18:43 UTC, on commit `02ca7a6`.
  - Legit: 0 block, 12/37 step_up. Fakes: 4/14 caught by real signals, 5 fail-closed only, 5 missed.
  - Latency: p95 10.1 s.
- **Earlier runs, kept for honesty but NOT for the report:**
  - `dev0_prefix`: before the CT and bot-wall fixes.
  - `dev1_prefix`: before the RDAP fix.
  - `dev1_crashed`: hit the guard.db corruption bug (fixed in `02ca7a6`).
- **Holdout list:** `realweb/holdout_sites.csv`, approved with your two changes. It has never been run.
  - Legit: 31.
  - Fakes: 38 live (19 with a read price, 19 unknown). 4 are flagged `POSSIBLE NETWORK OVERLAP` in notes.
  - Price reads: `realweb/holdout_pagenotes.json`.

## Left to do

1. **Dev run 2:** the same 51 sites. Run 2 should be a couple of hours after run 1, and dev1 is now about a
   day old, so either:
   - run dev1 and dev2 again about 2 h apart, overwriting `dev1`, or
   - run dev2 only and report the ~1-day gap.
2. **Holdout run 1:** after the dev runs.
3. **Holdout run 2:** about 2 h after holdout run 1.
4. **REPORT-L.md**, built from `python realweb/stats_l.py <results file> <run> <run>`:
   - Dev section, labeled tuned-on: before/after table for every Part K headline number. Part K numbers come
     from `realweb/stats_l.py realweb/results.json run1 run2`.
   - Holdout section, the honest number. Same sections as Part K, plus:
     - fakes caught by real signals vs fail-closed only;
     - fakes with known vs unknown price;
     - the 4 overlap fakes reported separately;
     - render-fallback rescues;
     - "Site age unknown" count;
     - judge errors and what happened on each.
   - Latency avg/p50/p95, Part K vs Part L.
   - Short summary: holdout legit false-block rate, legit step_up rate, fake catch rate on real signals,
     p95 latency, top 3 remaining problems.
5. Commit and push `part-l` (not main).

Commands (one at a time, or queue them; each restarts the server cold and waits for any other run):

```bash
realweb/run_at.sh 00:00 dev2     realweb/sites.csv         realweb/results_l.json        # 00:00 = start now
realweb/run_at.sh 00:00 holdout1 realweb/holdout_sites.csv realweb/results_holdout.json
realweb/run_at.sh HH:MM holdout2 realweb/holdout_sites.csv realweb/results_holdout.json  # ~2 h later (UTC)
```

The code is frozen for these runs. If any code changes, the dev runs must be redone, so the dev and holdout
runs use the same commit.

## Findings to put in the report (not fixed: they'd change logic mid-measurement)

- **Cert Spotter's free tier:** about 10 requests per burst, then a ~5 min Retry-After. crt.sh's JSON API is
  down (502); its Postgres service works but takes 15–19 s. So the CT fallback often has no answer, and
  weshowtech.de stays "Site age unknown" and is allowed.
  - Mitigation in place: persistent `ct_cache.db`, and Retry-After is honoured.
  - Option: a free SSLMate API key (higher limit).
- **RDAP falls back to the parent of a private suffix:** `uggsbootsale.us.com` gets `us.com`'s age (33 years),
  so a fake looks old. The fix is to stop RDAP stripping at `registrable_domain()`; it needs your OK.
- **Bot walls:** headless Chromium is walled by Macy's, Kohl's, Sony, JBL, SharkNinja and Phlur. Walmart and
  Daraz serve the page, then their scripts swap in a challenge. All are honest fail-closed step_ups (no
  evasion). Best Buy still times out.
- **Fakes on aged domains:** michaelskorsuk.com (283 days) and oneractiveblackfriday.com (189 days), plain
  templates and non-reference items, show no measurable signal. In Part K they were only "caught" by
  timeouts/403s.
- **anker.com:** the render times out at 10 s even with `domcontentloaded`.
- **Bugs found and fixed during Step 6:** RDAP 429 treated as "no data"; a failed CT lookup cached for 12 h;
  probes sharing a closing httpx client, which corrupted guard.db. The corrupted file is set aside at
  `/tmp/claude-1000/guard.db.corrupted-1831` (scratch, may be gone after a restart).
- **PKR:** the price check is skipped for non-comparable currencies (your decision). Per-market reference
  prices aren't built.
