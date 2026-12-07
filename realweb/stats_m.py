"""Part M: numbers for REPORT-M.md.

    python realweb/stats_m.py realweb/results_m.json devM               # Part L stats + Part M additions
    python realweb/stats_m.py realweb/results_m.json devM --before      # + before/after against Part L's cold runs
    python realweb/stats_m.py realweb/results_m.json devM --weights payment_prepay_only=30,no_imprint=15

--weights re-scores the SAVED features with other merchant-signal weights (no new requests), to show what a
proposed weight would change. Fail-closed floors and the hard rules are applied as on the server.
"""
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import stats_l  # noqa: E402
from paybrake.scanner import rules  # noqa: E402
from paybrake.scanner import score as score_mod  # noqa: E402

NEW_SIGNALS = {
    "payment_prepay_only": lambda f: bool(f.get("payment_prepay_only")) and not f.get("payment_exotic_only"),
    "payment_exotic_only": lambda f: bool(f.get("payment_exotic_only")),
    "no_imprint": lambda f: bool(f.get("imprint_required")) and f.get("imprint_found") is False,
    "no_company_id": lambda f: bool(f.get("eu_shop")) and bool(f.get("imprint_found"))
                               and f.get("company_id_found") is False,
    "weak_company_contact": lambda f: bool(f.get("company_freemail_only") or f.get("company_mobile_only")),
    "price_below_others": lambda f: bool(f.get("price_below_others")),
    "young_site_30_89": lambda f: f.get("page_fetched") and f.get("domain_age_days") is not None
                                  and 30 <= f["domain_age_days"] < 90,
}


EU_TLDS = {"de", "at", "ch", "fr", "it", "es", "nl", "be", "lu", "pl", "cz", "sk", "hu", "pt", "ie", "dk", "se",
           "fi", "gr", "ro", "bg", "hr", "si", "ee", "lv", "lt", "cy", "mt", "eu"}


def backfill(f: dict, url: str) -> list[str]:
    """Features saved before the 2026-12-07 imprint rule lack imprint_required: rebuild it from the TLD
    (.de/.at/.ch) or "EU shop on a non-EU TLD" (= detected as German-language). Returns notes on guesses."""
    if "imprint_required" in f or not f.get("eu_shop"):
        return []
    tld = url.split("/")[2].rsplit(".", 1)[-1].lower()
    if tld in ("de", "at", "ch"):
        f["imprint_required"] = True
    elif tld not in EU_TLDS:
        f["imprint_required"] = True  # EU shop only because the page is German-language
    else:
        f["imprint_required"] = False  # other EU TLD: German-language unknown from saved features
        return [f"{url.split('/')[2]}: .{tld} shop, German-language unknown; imprint rule NOT applied"]
    return []


def decide_with(f: dict, request: dict, weights: dict) -> tuple[str, int]:
    saved = dict(rules.WEIGHTS)
    try:
        rules.WEIGHTS.update(weights)
        score_mod.WEIGHTS.update(weights)
        pts = score_mod.score(f)
        d = score_mod.decide(pts, f)
    finally:
        rules.WEIGHTS.clear()
        rules.WEIGHTS.update(saved)
        score_mod.WEIGHTS.clear()
        score_mod.WEIGHTS.update(saved)
    if request["cart"]["price"] > request["policy"]["max_price"] or f.get("_timed_out"):
        d = "block" if request["cart"]["price"] > request["policy"]["max_price"] else "step_up"
    return d, pts


def table(rows, decision, weights: dict | None = None) -> dict:
    legit = [r for r in rows if r["label"] == "legit"]
    fake = [r for r in rows if r["label"] == "fake"]
    feats = lambda r: r["response"]["features"]
    real = [r for r in fake if decision(r) != "allow" and (stats_l.real_signals(feats(r)) or new_real(feats(r), weights))]
    only = [r for r in fake if decision(r) != "allow" and r not in real]
    c = collections.Counter(decision(r) for r in legit)
    return {"legit": len(legit), "legit_block": c["block"], "legit_step_up": c["step_up"], "legit_allow": c["allow"],
            "fake": len(fake), "fake_real": len(real), "fake_failclosed": len(only),
            "fake_missed": sum(decision(r) == "allow" for r in fake),
            "fake_block": sum(decision(r) == "block" for r in fake)}


def new_real(f: dict, weights: dict | None = None) -> list[str]:
    """New Part M signals that carry points (weight > 0, as run or in `weights`) and fired."""
    w = {**rules.WEIGHTS, **(weights or {})}
    out = []
    if f.get("price_below_others"):
        out.append("price_below_others")
    for name, fired in NEW_SIGNALS.items():
        if w.get(name, 0) > 0 and fired(f):
            out.append(name)
    return out


def show(t: dict, label: str) -> None:
    print(f"  {label:28} legit block {t['legit_block']}/{t['legit']}, step_up {t['legit_step_up']}, allow "
          f"{t['legit_allow']} | fake real {t['fake_real']}/{t['fake']}, fail-closed {t['fake_failclosed']}, "
          f"missed {t['fake_missed']}, block {t['fake_block']}")


def main() -> None:
    args = sys.argv[1:]
    weights = {}
    if "--weights" in args:
        i = args.index("--weights")
        weights = {k: int(v) for k, v in (kv.split("=") for kv in args[i + 1].split(","))}
        del args[i:i + 2]
    before = "--before" in args
    args = [a for a in args if a != "--before"]
    path, runs = Path(args[0]), args[1:]
    data = json.loads(path.read_text())
    for run in runs:
        R = [r for r in data[run] if "response" in r]
        guesses = []
        for r in R:
            r["response"]["features"]["_timed_out"] = "Check timed out." in r["response"]["reasons"]
            guesses += backfill(r["response"]["features"], r["url"])
        for g in guesses:
            print("  backfill:", g)
        print(f"\n######## {run}: Part M additions")
        feats = lambda r: r["response"]["features"]
        show(table(R, lambda r: r["response"]["decision"]), "as run")
        if weights:
            show(table(R, lambda r: decide_with(feats(r), r["request"], weights)[0], weights), "re-scored")
            changed = [(r, decide_with(feats(r), r["request"], weights)[0]) for r in R]
            for r, d in changed:
                if d != r["response"]["decision"]:
                    print(f"     {r['label']:5} {r['response']['decision']:7} -> {d:7} {r['url'][:70]}")
        print("  new signals fired (fakes / legit):")
        for name, fired in NEW_SIGNALS.items():
            fk = [r for r in R if r["label"] == "fake" and fired(feats(r))]
            lg = [r for r in R if r["label"] == "legit" and fired(feats(r))]
            print(f"    {name:22} fakes {len(fk):2}  legit {len(lg):2}"
                  + (f"   legit: {', '.join(r['url'].split('/')[2] for r in lg)}" if lg else ""))
        pm = collections.Counter(m for r in R for m in feats(r).get("payment_methods", []))
        print(f"  payment methods seen: {dict(pm)}; pages with any: "
              f"{sum(bool(feats(r).get('payment_methods')) for r in R)}/{sum(bool(feats(r).get('page_fetched')) for r in R)}")
        eu = [r for r in R if feats(r).get("eu_shop")]
        print(f"  EU shops: {len(eu)} (imprint found {sum(feats(r).get('imprint_found') is True for r in eu)}, "
              f"company id found {sum(feats(r).get('company_id_found') is True for r in eu)}, "
              f"company id unknown {sum(feats(r).get('company_id_found') is None for r in eu)})")
        conf = sum(feats(r).get("llm_judge_confirm_calls", 0) for r in R)
        dis = sum(feats(r).get("llm_judge_disagreements", 0) for r in R)
        print(f"  judge: confirm calls {conf}, disagreements {dis}, flags kept "
              f"{sum(bool(feats(r).get('llm_judge_injection')) for r in R)}")
        src = collections.Counter(feats(r).get("domain_age_source") for r in R)
        print(f"  site age source: {dict(src)}; unknown: {sum(bool(feats(r).get('site_age_unknown')) for r in R)}")
        if before:
            prev = {}
            for fname, run_name in (("results_l.json", "dev2"), ("results_holdout.json", "holdout2")):
                for r in json.loads((HERE / fname).read_text())[run_name]:
                    if "response" in r:
                        prev[r["url"]] = r
            both = [r for r in R if r["url"] in prev]
            print(f"\n  before/after on the {len(both)} sites in both (Part L cold runs dev2 + holdout2 vs {run}):")
            show(table([prev[r["url"]] for r in both], lambda r: r["response"]["decision"]), "Part L")
            show(table(both, lambda r: r["response"]["decision"]), f"Part M {run}")
            moves = collections.Counter((r["label"], prev[r["url"]]["response"]["decision"], r["response"]["decision"])
                                        for r in both)
            print("  moves (label, before -> after):", {f"{k[0]} {k[1]}->{k[2]}": v for k, v in sorted(moves.items())
                                                       if k[1] != k[2]})
    stats_l_args = [str(path)] + runs
    sys.argv = ["stats_l.py"] + stats_l_args
    stats_l.main()


if __name__ == "__main__":
    main()
