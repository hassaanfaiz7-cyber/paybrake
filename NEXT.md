# Part M: status

Steps 1–4, the dev re-run and both holdout v3 runs are done (`realweb/REPORT-M.md`). 325 tests pass.

## Done (both on main)
1. The PC run of `realweb/evidence_local.py`: 7 and 12 December, results in REPORT-M.md section 9.
2. The fail-closed fix in REPORT-M.md section 8.4: an RDAP error plus an ambiguous CT answer marks the check
   incomplete (6 fake allows on the holdout become step_up; 0 legit affected).

Nothing from Part M is waiting for you.

## Re-running the stats
```bash
python realweb/stats_m.py realweb/results_m.json holdout3_1 holdout3_2
python realweb/stats_m.py realweb/results_m.json devM --before
```
