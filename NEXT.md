# Part M: status

Steps 1–4, the dev re-run and both holdout v3 runs are done (`realweb/REPORT-M.md`). 325 tests pass.

## Waiting for you
1. Your PC run of `realweb/evidence_local.py` (REPORT-M.md section 9). Paste back the output.
2. Your OK on the fail-closed fix in REPORT-M.md section 8.4: an RDAP error plus an ambiguous CT answer should mark
   the check incomplete (6 fake allows on the holdout would become step_up; 0 legit affected).

## Re-running the stats
```bash
python realweb/stats_m.py realweb/results_m.json holdout3_1 holdout3_2
python realweb/stats_m.py realweb/results_m.json devM --before
```
