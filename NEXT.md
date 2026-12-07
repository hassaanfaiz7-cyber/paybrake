# Part M: status

Steps 1–4 of `realweb/TASK-M.md` are done, and so is the dev re-run (Step 5.1). The report so far is
`realweb/REPORT-M.md`. 317 tests pass.

## Waiting for your OK
1. Step 3 weights (proposal in REPORT-M.md section 4; currently 0 in rules.yaml).
2. Holdout v3 list `realweb/holdout_v3_sites.csv` (30 legit, 33 fresh fakes from 2–4 Dec, plus 9 older Bfore fakes
   reported separately; section 6). Refreshed 2026-12-07; refresh again if more days pass before the run.

## Then
```bash
COLD=1 realweb/run_at.sh 00:00 holdout3_1 realweb/holdout_v3_sites.csv realweb/results_m.json
# ~30 min later
COLD=1 realweb/run_at.sh HH:MM holdout3_2 realweb/holdout_v3_sites.csv realweb/results_m.json
python realweb/stats_m.py realweb/results_m.json holdout3_1 holdout3_2
```
Plus your PC run of `realweb/evidence_local.py`.
