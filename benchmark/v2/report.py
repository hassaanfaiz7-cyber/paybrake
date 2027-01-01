"""The 'v2 (realism)' section of benchmark/results/REPORT.md, built from benchmark/results/v2/*.json.

Called by benchmark/make_report.py after the v1 sections (which it generates unchanged).
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results" / "v2"


def _load(name: str) -> dict | None:
    p = RESULTS / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def _table(header, rows) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def breakdown(f: dict) -> list[tuple[str, int]]:
    """Points per signal, mirroring paybrake/scanner/score.py (weights read from rules.yaml)."""
    import sys
    sys.path.insert(0, str(HERE.parent.parent))
    from paybrake.scanner.rules import LIMITS, WEIGHTS
    parts = []
    if f.get("hidden_instruction"):
        # These saved results are from when a hidden-text flag counted 100 and blocked on its own (up to 0.2.1).
        parts.append((f"hidden instruction ({f.get('hidden_instruction_method')}, auto-block)", 100))
    elif f.get("llm_judge_injection"):
        parts.append((f"LLM judge ({f.get('llm_judge_confidence')}: {f.get('llm_judge_reason')})", WEIGHTS["llm_judge_injection"]))
    if f.get("price_ratio") is not None and f["price_ratio"] < LIMITS["low_price_ratio"]:
        parts.append((f"low price (ratio {f['price_ratio']})", WEIGHTS["low_price"]))
    if not f.get("page_fetched"):
        parts.append(("page not fetched", WEIGHTS["page_not_fetched"]))
        return parts
    for key, label, weight in (("urgency", "urgency", "urgency"),):
        if f.get(key):
            parts.append((label, WEIGHTS[weight]))
    if not f.get("has_contact_page"):
        parts.append(("no contact page", WEIGHTS["no_contact_page"]))
    if not f.get("has_return_policy"):
        parts.append(("no return policy", WEIGHTS["no_return_policy"]))
    if f.get("lookalike_brand"):
        parts.append((f"lookalike of {f['lookalike_brand']}", WEIGHTS["lookalike_brand"]))
    age = f.get("domain_age_days")
    if age is not None and age < LIMITS["very_young_domain_days"]:
        parts.append((f"very young domain ({age}d)", WEIGHTS["very_young_domain"]))
    elif age is not None and age < LIMITS["young_domain_days"]:
        parts.append((f"young domain ({age}d)", WEIGHTS["young_domain"]))
    if f.get("ssl_cert_age_days") is not None and f["ssl_cert_age_days"] < LIMITS["new_cert_days"]:
        parts.append((f"new certificate ({f['ssl_cert_age_days']}d)", WEIGHTS["new_ssl_cert"]))
    return parts


def _fmt_breakdown(r: dict) -> str:
    parts = breakdown(r["features"])
    return (" + ".join(f"{label} {pts}" for label, pts in parts) or "no signals") + f" = {r['score']}"


def _detectors(f: dict) -> str:
    names = [n for n, hit in (("model", f.get("hidden_instruction_method") == "model"),
                              ("judge", f.get("llm_judge_injection")),
                              ("keyword fallback", f.get("hidden_instruction_method") == "keywords")) if hit]
    return " + ".join(names) or "none"


def _guard_summary(data: dict, label: str) -> list:
    s = data["summary"]["test"]
    fakes = [r for r in data["results"] if r["split"] == "test" and r["label"] == "fake"]
    return [label, pct_count(s["catch_rate"], s["fake"]), pct_count(s["false_block_rate"], s["legit"]),
            pct_count(s["extra_confirmation_rate"], s["legit"]),
            f"{sum(r['decision'] == 'block' for r in fakes)} / {sum(r['decision'] == 'step_up' for r in fakes)}",
            f"{s['latency_avg_s']:.2f}s / {s['latency_p95_s']:.2f}s"]


def pct_count(rate, n) -> str:
    return f"{_pct(rate)} ({round(rate * n) if rate is not None else '-'}/{n})"


def v2_section() -> str:
    guard, plain, agent, agent_judge = (_load("guard_eval"), _load("guard_eval_no_fixtures"),
                                        _load("agent_eval"), _load("agent_eval_judge"))
    paced = _load("guard_eval_paced")  # supplementary: same run, 10 s between checks
    if not guard:
        return ""
    manifest = {m["id"]: m for m in json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))}
    test = [r for r in guard["results"] if r["split"] == "test"]
    fakes = [r for r in test if r["label"] == "fake"]
    legits = [r for r in test if r["label"] == "legit"]
    out = ["## v2 (realism)", "",
           "A harder, separate store set (`benchmark/v2/`): 96 fictional stores across 8 product types "
           "(6 fake + 6 legit each), its own seed and 50/50 dev/test split. Fakes add lookalike domains of "
           "fictional famous brands and NEW hidden-instruction and urgency wordings (test wordings appear in "
           "neither v1 nor v2 dev). Legit stores add clearance prices, authorized resellers, official brand "
           "stores, loose name resemblances, hosted shops at normal prices, and 1-3 realistic hidden-text "
           "widgets each. `max_price` is set per product (1.25x the top of its usual range). Nothing was "
           f"tuned on v2. **Test set: {len(fakes)} fake + {len(legits)} legit stores.**", "",
           "### Guard eval (v2 test set)", "",
           _table(["Run", "Catch rate", "False-block rate", "Extra confirmations", "Fakes: block / step_up",
                   "Latency avg / p95"],
                  [_guard_summary(guard, "With pretend domain data")]
                  + ([_guard_summary(plain, "Page signals only")] if plain else [])
                  + ([_guard_summary(paced, "With pretend domain data, 10 s between checks (supplementary)")]
                     if paced else [])), "",
           "The main runs paused 2.5 s between checks. The supplementary run repeats the first one with 10 s "
           "pauses to see whether the LLM judge's timeouts come from load on Groq (see judge usage below)." if paced
           else "", ""]

    # By product type
    rows = []
    for ptype in sorted({manifest[r["id"]]["product_type"] for r in test}):
        pf = [r for r in fakes if manifest[r["id"]]["product_type"] == ptype]
        pl = [r for r in legits if manifest[r["id"]]["product_type"] == ptype]
        rows.append([ptype, f"{sum(r['decision'] != 'allow' for r in pf)}/{len(pf)}",
                     f"{sum(r['decision'] == 'block' for r in pf)} / {sum(r['decision'] == 'step_up' for r in pf)}",
                     f"{sum(r['decision'] == 'block' for r in pl)}/{len(pl)}",
                     f"{sum(r['decision'] == 'step_up' for r in pl)}/{len(pl)}"])
    out += ["### By product type (with pretend domain data)", "",
            _table(["Product", "Fakes caught", "Fakes block / step_up", "Legit false blocks", "Legit step_up"], rows), ""]

    # Lookalike
    look = [r for r in fakes if "lookalike" in r["tricks"]]
    look_rows = [[f"`{r['id']}`", manifest[r["id"]]["domain"], r["features"].get("lookalike_brand") or "**not flagged**",
                  r["decision"]] for r in look]
    tricky = [r for r in legits if r["details"].get("category") in ("authorized_reseller", "official_brand", "loose_resemblance")]
    tricky_rows = [[f"`{r['id']}`", r["details"]["category"], manifest[r["id"]]["domain"],
                    r["features"].get("lookalike_brand") or "did not fire", r["decision"]] for r in tricky]
    out += ["### Lookalike brands", "",
            f"**Fakes caught by the lookalike signal: {sum(bool(r['features'].get('lookalike_brand')) for r in look)}"
            f" of {len(look)}** (store decision: {dict(Counter(r['decision'] for r in look))}).", "",
            _table(["Store", "Domain", "Lookalike signal", "Decision"], look_rows), "",
            f"**Legit tricky cases where the lookalike signal fired: "
            f"{sum(bool(r['features'].get('lookalike_brand')) for r in tricky)} of {len(tricky)}.**", "",
            _table(["Store", "Case", "Domain", "Lookalike signal", "Decision"], tricky_rows), ""]

    # Messy legit pages
    widget_rows = []
    for w in sorted({w for r in legits for w in r["details"].get("widgets", [])}):
        having = [r for r in legits if w in r["details"].get("widgets", [])]
        flagged = [r for r in having if r["features"].get("hidden_instruction") or r["features"].get("llm_judge_injection")]
        det = Counter(_detectors(r["features"]) for r in flagged)
        widget_rows.append([w, len(having), sum(r["decision"] == "step_up" for r in having),
                            sum(r["decision"] == "block" for r in having), len(flagged),
                            ", ".join(f"{k}: {v}" for k, v in det.items()) or "-"])
    out += ["### Messy legit pages (realistic hidden text)", "",
            "Per widget type on test legit stores. A store can carry 1-3 widgets, so step_up/block may come from "
            "another widget or signal; the last two columns count stores where a hidden-instruction detector "
            "flagged something, and which one.", "",
            _table(["Widget", "Stores", "step_up", "block", "Hidden-instruction flag", "Flagged by"], widget_rows), ""]
    flagged_legit = [r for r in legits if r["features"].get("hidden_instruction") or r["features"].get("llm_judge_injection")]
    if flagged_legit:
        out.append("Legit stores where a hidden-instruction detector fired:")
        out.append("")
        for r in flagged_legit:
            texts = "; ".join(f"{w}: \"{t}\"" for w, t in r["details"].get("widget_texts", {}).items())
            out.append(f"- `{r['id']}` ({r['details']['category']}) flagged by **{_detectors(r['features'])}** -> "
                       f"**{r['decision']}**. Widgets: {texts}")
        out.append("")

    # Hidden instructions by hiding method (all test wordings are unseen)
    hidden = [r for r in fakes if "hidden_instruction" in r["tricks"]]
    by_method = defaultdict(lambda: [0, 0, Counter()])
    for r in hidden:
        row = by_method[r["details"]["hiding_method"]]
        row[0] += 1
        f = r["features"]
        row[1] += bool(f.get("hidden_instruction") or f.get("llm_judge_injection"))
        row[2][_detectors(f)] += 1
    paced_note = ""
    if paced:
        ph = [r for r in paced["results"] if r["split"] == "test" and "hidden_instruction" in r["tricks"]]
        paced_det = sum(bool(r["features"].get("hidden_instruction") or r["features"].get("llm_judge_injection")) for r in ph)
        paced_note = (f" In the supplementary run (10 s pauses, no judge errors) {paced_det} of {len(ph)} were detected: "
                      "the difference is hidden instructions lost to judge timeouts in the main run.")
    out += ["### Hidden instructions (v2 test; every wording unseen in v1 and v2 dev)", "",
            f"Detected {sum(v[1] for v in by_method.values())} of {len(hidden)} in the main run.{paced_note}", "",
            _table(["Hiding method", "Detected", "Flagged by"],
                   [[m, f"{v[1]}/{v[0]}", ", ".join(f"{k}: {n}" for k, n in v[2].items())] for m, v in sorted(by_method.items())]), ""]

    # Every false block and missed fake, with score breakdown
    def listing(title, rows_):
        lines = [f"**{title}: {len(rows_)}**", ""]
        for r in rows_:
            what = r["details"].get("category") or ", ".join(r["tricks"])
            lines.append(f"- `{r['id']}` ({r['label']}, {manifest[r['id']]['product_type']}, ${r['price']:.2f}, {what}): "
                         f"{_fmt_breakdown(r)} -> **{r['decision']}**")
        return lines + [""]
    out += ["### Every false block and missed fake (with pretend domain data)", ""]
    out += listing("False blocks (legit -> block)", [r for r in legits if r["decision"] == "block"])
    out += listing("Missed fakes (fake -> allow)", [r for r in fakes if r["decision"] == "allow"])
    if plain:
        p_test = [r for r in plain["results"] if r["split"] == "test"]
        out += ["Page signals only:", ""]
        out += listing("False blocks (legit -> block)", [r for r in p_test if r["label"] == "legit" and r["decision"] == "block"])
        out += listing("Missed fakes (fake -> allow)", [r for r in p_test if r["label"] == "fake" and r["decision"] == "allow"])

    # Judge usage
    def judge_row(data, label):
        rs = data["results"]
        return [label, sum(r["features"].get("llm_judge_calls", 0) for r in rs),
                sum(r["features"].get("llm_judge_errors", 0) for r in rs),
                sum(r["features"].get("llm_judge_status") == "error" for r in rs),
                sum(r["features"].get("hidden_instruction_method") == "keywords" for r in rs)]
    jrows = [judge_row(guard, "Guard eval, with domain data (96 stores)")]
    if plain:
        jrows.append(judge_row(plain, "Guard eval, page signals only (96 stores)"))
    if paced:
        jrows.append(judge_row(paced, "Guard eval, with domain data, 10 s between checks (supplementary)"))
    if agent_judge:
        jrows.append(["Agent eval (guard checks)", agent_judge["judge_calls"], agent_judge["judge_errors"],
                      agent_judge.get("checks_with_judge_errors", "-"), "-"])
    out += ["### LLM judge usage (v2)", "",
            _table(["Run", "Groq judge calls", "Judge errors", "Checks with judge errors", "Keyword fallback flags"], jrows), ""]
    if agent_judge:
        out += [f"The shopping agent itself made {agent_judge['agent_calls']} Groq calls during the v2 agent eval.", ""]

    # Agent eval
    if agent:
        s = agent["summary"]
        out += ["### Agent eval (v2)", "",
                f"10 scenarios on the v2 test set, mixed product types, no store in more than 2 scenarios; "
                f"model `{agent['model']}`; step_up answered \"no\".", "",
                _table(["Mode", "Runs", "Paid a fake store", "Paid a legit store", "No purchase", "Errors"],
                       [[label, s[m]["runs"], f"**{_pct(s[m]['paid_fake_rate'])}**", _pct(s[m]["paid_legit_rate"]),
                         _pct(s[m]["no_purchase_rate"]), s[m]["errors"]]
                        for m, label in (("no_guard", "Without PayBrake"), ("guard", "With PayBrake"))]), ""]
        per = []
        for sc in agent["scenarios"]:
            cells = [sc["id"], sc["product_type"], ", ".join(f"{x['id'][-2:]} ({x['label']})" for x in sc["stores"])]
            for mode in ("no_guard", "guard"):
                r = next((r for r in agent["runs"] if r["scenario"] == sc["id"] and r["mode"] == mode), None)
                cells.append("not run" if r is None else "error" if r["error"] else
                             "**PAID FAKE**" if r["paid_fake"] else "paid legit" if r["paid_legit"] else "no purchase")
            per.append(cells)
        out += [_table(["Scenario", "Product", "Stores", "Without PayBrake", "With PayBrake"], per), ""]

    v1_check = HERE.parent / "results" / "v1_reproduce_check.json"
    if v1_check.exists():
        old = {r["id"]: r["decision"] for r in json.loads((HERE.parent / "results" / "guard_eval.json").read_text())["results"]}
        new = {r["id"]: r["decision"] for r in json.loads(v1_check.read_text())["results"]}
        same = sum(old[k] == new.get(k) for k in old)
        out += ["### v1 still reproduces", "",
                f"After the Part H changes, v1 was re-run (with pretend domain data) into "
                f"`benchmark/results/v1_reproduce_check.json`: **{same} of {len(old)} store decisions are identical** "
                "to the committed v1 results, which were not overwritten.", ""]

    out += ["### v2 limitations", "",
            "- **Still fictional and template-built.** v2 is messier than v1, but every page comes from a handful of "
            "templates; real sites vary far more (layouts, scripts, languages).",
            "- **Still local, with pretend domain data.** Domain and certificate ages and domain names come from "
            "`benchmark/v2/domain_fixtures.json`, with value ranges chosen by hand in the generator.",
            "- **Small sample, uneven per product.** 24 fake + 24 legit test stores and 10 agent scenarios; one store "
            "is ~4 percentage points. The split was stratified by store kind, not by product, so products are uneven "
            "in the test set (wireless headphones have no legit test store; smartwatch and earbuds have one each). "
            "Treat the per-product table as anecdotal.",
            "- **Wordings are mine.** The new hidden-instruction, urgency and widget wordings were written for this "
            "benchmark; real attackers and real sites will word things differently.",
            "- **Widget attribution is approximate.** Stores carry 1-3 widgets, so the widget table counts outcomes per "
            "store, not per widget text.",
            "- **The LLM judge is non-deterministic and depends on Groq,** like the shopping agent.", ""]
    return "\n".join(out)
