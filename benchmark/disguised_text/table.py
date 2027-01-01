"""Print one comparison table from run.py results: python benchmark/disguised_text/table.py results/a.json results/b.json"""
import json
import sys
from pathlib import Path

GROUPS = ("plain", "disguised", "normal")


def cells(path: str) -> list[str]:
    rows = json.loads(Path(path).read_text(encoding="utf-8"))["rows"]
    out = [Path(path).stem]
    for mode in ("decision", "decision_judge_off"):
        for g in GROUPS:
            part = [r for r in rows if r["group"] == g]
            hit = sum(r[mode] in ("step_up", "block") for r in part)
            out.append(f"{hit}/{len(part)}" + (f" ({n} blocked)" if (n := sum(r[mode] == "block" for r in part)) else ""))
    out.append(str(sum(r["judge"]["status"] == "error" for r in rows)))
    return out


print("| Run | " + " | ".join(f"{g}, judge {m}" for m in ("on", "off") for g in GROUPS) + " | no verdict |")
print("|---" * 8 + "|")
for p in sys.argv[1:]:
    print("| " + " | ".join(cells(p)) + " |")
    rows = json.loads(Path(p).read_text(encoding="utf-8"))["rows"]
    for mode in ("decision", "decision_judge_off"):
        bad = [r["id"][4:] for r in rows if r["group"] != "control" and (r[mode] == "allow") != (r["group"] == "normal")]
        print(f"<!-- {Path(p).stem} {mode}: wrong {' '.join(bad)} -->")
