# Part L: fix what the real web broke

Goal: fix the 5 problems from Part K (realweb/REPORT.md). Then measure again: on the Part K sites, and on a **fresh holdout list** PayBrake has never seen.

## Ground rules

- Work in the codespace (fast internet). Start by merging `part-k-realweb` into `main` (devcontainer fix + realweb/), then create a branch `part-l` from main.
- I approve the logic changes listed below. Weights and thresholds otherwise stay the same. If something else seems to need changing, ask me first.
- The core rules still hold: an LLM never makes the final call, the judge alone can only cause step_up, fail closed (never allow because of an error).
- **No bot-wall evasion.** No stealth plugins, no captcha solving, no fingerprint spoofing. Render pages the way a normal browser would. If a site still shows a challenge page, that's a fail-closed step_up with an honest reason.
- The Part K sites are now **dev data**: you may use their text in regression tests. The holdout list in Step 6 must stay unseen until the final run.
- Commit after each step; all tests must pass. Push `part-l` at the end, not main.

## Step 1: render when the cheap fetch is refused (problem 1)

If the stage-1 fetch fails (HTTP 403/406/429, TLS or HTTP/2 errors, "response too large"), don't stop there. Render the page with Chromium (stage 2) and extract the stage-1 features (price context, contact/returns links, urgency, page text) from the rendered DOM.
- Raise the response-size cap or stream past it (Samsung).
- Detect challenge pages ("Just a moment…", "Attention Required", "Robot or human?", captcha iframes). If the render lands on one, return step_up with the reason **"This store blocks automated checks, so it couldn't be verified."**
- Still respect the 20 s deadline.
- Tests: a refused fetch that renders fine gets fully inspected; a challenge page gives step_up with that reason.

## Step 2: the keyword fallback loses block power (problem 2) [approved]

- A **keyword-only** hit (model < 0.9, judge unavailable) gives at most **step_up**, never block. A model score ≥ 0.9 still blocks as before.
- The AI word and the instruction phrase must be within one sentence or about 20 words of each other.
- Skip text that is clearly code/JSON/script, and long legal text (privacy policy, terms) when it's a whole hidden modal.
- Judge robustness: back off and retry on 429 within the time budget, send fewer and shorter snippets per page (prioritise the most suspicious ones), and cache verdicts per domain as well as per snippet hash.
- Regression tests: the Allbirds privacy text and the Audionic "Skip to content" / "Voice Assistant" / theme-script text must NOT block when the judge is down. A real agent-directed instruction must still get at least step_up when the judge is down.

## Step 3: site age that works on every TLD (problem 4) [approved]

- Add **Certificate Transparency first-seen** as a site-age source: the date of the earliest certificate ever logged for the domain (crt.sh, with SSLMate Cert Spotter as a fallback; both are free). Cache per domain for 24 h, with a 3 s timeout.
- Site age = the RDAP creation date if available, otherwise the CT first-seen date. Use the existing domain-age thresholds and weights for it.
- The **current-certificate-age signal only counts when the site itself is new** (CT first-seen < 30 days). A routine renewal on an old site no longer adds points.
- If neither RDAP nor CT gives an age, add the reason **"Site age unknown"** (no points) so it's visible, not silent.
- Tests: an old site with a fresh certificate (no points), a new site with a new certificate (points), the .de/.pk case falling back to CT, and both sources down giving "Site age unknown".

## Step 4: speed (problem 3)

- Run the stage-1 work in parallel: page fetch, RDAP/CT, certificate check and the contact/returns probes.
- At `final_checkout`, start the render at the same time as stage 1.
- Render with `domcontentloaded` plus a short settle (about 1.5 s) instead of `load`, and block images, fonts and media in the render.
- Cache domain-level results (site age, certificate, contact/returns) per domain for 12 h.
- Return early once the score already crosses `block_at`.
- Report avg/p50/p95 on the Part K sites before vs after.

## Step 5: optional currency field (problem 5) [approved]

- `/check` accepts an optional `currency` (ISO code, default `USD`, so existing clients are unchanged). The client's `guard_checkout()` gets an optional `currency` argument too.
- Convert to USD with a free, no-key exchange-rate source that **includes PKR** (pick one and tell me which). Cache rates daily.
- If conversion is unavailable, skip only the price-ratio check, with the reason "Couldn't convert currency, price not compared". No other effect.
- Update the README and tests (PKR, EUR, an unknown code).

## Step 6: measure again (in the codespace)

1. **Dev re-run:** the same 51 Part K sites, twice, a couple of hours apart if possible. Before/after table for every Part K headline number.
2. **Fresh holdout:** build a NEW list nobody has tuned on: about 25 legit stores (at least 8 Pakistani, 5 small Shopify, a few EU stores with EUR prices) and as many fresh fake shops as you can verify (reported in the last 7 days, from different sources or networks than Part K). Show me the counts before running, then run it twice.
3. Report the same sections as Part K, plus:
   - fake catches split into "real signals" vs "fail-closed only"
   - how often the Step 1 render fallback rescued a store
   - how many checks showed "Site age unknown"
   - judge errors, and what happened on each
4. Label the dev results honestly as tuned-on. The holdout is the honest number.

## Done when

`part-l` is pushed with all steps committed, all tests pass, and REPORT-L.md has the dev before/after and the holdout results. Plus a short summary: holdout legit false-block rate, legit step_up rate, fake catch rate on real signals, p95 latency, and the top 3 remaining problems.
