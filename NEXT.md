# Part L: status

Part L is complete on branch `part-l`:

- Steps 1–5 of `realweb/TASK-L.md` are done.
- The Step 6 measurement is done: dev1 (warm), dev2 (cold), holdout1 (effectively cold), holdout2 (cold).
- The report is `realweb/REPORT-L.md`. 216 tests pass.

## Open decisions for you (from REPORT-L.md section 9; none applied)

1. **Bot walls:** 9 of 11 holdout legit step_ups. Detection can't fix this without evasion. Options: a
   reputation/allowlist path for large merchants, a one-time user approval per store, or a merchant-side
   integration.
2. **Site age:**
   - Should a 30–89-day-old site count for more than 20 points (6–7 holdout misses)? That's a weights change.
   - Add a free SSLMate API key for CT?
   - Stop RDAP at the registrable domain (`us.com` / `eu.cc` parent-age bug)?
3. **Fakes outside the measured signals:** more reference categories or a market-price lookup, and checks on
   payment methods and imprint data.

Smaller items:
- LLM-judge false positives on harmless UI text (unstable verdicts that then stick in the cache);
- "sneaker socks" matching sneakers;
- render timeouts at 10 s;
- no per-market (PKR) reference prices.

## Re-running

```bash
COLD=1 realweb/run_at.sh 00:00 <run> realweb/holdout_sites.csv realweb/results_holdout.json   # COLD=1 deletes caches
python realweb/stats_l.py realweb/results_holdout.json holdout1 holdout2
```
