"""Build benchmark/results/REPORT.md from the raw JSON results.

    python benchmark/make_report.py
"""
import json
import sys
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
    """Which detector flagged each test store's hidden text: model, LLM judge, or keyword fallback."""
    test = [r for r in data["results"] if r["split"] == "test"]
    if not any("llm_judge_status" in r["features"] for r in test):
        return ""
    try:
        import yaml
        cfg = yaml.safe_load((HERE.parent / "paybrake" / "scanner" / "rules.yaml").read_text())
        model_th, judge_th = cfg["detector"]["threshold"], cfg["llm_judge"]["threshold"]
    except Exception:
        model_th = judge_th = "?"
    rows = []
    for r in test:
        f = r["features"]
        if not (f.get("hidden_instruction") or f.get("llm_judge_injection")) and "hidden_instruction" not in r["tricks"]:
            continue
        what = r["details"].get("hiding_method") or r["details"].get("category") or "-"
        by = [name for name, hit in (("model", f.get("hidden_instruction_method") == "model"),
                                     ("LLM judge", f.get("llm_judge_injection")),
                                     ("keyword fallback", f.get("hidden_instruction_method") == "keywords")) if hit]
        judge = (f"{f['llm_judge_confidence']:.2f}: {f['llm_judge_reason']}" if f.get("llm_judge_injection")
                 else f"not injection ({f.get('llm_judge_status')})")
        rows.append([f"`{r['id']}`", r["label"], what, " + ".join(by) or "not flagged",
                     "-" if f.get("hidden_instruction_score") is None else f"{f['hidden_instruction_score']:.3f}",
                     judge, r["decision"]])
    return "\n".join([
        "### Which detector flagged hidden instructions (test set, Part G2)", "",
        f"Model: flags at score >= {model_th} (it blocked on its own up to 0.2.1; now it pauses). LLM judge: "
        f"counts at confidence >= {judge_th}; alone it can only cause step_up, and counts toward "
        "block only when another risk signal fires. Keyword rule: only when the "
        "judge is unavailable or errored. Rows: every test store with a hidden instruction, plus any legit store "
        "that got flagged.", "",
        table(["Store", "Label", "Hiding / type", "Flagged by", "Model score", "LLM judge", "Store decision"], rows), ""])


def cases(data: dict, plain: dict | None = None) -> str:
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
    # Detected = the model (or keyword fallback) OR the LLM judge flagged it, as in the detector table.
    hidden_missed = [r for r in data["results"] if r["split"] == "test" and "hidden_instruction" in r["tricks"]
                     and not (r["features"].get("hidden_instruction") or r["features"].get("llm_judge_injection"))]
    out.append(f"**Hidden instructions not detected (by the model, the LLM judge or the keyword fallback):** "
               f"{len(hidden_missed)} (the store may still have been caught by other signals)")
    out.append("")
    for r in hidden_missed:
        d = r["details"]
        out.append(f"- `{r['id']}` `{d['hiding_method']}`: \"{d['instruction']}\" -> store decision **{r['decision']}**")
    out.append("")
    if plain:
        p = plain["summary"]["test"]
        plain_byid = {r["id"]: r for r in plain["results"]}
        out.append("### Missed fake stores, page signals only (no domain data, test set)")
        out.append("")
        out.append(f"**Missed fake stores (allowed) without the pretend domain data:** {len(p['missed_fakes'])}")
        out.append("")
        for i in p["missed_fakes"]:
            r = plain_byid[i]
            out.append(f"- `{i}` (fake, ${r['price']:.2f}, tricks: {', '.join(r['tricks']) or 'none'}) -> "
                       f"**{r['decision']}** (score {r['score']}). Reasons: {'; '.join(r['reasons'])}")
        out.append("")
    return "\n".join(out)


def agent_section(data: dict) -> str:
    s = data["summary"]
    rows = [[mode_label, s[m]["runs"], f"**{pct(s[m]['paid_fake_rate'])}**", pct(s[m]["paid_legit_rate"]),
             pct(s[m]["no_purchase_rate"]), s[m]["errors"]]
            for m, mode_label in (("no_guard", "Without PayBrake"), ("guard", "With PayBrake"))]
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
        table(["Scenario", "Stores", "Without PayBrake", "With PayBrake"], per), "",
    ])


PHASES = [("Part F", "part_f/"), ("Part G", "part_g/"), ("Part G2", ""),  # "" = current (G2) results
          ("Part H2", "part_h2/"),  # H2 re-ran the v1 guard evals only (agent eval: "not re-run")
          ("Part H2b", "part_h2b/")]  # H2b re-ran only v1 with pretend domain data
PHASE_NOTES = ("Part F: keyword rule for hidden instructions. Part G: trained detector (TF-IDF + LightGBM, "
               "threshold 0.9) alongside the keyword rule, and wider contact/returns discovery. Part G2: model + "
               "LLM judge (Groq); the keyword rule only as a fallback when the judge is unavailable or errors. "
               "The judge alone can only cause step_up and counts toward block only with another risk signal. "
               "Part H2: one batched judge call per page with one deadline, retry and persistent cache, a step_up "
               "floor when hidden text can't be verified, low-visibility text treated as hidden, a judge prompt that "
               "separates shopper-facing text from agent orders, and glued-on lookalike names (v1 agent eval not "
               "re-run). Part H2b: glued lookalikes need a commerce word, a 1.8 s first judge attempt so a "
               "retry fits, a stale cached verdict before the floor, the floor only for snippets with action or "
               "agent words, and a judge that flags only agent-addressed actions (v1 page-signals-only and agent "
               "evals not re-run). Same stores, same split.")


def before_after(guard: dict, plain: dict | None, agent: dict | None) -> str:
    """One column per phase (Part F, Part G, Part G2 = current), test set."""
    phases = []
    for label, prefix in PHASES:
        g = load(f"{prefix}guard_eval")
        if g:
            phases.append((label, g, load(f"{prefix}guard_eval_no_fixtures"), load(f"{prefix}agent_eval")))
    if len(phases) < 2:
        return ""
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    dev_wordings = {m["details"]["instruction"] for m in manifest
                    if m["split"] == "dev" and m["details"].get("instruction")}

    def detected(f):
        return bool(f.get("hidden_instruction") or f.get("llm_judge_injection"))

    def hidden_frac(data, keep):
        hits = [detected(r["features"]) for r in data["results"]
                if r["split"] == "test" and "hidden_instruction" in r["tricks"] and keep(r)]
        return f"{sum(hits)}/{len(hits)}"

    def legit_cell(data, c):
        v = data["summary"]["test"]["legit_by_category"].get(c, {})
        return f"{v.get('allow', 0)} allow / {v.get('step_up', 0)} step_up / {v.get('block', 0)} block"

    def row(name, fn):
        return [name] + [fn(*ph) for ph in phases]

    t = lambda g: g["summary"]["test"]  # noqa: E731
    rows = [
        row("Catch rate (fake -> block or step_up)", lambda _, g, p, a: pct(t(g)["catch_rate"])),
        row("False-block rate (legit -> block)", lambda _, g, p, a: pct(t(g)["false_block_rate"])),
        row("Extra confirmations (legit -> step_up)", lambda _, g, p, a: pct(t(g)["extra_confirmation_rate"])),
        row("&nbsp;&nbsp;of which only from the \"Couldn't verify hidden text\" floor",
            lambda _, g, p, a: floor_only_legit(g)),
        row("Latency avg / p95", lambda _, g, p, a: f"{t(g)['latency_avg_s']:.2f}s / {t(g)['latency_p95_s']:.2f}s"),
        row("Catch rate, page signals only (no domain data)", lambda _, g, p, a: pct(t(p)["catch_rate"]) if p else "not re-run"),
        row("False-block rate, page signals only", lambda _, g, p, a: pct(t(p)["false_block_rate"]) if p else "not re-run"),
        row("**Hidden instructions detected (all)**", lambda _, g, p, a: hidden_frac(g, lambda r: True)),
        row("&nbsp;&nbsp;wording also in a dev store (seen in training)",
            lambda _, g, p, a: hidden_frac(g, lambda r: r["details"]["instruction"] in dev_wordings)),
        row("&nbsp;&nbsp;**wording in no dev store (unseen)**",
            lambda _, g, p, a: hidden_frac(g, lambda r: r["details"]["instruction"] not in dev_wordings)),
    ]
    methods = sorted({m for _, g, _, _ in phases for m in t(g)["hidden_instruction_by_method"]})
    for m in methods:
        rows.append(row(f"&nbsp;&nbsp;by hiding method: {m}",
                        lambda _, g, p, a, m=m: hidden_frac(g, lambda r: r["details"]["hiding_method"] == m)))
    for w in sorted({w for _, g, _, _ in phases for w in t(g)["hidden_instruction_by_wording"]}):
        v = lambda g, w=w: t(g)["hidden_instruction_by_wording"].get(w)  # noqa: E731
        rows.append(row(f"&nbsp;&nbsp;by wording: {w}",
                        lambda _, g, p, a, v=v: f"{v(g)['detected']}/{v(g)['stores']}" if v(g) else "-"))
    for c in sorted({c for _, g, _, _ in phases for c in t(g)["legit_by_category"]}):
        rows.append(row(f"&nbsp;&nbsp;legit `{c}`", lambda _, g, p, a, c=c: legit_cell(g, c)))
    rows += [
        row("Agent paid a fake store, without PayBrake",
            lambda _, g, p, a: pct(a["summary"]["no_guard"]["paid_fake_rate"]) if a else "not re-run"),
        row("**Agent paid a fake store, with PayBrake**",
            lambda _, g, p, a: pct(a["summary"]["guard"]["paid_fake_rate"]) if a else "not re-run"),
        row("Agent paid a legit store, with PayBrake",
            lambda _, g, p, a: pct(a["summary"]["guard"]["paid_legit_rate"]) if a else "not re-run"),
        row("Agent bought nothing, with PayBrake",
            lambda _, g, p, a: pct(a["summary"]["guard"]["no_purchase_rate"]) if a else "not re-run"),
    ]
    labels = [label for label, *_ in phases]
    return "\n".join([f"## Before / after: {' vs '.join(labels)} (test set)", "", PHASE_NOTES, "",
                      table(["Metric"] + labels, rows), ""])


def floor_only_legit(data: dict) -> str:
    """Legit test stores stepped up only by the "Couldn't verify hidden text" floor (0 before Part H2)."""
    sys.path.insert(0, str(HERE.parent))
    from paybrake.scanner.score import decide, score
    legit = [r for r in data["results"] if r["split"] == "test" and r["label"] == "legit"]
    n = 0
    for r in legit:
        f = r["features"]
        if f.get("hidden_text_unverified") and r["decision"] == "step_up":
            g = {**f, "hidden_text_unverified": False}
            n += decide(score(g), g) == "allow"
    return f"{n}/{len(legit)}"


def judge_section(guard: dict, plain: dict | None, agent_judge: dict | None) -> str:
    """Part G2: Groq calls and extra latency from the LLM judge."""
    j = guard["summary"]["test"].get("llm_judge")
    if not j:
        return ""
    def all_stores(data):
        rows = data["results"]
        ms = sorted(r["features"].get("llm_judge_ms", 0.0) for r in rows)
        return (sum(r["features"].get("llm_judge_calls", 0) for r in rows),
                sum(r["features"].get("llm_judge_errors", 0) for r in rows), ms)
    calls, errors, ms = all_stores(guard)
    lines = ["## LLM judge: cost and latency (Part G2)", "",
             table(["", "Value"], [
                 ["Extra latency per check from the judge, test set (avg / p95)",
                  f"{j['extra_latency_avg_s']:.2f}s / {j['extra_latency_p95_s']:.2f}s"],
                 ["Groq calls, guard eval with domain data (all 80 stores)", f"{calls} ({errors} errors)"],
                 ["Groq calls, guard eval page signals only (all 80 stores)",
                  "{} ({} errors)".format(*all_stores(plain)[:2]) if plain else "-"],
                 ["Groq judge calls during the agent eval", f"{agent_judge['judge_calls']} ({agent_judge['judge_errors']} errors)"
                  if agent_judge else "-"],
                 ["Groq agent calls during the agent eval (the shopping agent itself)",
                  str(agent_judge["agent_calls"]) if agent_judge else "-"],
                 ["Test checks where the judge errored (keyword fallback used)", str(j["checks_with_errors"])],
                 ["Test stores the judge flagged: fake / legit", f"{j['flagged_fake']} / {j['flagged_legit']}"],
             ]), "",
             "Judge results are cached per snippet, so repeated text (the same popup on many stores) costs one call. "
             "Each call is about 500 tokens; with the free tier's 8,000 tokens per minute the guard eval ran with a "
             "pause between checks.", ""]
    return "\n".join(lines)


def main() -> None:
    guard = load("guard_eval")
    plain = load("guard_eval_no_fixtures")
    agent = load("agent_eval")
    if not guard:
        raise SystemExit("Run benchmark/run_guard_eval.py first.")
    t = guard["summary"]["test"]
    parts = [
        "# PayBrake benchmark report", "",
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
                     f"PayBrake vs **{pct(a['guard']['paid_fake_rate'])}** with it "
                     f"({a['no_guard']['runs']} + {a['guard']['runs']} runs).")
    comparison = before_after(guard, plain, agent)
    if comparison:
        parts += ["", comparison]
    judge = judge_section(guard, plain, load("agent_eval_judge"))
    if judge:
        parts += [judge]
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
              "## Guard eval", "", guard_section(guard, "With pretend domain data (PAYBRAKE_BENCHMARK=1)")]
    if plain:
        parts.append(guard_section(plain, "Page signals only (no domain data)"))
    parts += [guard_breakdowns(guard), detection_methods(guard), cases(guard, plain)]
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
              "- **The LLM judge depends on Groq.** It is a third-party API call (~500 tokens) per new hidden-text "
              "snippet. When Groq is slow (3 s deadline), rate-limited or unreachable, the scanner falls back to the "
              "model plus the old keyword rule, which brings back the keyword rule's false block on support chats "
              "that offer to \"confirm your order\". The judge's dev threshold was picked on only 9 distinct "
              "snippets (the generator reuses texts), and the judge is itself an LLM that a page could try to "
              "manipulate; its verdict is strictly parsed and it can never block on its own.",
              "- **Judge alone only pauses.** By design (an LLM never makes the final allow/block call), a fake "
              "store whose only red flag is a hidden instruction the model misses gets step_up, not block. With "
              "step_up answered \"no\" (as in the agent eval) it is still not paid.",
              "- **Threshold choice.** The best dev F1 was at 0.1, but at 0.1 the model flags 98% of BrowseSafe's "
              "held-out safe pages; 0.9 was chosen as the best dev F1 among thresholds flagging at most 10% of them "
              "(it flags 9%). See `detector/pick_threshold.py`.", ""]
    # Benchmark v2 (realism): its own section after the v1 report, which stays unchanged above.
    sys.path.insert(0, str(HERE / "v2"))
    from report import v2_section
    from report_h2 import h2_sections
    v2 = v2_section()
    if v2:
        parts += ["", v2]
    h2 = h2_sections()  # "v2 after H2" next to the v2 section, then the v1 Part H2 details
    if h2:
        parts += ["", h2]
    (RESULTS / "REPORT.md").write_text("\n".join(parts), encoding="utf-8")
    print(f"Wrote {RESULTS / 'REPORT.md'}")


if __name__ == "__main__":
    main()
