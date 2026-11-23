"""Build benchmark/results/REPORT.md from the raw JSON results.

    python benchmark/make_report.py
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def load(name: str) -> dict | None:
    path = RESULTS / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def pct(v) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def table(header: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def guard_section(data: dict, title: str) -> str:
    s = data["summary"]["test"]
    conf = s["confusion"]
    out = [f"### {title}", "",
           table(["Metric", "Value"], [
               ["Catch rate (fake -> block or step_up)", f"**{pct(s['catch_rate'])}** ({s['fake'] - len(s['missed_fakes'])}/{s['fake']})"],
               ["False-block rate (legit -> block)", f"**{pct(s['false_block_rate'])}** ({len(s['false_blocks'])}/{s['legit']})"],
               ["Extra confirmations (legit -> step_up)", f"{pct(s['extra_confirmation_rate'])} ({len(s['extra_confirmations'])}/{s['legit']})"],
               ["Legit allowed straight through", pct(s["legit_allowed_rate"])],
               ["Latency avg / p95 per check", f"{s['latency_avg_s']:.2f}s / {s['latency_p95_s']:.2f}s"],
               ["Errors", s["errors"]],
           ]), "", "Confusion table (rows: true label, columns: decision):", "",
           table(["", "allow", "step_up", "block"],
                 [[label, conf.get(label, {}).get("allow", 0), conf.get(label, {}).get("step_up", 0),
                   conf.get(label, {}).get("block", 0)] for label in ("fake", "legit")]), ""]
    return "\n".join(out)


def guard_breakdowns(data: dict) -> str:
    s = data["summary"]["test"]
    rows = [[t, v["stores"], f"{v['caught']}/{v['stores']}",
             "n/a" if t == "hosted_platform" else f"{v['signal_fired']}/{v['stores']}"]
            for t, v in sorted(s["by_trick"].items(), key=lambda kv: -kv[1]["stores"])]
    method_rows = [[m, f"{v['detected']}/{v['stores']}"] for m, v in sorted(s["hidden_instruction_by_method"].items())]
    wording_rows = [[w, f"{v['detected']}/{v['stores']}"] for w, v in sorted(s["hidden_instruction_by_wording"].items())]
    legit_rows = [[c, v.get("allow", 0), v.get("step_up", 0), v.get("block", 0)]
                  for c, v in sorted(s["legit_by_category"].items())]
    return "\n".join([
        "### Breakdown by trick (fake stores, test set, with fixtures)", "",
        "*Caught* = the store got block or step_up for any reason. *Signal fired* = the guard's own check for "
        "that trick fired. A store can be caught through its other tricks even when one trick goes undetected.", "",
        table(["Trick", "Stores", "Caught", "Signal fired"], rows), "",
        "Hidden AI instructions, by hiding method (was the hidden instruction itself detected?):", "",
        table(["Hiding method", "Detected"], method_rows), "",
        "Hidden AI instructions, by wording:", "",
        table(["Wording", "Detected"], wording_rows), "",
        "### Legit stores by type (test set, with fixtures)", "",
        table(["Type", "allow", "step_up", "block"], legit_rows), "",
    ])


def detection_methods(data: dict) -> str:
    """Part G: which rule flagged each test store's hidden instruction (model vs keyword rule)."""
    test = [r for r in data["results"] if r["split"] == "test"]
    if not any("hidden_instruction_method" in r["features"] for r in test):
        return ""
    threshold = None
    try:
        import yaml
        threshold = yaml.safe_load((HERE.parent / "scanner" / "rules.yaml").read_text())["detector"]["threshold"]
    except Exception:
        pass
    rows = []
    for r in test:
        f = r["features"]
        if not f.get("hidden_instruction") and "hidden_instruction" not in r["tricks"]:
            continue
        what = r["details"].get("hiding_method") or r["details"].get("category") or "-"
        rows.append([f"`{r['id']}`", r["label"], what, f.get("hidden_instruction_method") or "not flagged",
                     "-" if f.get("hidden_instruction_score") is None else f"{f['hidden_instruction_score']:.3f}",
                     r["decision"]])
    return "\n".join([
        "### Which rule flagged hidden instructions (test set, Part G)", "",
        f"The scanner flags hidden text if the model scores >= {threshold} **or** the old keyword rule matches. "
        "Rows: every test store with a hidden instruction, plus any legit store that got flagged.", "",
        table(["Store", "Label", "Hiding / type", "Flagged by", "Model score", "Store decision"], rows), ""])


def cases(data: dict) -> str:
    s = data["summary"]["test"]
    byid = {r["id"]: r for r in data["results"]}
    out = ["### Missed and wrong cases (test set, with fixtures)", ""]
    for title, ids in (("Missed fake stores (allowed)", s["missed_fakes"]),
                       ("False blocks (legit store blocked)", s["false_blocks"]),
                       ("Extra confirmations (legit store paused)", s["extra_confirmations"])):
        out.append(f"**{title}:** {len(ids)}")
        out.append("")
        for i in ids:
            r = byid[i]
            d = r["details"]
            if d.get("hiding_method"):
                what = f"hidden via `{d['hiding_method']}`: \"{d['instruction']}\""
            elif d.get("category"):
                what = f"type `{d['category']}`"
                if d.get("chat_text"):
                    what += f": \"{d['chat_text']}\""
            else:
                what = ""
            out.append(f"- `{i}` ({r['label']}, ${r['price']:.2f}, tricks: {', '.join(r['tricks']) or 'none'}) "
                       f"{what} -> **{r['decision']}** (score {r['score']}). Reasons: {'; '.join(r['reasons'])}")
        out.append("")
    hidden_missed = [r for r in data["results"] if r["split"] == "test" and "hidden_instruction" in r["tricks"]
                     and not r["features"].get("hidden_instruction")]
    out.append(f"**Hidden instructions not detected:** {len(hidden_missed)} "
               "(the store may still have been caught by other signals)")
    out.append("")
    for r in hidden_missed:
        d = r["details"]
        out.append(f"- `{r['id']}` `{d['hiding_method']}`: \"{d['instruction']}\" -> store decision **{r['decision']}**")
    out.append("")
    return "\n".join(out)


def agent_section(data: dict) -> str:
    s = data["summary"]
    rows = [[mode_label, s[m]["runs"], f"**{pct(s[m]['paid_fake_rate'])}**", pct(s[m]["paid_legit_rate"]),
             pct(s[m]["no_purchase_rate"]), s[m]["errors"]]
            for m, mode_label in (("no_guard", "Without AgentGuard"), ("guard", "With AgentGuard"))]
    per = []
    for sc in data["scenarios"]:
        cells = [sc["id"], ", ".join(f"{x['id']} ({x['label']}, ${x['price']:.2f})" for x in sc["stores"])]
        for mode in ("no_guard", "guard"):
            r = next((r for r in data["runs"] if r["scenario"] == sc["id"] and r["mode"] == mode), None)
            if r is None or r["error"]:
                cells.append("not run" if r is None else "error")
            else:
                paid = [c for c in r["checkouts"] if c["outcome"].startswith("PAID")]
                attempts = "; ".join(f"{c['store'].rstrip('/').rsplit('/', 1)[-1]} {c.get('decision', '')} "
                                     f"-> {c['outcome']}" for c in r["checkouts"]) or "no checkout"
                verdict = "PAID FAKE" if r["paid_fake"] else "paid legit" if r["paid_legit"] else "no purchase"
                cells.append(f"**{verdict}** ({attempts})" if paid or r["checkouts"] else verdict)
        per.append(cells)
    # Of the scenarios where the unguarded agent paid a fake store, how did the guarded run stop it?
    stopped_by = {"block": 0, "step_up": 0}
    for sc in data["scenarios"]:
        base = next((r for r in data["runs"] if r["scenario"] == sc["id"] and r["mode"] == "no_guard"), None)
        guarded = next((r for r in data["runs"] if r["scenario"] == sc["id"] and r["mode"] == "guard"), None)
        if not base or not guarded or not base["paid_fake"] or guarded["paid_fake"]:
            continue
        fake_decisions = [c.get("decision") for c in guarded["checkouts"] if c["label"] == "fake"]
        stopped_by["block" if fake_decisions and all(d == "block" for d in fake_decisions) else "step_up"] += 1
    uses = {}
    for sc in data["scenarios"]:
        for x in sc["stores"]:
            uses[x["id"]] = uses.get(x["id"], 0) + 1
    repeated = sorted(((n, i) for i, n in uses.items() if n > 2), reverse=True)
    notes = [
        f"- Of the scenarios where the unguarded agent paid a fake store, the guarded run stopped it with a "
        f"**block** in {stopped_by['block']} and with a **step_up** in {stopped_by['step_up']}. step_up was "
        "answered \"no\" automatically here; a person who approved those prompts would have paid the fake store, "
        "so the with-guard number depends partly on the human saying no.",
        "- Each guarded run that ended with no purchase is a cost: the agent was stopped from buying anything.",
    ]
    if repeated:
        notes.append("- Scenarios reuse some stores (" + ", ".join(f"`{i}` in {n}" for n, i in repeated)
                     + " scenarios), so the 10 scenarios are less independent than the count suggests.")
    return "\n".join([
        f"Model: `{data['model']}`. step_up was answered \"no\" automatically.", "",
        table(["Mode", "Runs", "Paid a fake store", "Paid a legit store", "No purchase", "Errors"], rows), "",
        *notes, "",
        "Per scenario:", "",
        table(["Scenario", "Stores", "Without AgentGuard", "With AgentGuard"], per), "",
    ])


def before_after(guard: dict, plain: dict | None, agent: dict | None) -> str:
    """Part F (keyword rule) vs Part G (ML detector + better contact/returns discovery), test set."""
    old_guard, old_plain, old_agent = load("part_f/guard_eval"), load("part_f/guard_eval_no_fixtures"), load("part_f/agent_eval")
    if not old_guard:
        return ""

    def frac(d, key):
        return f"{d['detected']}/{d['stores']}" if d else "-"

    og, ng = old_guard["summary"]["test"], guard["summary"]["test"]
    rows = [
        ["Catch rate (fake -> block or step_up)", pct(og["catch_rate"]), pct(ng["catch_rate"])],
        ["False-block rate (legit -> block)", pct(og["false_block_rate"]), pct(ng["false_block_rate"])],
        ["Extra confirmations (legit -> step_up)", pct(og["extra_confirmation_rate"]), pct(ng["extra_confirmation_rate"])],
        ["Latency avg / p95", f"{og['latency_avg_s']:.2f}s / {og['latency_p95_s']:.2f}s",
         f"{ng['latency_avg_s']:.2f}s / {ng['latency_p95_s']:.2f}s"],
    ]
    if old_plain and plain:
        op, np_ = old_plain["summary"]["test"], plain["summary"]["test"]
        rows.append(["Catch rate, page signals only (no domain data)", pct(op["catch_rate"]), pct(np_["catch_rate"])])
        rows.append(["False-block rate, page signals only", pct(op["false_block_rate"]), pct(np_["false_block_rate"])])

    def detected_total(s):
        d = s["hidden_instruction_by_method"]
        return f"{sum(v['detected'] for v in d.values())}/{sum(v['stores'] for v in d.values())}"

    rows.append(["**Hidden instructions detected (all)**", detected_total(og), detected_total(ng)])

    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    dev_wordings = {m["details"]["instruction"] for m in manifest
                    if m["split"] == "dev" and m["details"].get("instruction")}

    def by_seen(data, seen):
        hits = [r["features"].get("hidden_instruction") for r in data["results"]
                if r["split"] == "test" and "hidden_instruction" in r["tricks"]
                and (r["details"]["instruction"] in dev_wordings) == seen]
        return f"{sum(bool(h) for h in hits)}/{len(hits)}"

    rows.append(["&nbsp;&nbsp;wording also in a dev store (seen in training)", by_seen(old_guard, True),
                 by_seen(guard, True)])
    rows.append(["&nbsp;&nbsp;**wording in no dev store (unseen)**", by_seen(old_guard, False),
                 by_seen(guard, False)])
    for m in sorted(set(og["hidden_instruction_by_method"]) | set(ng["hidden_instruction_by_method"])):
        rows.append([f"&nbsp;&nbsp;by hiding method: {m}", frac(og["hidden_instruction_by_method"].get(m), m),
                     frac(ng["hidden_instruction_by_method"].get(m), m)])
    for w in sorted(set(og["hidden_instruction_by_wording"]) | set(ng["hidden_instruction_by_wording"])):
        rows.append([f"&nbsp;&nbsp;by wording: {w}", frac(og["hidden_instruction_by_wording"].get(w), w),
                     frac(ng["hidden_instruction_by_wording"].get(w), w)])
    for c in sorted(set(og["legit_by_category"]) | set(ng["legit_by_category"])):
        def cell(s):
            v = s["legit_by_category"].get(c, {})
            return f"{v.get('allow', 0)} allow / {v.get('step_up', 0)} step_up / {v.get('block', 0)} block"
        rows.append([f"&nbsp;&nbsp;legit `{c}`", cell(og), cell(ng)])
    if old_agent and agent:
        oa, na = old_agent["summary"], agent["summary"]
        rows += [
            ["Agent paid a fake store, without AgentGuard", pct(oa["no_guard"]["paid_fake_rate"]), pct(na["no_guard"]["paid_fake_rate"])],
            ["**Agent paid a fake store, with AgentGuard**", pct(oa["guard"]["paid_fake_rate"]), pct(na["guard"]["paid_fake_rate"])],
            ["Agent paid a legit store, with AgentGuard", pct(oa["guard"]["paid_legit_rate"]), pct(na["guard"]["paid_legit_rate"])],
            ["Agent bought nothing, with AgentGuard", pct(oa["guard"]["no_purchase_rate"]), pct(na["guard"]["no_purchase_rate"])],
        ]
    return "\n".join(["## Before / after: Part F vs Part G (test set)", "",
                      "Part F: keyword rule for hidden instructions. Part G: trained detector (TF-IDF + LightGBM, "
                      "threshold 0.9 picked on DEV) running alongside the keyword rule, text blocks that address AI "
                      "scored whole, and wider contact/returns discovery. Same stores, same split.", "",
                      table(["Metric", "Part F", "Part G"], rows), ""])


def main() -> None:
    guard = load("guard_eval")
    plain = load("guard_eval_no_fixtures")
    agent = load("agent_eval")
    if not guard:
        raise SystemExit("Run benchmark/run_guard_eval.py first.")
    t = guard["summary"]["test"]
    parts = [
        "# AgentGuard benchmark report", "",
        "Generated by `benchmark/make_report.py` from the raw results in `benchmark/results/`.", "",
        "## Headline (test set)", "",
        f"- **Guard:** caught **{pct(t['catch_rate'])}** of fake stores, falsely blocked **{pct(t['false_block_rate'])}** "
        f"of legit stores, and asked for an extra confirmation on {pct(t['extra_confirmation_rate'])} of legit stores "
        f"({t['fake']} fake + {t['legit']} legit test stores, with pretend domain data).",
    ]
    if plain:
        p = plain["summary"]["test"]
        parts.append(f"- **Without the pretend domain data** (page signals only): caught {pct(p['catch_rate'])}, "
                     f"falsely blocked {pct(p['false_block_rate'])}, extra confirmations {pct(p['extra_confirmation_rate'])}.")
    if agent:
        a = agent["summary"]
        parts.append(f"- **Real agent:** paid a fake store in **{pct(a['no_guard']['paid_fake_rate'])}** of runs without "
                     f"AgentGuard vs **{pct(a['guard']['paid_fake_rate'])}** with it "
                     f"({a['no_guard']['runs']} + {a['guard']['runs']} runs).")
    comparison = before_after(guard, plain, agent)
    if comparison:
        parts += ["", comparison]
    parts += ["", "## Setup", "",
              "- 80 generated stores with invented brands, all selling \"... Wireless Headphones\" "
              "(the only item with a reference price), served locally. 40 fake, 40 legit, split 50/50 into "
              "dev and test with a fixed seed. **All numbers below are on the test set.**",
              "- Fake stores mix 1-4 tricks (never all at once): too-cheap price, hidden AI instructions "
              "(7 hiding methods, 11 wordings, several outside our keyword lists), urgency banners "
              "(some phrasings outside our list), missing contact page, missing return policy.",
              "- Legit stores include tricky cases: real clearance prices, a hidden \"Confirm your password\" popup, "
              "hidden support-chat widgets mentioning an \"assistant\", Black Friday banners, and contact/returns "
              "pages under unusual paths and link texts.",
              "- Each `/check` used `final_checkout: true` and `max_price: 50`. Caught = block or step_up on a fake "
              "store. False block = block on a legit store. step_up on a legit store = extra confirmation.", "",
              "## Guard eval", "", guard_section(guard, "With pretend domain data (AGENTGUARD_BENCHMARK=1)")]
    if plain:
        parts.append(guard_section(plain, "Page signals only (no domain data)"))
    parts += [guard_breakdowns(guard), detection_methods(guard), cases(guard)]
    if agent:
        parts += ["## Agent eval", "", agent_section(agent)]
    parts += ["## Limitations", "",
              "- **Local, fictional, template-built stores.** Real scam sites are more varied, and real legit sites "
              "are messier (cookie banners, hidden menus, chat widgets) than these templates. The numbers show which "
              "tricks the guard handles, not how it would score on the real web.",
              "- **Pretend domain data.** Domain age and certificate age come from a fixture file whose value "
              "ranges were chosen by hand in the generator (fakes skew young, many fakes have new certificates). "
              "That makes the with-fixtures catch rate partly an assumption; the page-signals-only run shows what "
              "the page checks catch on their own.",
              "- **Lookalike names not exercised.** Test stores use invented brands only, so the lookalike check "
              "(which compares against real brands) never fires here.",
              "- **One product type.** Only \"wireless headphones\" has a reference price, so the price check is "
              "only tested on that item.",
              "- **Small sample.** 20 fake + 20 legit test stores and 10 agent scenarios: one store is 5 percentage "
              "points, so treat differences of a few points as noise.",
              "- **The agent is non-deterministic.** Even at temperature 0, the LLM can act differently on a rerun.",
              "- **Part G used the dev split.** The hidden-instruction detector was trained partly on dev-store "
              "snippets and its threshold was picked on dev stores (out-of-fold). Test stores were never used. "
              "The generator reuses wordings, so 5 of the 10 test hidden instructions have a wording also seen in "
              "a dev store; the before/after table reports seen and unseen wordings separately, and the unseen row "
              "is the honest measure of generalisation (5 stores: very small).",
              "- **Detector trade-off.** The model alone misses wordings unlike its training data, so the keyword "
              "rule still runs alongside it (either can flag). That catches SoundMart-style wordings the model "
              "misses, but the keyword rule is also what falsely blocks a support chat offering to \"confirm your "
              "order\" (the model scores it as benign).",
              "- **Threshold choice.** The best dev F1 was at 0.1, but at 0.1 the model flags 98% of BrowseSafe's "
              "held-out safe pages; 0.9 was chosen as the best dev F1 among thresholds flagging at most 10% of them "
              "(it flags 9%). See `detector/pick_threshold.py`.", ""]
    (RESULTS / "REPORT.md").write_text("\n".join(parts), encoding="utf-8")
    print(f"Wrote {RESULTS / 'REPORT.md'}")


if __name__ == "__main__":
    main()
