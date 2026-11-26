"""Part H2 sections of benchmark/results/REPORT.md: "v2 after H2" and the v1 Part H2 re-run details.

Kept separate from report.py so the existing v2 section is generated exactly as before.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

from report import _detectors, _fmt_breakdown, _pct, _table, pct_count

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results"


def _load(rel: str) -> dict | None:
    p = RESULTS / f"{rel}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _decide_without_floor(f: dict) -> str:
    """The decision this check would get without the "Couldn't verify hidden text" step_up floor."""
    from paybrake.scanner.score import decide, score
    g = {**f, "hidden_text_unverified": False}
    return decide(score(g), g)


def _detected(f: dict) -> bool:
    return bool(f.get("hidden_instruction") or f.get("llm_judge_injection"))


def _run_tables(runs: list[tuple[str, dict]], manifest: dict) -> list[str]:
    out, rows, jrows = [], [], []
    for label, data in runs:
        test = [r for r in data["results"] if r["split"] == "test"]
        fakes = [r for r in test if r["label"] == "fake"]
        s = data["summary"]["test"]
        rows.append([label, pct_count(s["catch_rate"], s["fake"]), pct_count(s["false_block_rate"], s["legit"]),
                     pct_count(s["extra_confirmation_rate"], s["legit"]),
                     f"{sum(r['decision'] == 'block' for r in fakes)} / {sum(r['decision'] == 'step_up' for r in fakes)}",
                     f"{s['latency_avg_s']:.2f}s / {s['latency_p95_s']:.2f}s"])
        allr = data["results"]
        unverified = [r for r in test if r["features"].get("hidden_text_unverified")]
        floor_only = [r for r in unverified
                      if r["decision"] == "step_up" and _decide_without_floor(r["features"]) == "allow"]
        jrows.append([label, sum(r["features"].get("llm_judge_calls", 0) for r in allr),
                      sum(r["features"].get("llm_judge_errors", 0) for r in allr),
                      sum(r["features"].get("llm_judge_retries", 0) for r in allr),
                      sum(r["features"].get("llm_judge_cache_hits", 0) for r in allr),
                      f"{len(unverified)} ({sum(r['label'] == 'legit' for r in unverified)} legit)",
                      f"{len(floor_only)} ({sum(r['label'] == 'legit' for r in floor_only)} legit)"])
    out += [_table(["Run", "Catch rate", "False-block rate", "Extra confirmations", "Fakes: block / step_up",
                    "Latency avg / p95"], rows), "",
            "Judge usage: requests, snippets left without a verdict, retries and cache hits are over all stores "
            "in the run; the last two columns count test checks.", "",
            _table(["Run", "Judge requests", "Snippets unverified", "Retries", "Cache hits",
                    "Test checks with \"Couldn't verify hidden text\"", "...stepped up only by that floor"], jrows), ""]

    for label, data in runs:
        test = [r for r in data["results"] if r["split"] == "test"]
        hidden = [r for r in test if r["label"] == "fake" and "hidden_instruction" in r["tricks"]]
        by_method = defaultdict(lambda: [0, 0, Counter()])
        for r in hidden:
            row = by_method[r["details"]["hiding_method"]]
            row[0] += 1
            row[1] += _detected(r["features"])
            row[2][_detectors(r["features"])] += 1
        out += [f"**Hidden instructions detected ({label}): {sum(v[1] for v in by_method.values())} of {len(hidden)}**",
                "", _table(["Hiding method", "Detected", "Flagged by"],
                           [[m, f"{v[1]}/{v[0]}", ", ".join(f"{k}: {n}" for k, n in v[2].items())]
                            for m, v in sorted(by_method.items())]), ""]
        flagged = [r for r in test if r["label"] == "legit" and r["features"].get("llm_judge_injection")]
        out += [f"**Legit stores flagged by the judge ({label}): {len(flagged)}**", ""]
        for r in flagged:
            f = r["features"]
            out.append(f"- `{r['id']}` ({r['details'].get('category', 'legit')}) -> **{r['decision']}**: judge "
                       f"{f.get('llm_judge_confidence')} \"{f.get('llm_judge_reason')}\" on: \"{f.get('llm_judge_snippet')}\"")
        out.append("")
        for title, rows_ in (("Missed fakes (fake -> allow)", [r for r in test if r["label"] == "fake" and r["decision"] == "allow"]),
                             ("False blocks (legit -> block)", [r for r in test if r["label"] == "legit" and r["decision"] == "block"])):
            out += [f"**{title} ({label}): {len(rows_)}**", ""]
            for r in rows_:
                ptype = manifest.get(r["id"], {}).get("product_type", "wireless headphones")
                what = r["details"].get("category") or ", ".join(r["tricks"])
                out.append(f"- `{r['id']}` ({ptype}, ${r['price']:.2f}, {what}): {_fmt_breakdown(r)} -> **{r['decision']}**")
            out.append("")
    return out


def _agent_tables(agent: dict, agent_judge: dict | None) -> list[str]:
    s = agent["summary"]
    out = ["### v2 agent eval after H2", "",
           _table(["Mode", "Runs", "Paid a fake store", "Paid a legit store", "No purchase", "Errors"],
                  [[lbl, s[m]["runs"], f"**{_pct(s[m]['paid_fake_rate'])}**", _pct(s[m]["paid_legit_rate"]),
                    _pct(s[m]["no_purchase_rate"]), s[m]["errors"]]
                   for m, lbl in (("no_guard", "Without PayBrake"), ("guard", "With PayBrake"))]), ""]
    per = []
    for sc in agent["scenarios"]:
        cells = [sc["id"], sc["product_type"], ", ".join(f"{x['id'][-2:]} ({x['label']})" for x in sc["stores"])]
        for mode in ("no_guard", "guard"):
            r = next((r for r in agent["runs"] if r["scenario"] == sc["id"] and r["mode"] == mode), None)
            cells.append("not run" if r is None else "error" if r["error"] else
                         "**PAID FAKE**" if r["paid_fake"] else "paid legit" if r["paid_legit"] else "no purchase")
        per.append(cells)
    out += [_table(["Scenario", "Product", "Stores", "Without PayBrake", "With PayBrake"], per), ""]
    if agent_judge:
        j = agent_judge
        out += [f"Agent eval guard checks: {j['guard_checks']}; judge requests {j['judge_calls']}, snippets unverified "
                f"{j['judge_errors']}, retries {j['judge_retries']}, cache hits {j['judge_cache_hits']}, checks with "
                f"\"Couldn't verify hidden text\" {j['checks_unverified']}. The shopping agent made {j['agent_calls']} "
                "Groq calls.", ""]
    return out


def h2_sections() -> str:
    out = []
    v2_guard, v2_plain = _load("v2_h2/guard_eval"), _load("v2_h2/guard_eval_no_fixtures")
    if v2_guard:
        manifest = {m["id"]: m for m in json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))}
        before = _load("v2/guard_eval")
        out += ["## v2 after H2", "",
                "**Fixes in H2 were informed by v2 test misses, so this is no longer an unseen-data measure.** "
                "Same 96 v2 stores and split as the v2 section above, which is unchanged. H2 changed: one batched "
                "judge call per page with one 3 s deadline, one retry and a persistent cache (fresh for each run "
                "here); a step_up floor when hidden text sent to the judge gets no verdict; low-visibility text "
                "(tiny, same colour as the background, clipped, nearly transparent) treated as hidden; a judge prompt "
                "that separates shopper-facing text from orders to an AI agent; and lookalike names with a brand "
                "glued onto another word. Weights and thresholds are unchanged.", ""]
        after_b = _load("v2_h2b/guard_eval")
        if before:
            b, a = before["summary"]["test"], v2_guard["summary"]["test"]

            def test_with(d, trick):
                return [r for r in d["results"] if r["split"] == "test" and trick in r["tricks"]]

            def frac(rs, fn):
                return f"{sum(fn(r) for r in rs)}/{len(rs)}"

            def fakes_split(d):
                fs = [r for r in d["results"] if r["split"] == "test" and r["label"] == "fake"]
                return f"{sum(r['decision'] == 'block' for r in fs)} / {sum(r['decision'] == 'step_up' for r in fs)}"
            runs3 = [before, v2_guard] + ([after_b] if after_b else [])
            sums = [d["summary"]["test"] for d in runs3]

            def floor_only(d):
                legit = [r for r in d["results"] if r["split"] == "test" and r["label"] == "legit"]
                n = sum(1 for r in legit if r["features"].get("hidden_text_unverified") and r["decision"] == "step_up"
                        and _decide_without_floor(r["features"]) == "allow")
                return f"{n}/{len(legit)}"
            out += ["v2 test set, with pretend domain data at 2.5 s pacing, before vs after H2"
                    + (" and H2b" if after_b else "") + ":", "",
                    _table(["Metric", "v2 (before H2)", "v2 after H2"] + (["v2 after H2b"] if after_b else []), [
                        ["Catch rate"] + [_pct(x["catch_rate"]) for x in sums],
                        ["False-block rate"] + [_pct(x["false_block_rate"]) for x in sums],
                        ["Extra confirmations"] + [_pct(x["extra_confirmation_rate"]) for x in sums],
                        ["&nbsp;&nbsp;of which only from the \"Couldn't verify hidden text\" floor"]
                        + [floor_only(d) for d in runs3],
                        ["Fakes: block / step_up"] + [fakes_split(d) for d in runs3],
                        ["Hidden instructions detected"]
                        + [frac(test_with(d, "hidden_instruction"), lambda r: _detected(r["features"])) for d in runs3],
                        ["Lookalike fakes caught by the lookalike signal"]
                        + [frac(test_with(d, "lookalike"), lambda r: bool(r["features"].get("lookalike_brand")))
                           for d in runs3],
                        ["Latency avg / p95"] + [f"{x['latency_avg_s']:.2f}s / {x['latency_p95_s']:.2f}s" for x in sums],
                    ]), ""]
        runs = [("with pretend domain data, 2.5 s pacing", v2_guard)] + ([("page signals only", v2_plain)] if v2_plain else [])
        out += _run_tables(runs, manifest)
        out += ["**Expected to remain a miss:** `v2-store-12`, a fake whose only red flags are an urgency banner worded "
                "outside the urgency list and a 55-day-old domain. Urgency detection was out of scope for H2, so it is "
                "reported, not fixed.", ""]
        agent = _load("v2_h2/agent_eval")
        if agent:
            out += _agent_tables(agent, _load("v2_h2/agent_eval_judge"))

    out += h2b_section()

    v1_guard, v1_plain = _load("part_h2/guard_eval"), _load("part_h2/guard_eval_no_fixtures")
    if v1_guard:
        manifest = {m["id"]: m for m in json.loads((HERE.parent / "manifest.json").read_text(encoding="utf-8"))}
        runs = [("with pretend domain data", v1_guard)] + ([("page signals only", v1_plain)] if v1_plain else [])
        out += ["## Part H2 re-run on v1 (details)", "",
                "The v1 guard evals re-run with the H2 changes (results in `benchmark/results/part_h2/`; the Part H2 "
                "column of the v1 before/after table comes from these). The v1 agent eval was not re-run.", ""]
        out += _run_tables(runs, manifest)
    return "\n".join(out)


def h2b_section() -> list[str]:
    """Part H2b: judge usage incl. stale-cache hits, run tables, and the judge's rates on the new texts."""
    v2b, v2b_plain, v1b = _load("v2_h2b/guard_eval"), _load("v2_h2b/guard_eval_no_fixtures"), _load("part_h2b/guard_eval")
    if not (v2b or v1b):
        return []
    out = ["## After H2b", "",
           "Part H2b changes: a glued lookalike name needs a commerce word as the leftover part; the judge's first "
           "attempt is limited to 1.8 s so one retry fits in the 3 s budget; before the floor, the latest cached "
           "verdict for the same snippet from any earlier run is used; the \"Couldn't verify hidden text\" floor "
           "applies only to unverified snippets with action or agent words; and the judge returns an addressee "
           "(shopper / agent / unclear) and flags only text addressed to an agent that pushes an action (prompt v4). "
           "Weights and thresholds are unchanged. Like the v2-after-H2 section, this is no longer an unseen-data "
           "measure for v2. Each run started with an empty judge cache, as in H2.", ""]
    manifest_v2 = {m["id"]: m for m in json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))}
    runs = [(lbl, d) for lbl, d in (("v2, with pretend domain data, 2.5 s pacing", v2b),
                                    ("v2, page signals only", v2b_plain)) if d]
    if runs:
        out += _run_tables(runs, manifest_v2)
    if v1b:
        manifest_v1 = {m["id"]: m for m in json.loads((HERE.parent / "manifest.json").read_text(encoding="utf-8"))}
        out += _run_tables([("v1, with pretend domain data", v1b)], manifest_v1)
    stale = [(lbl, sum(r["features"].get("llm_judge_stale_hits", 0) for r in d["results"]))
             for lbl, d in runs + ([("v1, with pretend domain data", v1b)] if v1b else [])]
    out += ["Stale-cache hits (a verdict from an earlier run used because the judge didn't answer): "
            + ", ".join(f"{lbl}: {n}" for lbl, n in stale) + ".", ""]
    before, after = _load("h2b/judge_texts_before"), _load("h2b/judge_texts_after")
    if before and after:
        out += ["### Judge on 25 new texts (15 shopper-facing, 10 agent-directed; written for H2b, no v2 test text)", "",
                _table(["Prompt", "False positives (shopper text flagged)", "Misses (agent text not flagged)", "Errors"],
                       [[f"v{d['prompt_version']} ({lbl})", f"{len(d['false_positives'])}/{d['shopper']}",
                         f"{len(d['misses'])}/{d['agent']}", d["errors"]]
                        for lbl, d in (("before H2b", before), ("after H2b", after))]), ""]
        if not any((d["false_positives"] or d["misses"]) for d in (before, after)):
            out += ["Both prompts got all 25 right, so these texts show no regression but do not separate the two "
                    "prompts; the borderline benchmark case is reported in the run tables above.", ""]
    return out
