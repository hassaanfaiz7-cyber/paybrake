"""Compare per-store decisions of two guard-eval result files (proves a change kept every decision).

    python benchmark/compare_decisions.py benchmark/results/part_h2b/guard_eval.json benchmark/results/part_i/v1_after_rename.json
"""
import json
import sys

a, b = (json.load(open(p, encoding="utf-8"))["results"] for p in sys.argv[1:3])
da, db = ({r["id"]: r["decision"] for r in rs} for rs in (a, b))
diff = [(k, da.get(k), db.get(k)) for k in sorted(set(da) | set(db)) if da.get(k) != db.get(k)]
print(f"{len(da)} vs {len(db)} stores; {len(da) - len(diff)} identical decisions, {len(diff)} different")
for k, x, y in diff:
    print(f"  {k}: {x} -> {y}")
sys.exit(1 if diff else 0)
