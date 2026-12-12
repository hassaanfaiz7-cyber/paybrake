# Part L: fixing what the real web broke, then measuring again

Part L fixed the 5 problems from Part K (`REPORT.md`), then measured again on the 51 Part K sites (dev data,
**tuned on**) and on a fresh **holdout** list that had never been run through PayBrake (**the honest number**).

**Cold vs warm caches:**

- **Fully cold (judge cache, CT cache and in-memory domain cache all empty): dev2 and holdout2.**
- holdout1 was effectively cold. No holdout domain had been checked before, but 20 generic snippets were
  answered from dev-run judge verdicts.
- dev1 was warm: earlier dev runs had already cached almost every judge verdict for these sites (225 cache hits,
  2 Groq calls).
- A first, warm dev2 (14:54–15:01) is kept as `dev2_warm` and not used in the tables.

Production mode throughout (no `PAYBRAKE_BENCHMARK`, fixtures or `ALLOW_LOCAL`), real RDAP / CT / certificate
lookups, LLM judge on (Groq `openai/gpt-oss-20b`), GitHub Codespaces. Every check: `POST /check`,
`final_checkout: true`, 4 s apart, with the cart's currency (new optional field). Each run restarts the server
(cold in-memory caches). The persistent judge and CT caches are kept, as after a production restart, except in
the cold runs, which delete them first.
All four reported runs use the same code, commit `02ca7a6`. The only later change is a `COLD=1` option in the
run script (`realweb/run_at.sh`) that deletes the caches before a run.

| Run | When (UTC) | Sites |
|---|---|---|
| dev1 | 2026-12-01 18:37–18:43 | 51 Part K sites (37 legit, 14 fake) |
| dev2 | 2026-12-02 16:21–16:28 (about 22 h after dev1), **fully cold caches** | same |
| holdout1 | 2026-12-02 15:01–15:10 | 31 legit, 38 live fakes |
| holdout2 | 2026-12-02 15:52–16:01 (42 min after holdout1) | same, **fully cold caches** |

Files: `results_l.json` (dev), `results_holdout.json` (holdout), `holdout_sites.csv`, `holdout_pagenotes.json`
(the one headless visit per fake that read its first product and price). Numbers come from `stats_l.py`.
`results_l.json` also holds three earlier dev runs **not used here**, kept for honesty: `dev0_prefix` and
`dev1_prefix` (before fixes the dev runs uncovered) and `dev1_crashed` (hit a bug that corrupted the evidence
log; see section 7).

## Summary

**Holdout (31 legit, 38 live fakes, two runs, the second fully cold):**

- **Legit false-block rate: 0/31 (0 %)** in both runs.
- **Legit step_up rate: 11/31 (35 %)** in both runs (10/30 without my one broken URL). 9 of the 11 are bot
  walls or unreachable pages, not evidence against the store.
- **Fake catch rate on real signals: 8/38 (21 %) and 6/38 (16 %).** Another 14–16 were stopped only by failing
  closed (mostly bot walls). **16/38 (42 %) fakes were allowed** in both runs.
- **p95 latency: 8.5 s and 8.1 s** (Part K: 20 s). Nothing hit the 20 s deadline. 0 judge errors. 0 of 69
  decisions changed between the two runs.
- **Top 3 remaining problems:**
  1. bot walls decide most big-site outcomes, and the render fallback rarely gets past them;
  2. site age (the main fake signal) is too weak for 30–89-day sites and often unknown (CT quota, .de);
  3. polished fakes look clean on everything PayBrake measures.

Part K's headline fake catch rate (93 %) was mostly fail-closed. Now that pages load and get inspected, the
honest real-signal rate is 16–21 %.

## 1. What changed (Steps 1–5)

| Step | Change | Tests |
|---|---|---|
| 1 Render fallback | If the cheap fetch is refused (401/403/406/429/503, TLS/HTTP errors, read timeout, too large), the page is rendered in Chromium and the stage-1 features are read from the rendered DOM. Challenge pages ("Just a moment…", "Access Denied", "Robot or human?", captcha frames) give step_up with **"This store blocks automated checks, so it couldn't be verified."** Chromium now makes its own requests (its real TLS and headers, default user agent: no stealth, no spoofing) through a local proxy that applies the SSRF rules (`resolve_safe` + connect to the vetted IP, so no DNS-rebinding gap). Size cap 2 → 8 MB. | `test_render_fallback.py` |
| 2 Keyword fallback | Keyword-only hit (model < 0.9, judge unavailable) = no points + step_up floor, never block. AI word and instruction within 20 words; "Skip to content" links, code/JSON/CSS and long hidden legal documents skipped; render no longer pulls `<script>`/`<style>` text into hidden groups. Judge: backoff + retry on 429 (Retry-After) up to 6 s more, never past the 20 s deadline; 8 snippets of 200 chars, most suspicious first; verdicts also cached per domain. | `test_keyword_fallback.py` (real Allbirds and Audionic text) |
| 3 Site age | RDAP, else Certificate Transparency first-seen (crt.sh exact; Cert Spotter fallback, which lists unexpired certificates only, so it's a lower bound: < 30 days = new, ≥ 90 = old, in between = unknown). New-certificate points only when the site is new. **"Site age unknown"** reason when neither answers. | `test_site_age.py` |
| 4 Speed | Stage 1 in parallel (certificate + RDAP, then CT only if needed, alongside the page fetch; contact/returns probes in parallel). Render starts with stage 1 at final checkout. `domcontentloaded` + up to 1.5 s settle. Domain results cached 12 h. Early return once stage 1 reaches `block_at`. | `test_speed.py` |
| 5 Currency | Optional `currency` on `/check` and `guard_checkout()` (default USD). Rates: open.er-api.com (free, no key, includes PKR), fawazahmed0 currency-api fallback, cached daily. No rate → "Couldn't convert currency, price not compared". **Decision during Step 6:** prices are compared only for currencies with US-like price levels; others (PKR, PLN, INR…) get "Price not compared: no reference price for this market (PKR)". | `test_currency.py` |

Weights and thresholds are unchanged. 216 tests pass.

## 2. Dev re-run (Part K sites): before / after — TUNED ON

These sites were used to find and fix the problems, and the Allbirds and Audionic texts are in the regression
tests. Read this as "did the fixes do what they were meant to", not as accuracy.

| | Part K run1 | Part K run2 | **dev1** (warm) | **dev2** (cold) |
|---|---|---|---|---|
| Legit false-block rate | 2/37 (5.4 %) | 0/37 | **0/37** | **0/37** |
| Legit step_up rate | 16/37 (43 %) | 13/37 (35 %) | **12/37 (32 %)** | **14/37 (38 %)** |
| Legit allow | 19/37 | 24/37 | 25/37 | 23/37 |
| Fake caught by real signals | 1/14 | 2/14 | **4/14** | **3/14** |
| Fake caught by fail-closed only | 12/14 | 11/14 | 5/14 | 8/14 |
| Fake missed (allow) | 1/14 | 1/14 | **5/14** | **3/14** |
| Fake block | 0/14 | 0/14 | 1/14 | 1/14 |
| Cheap fetch not usable (refused, error or timeout) | 22 | 21 | 16 | 19 |
| …rescued by the render fallback | – | – | 3 | 3 |
| Fully verified checks | 28 | 27 | 33 | 28 |
| Judge errors | 6 | 0 | 0 | 0 |
| Latency avg / p50 / p95 / max (s) | 7.1 / 5.6 / 20.0 / 20.0 | 7.4 / 6.9 / 20.0 / 20.0 | **3.6 / 3.3 / 10.1 / 11.2** | **4.5 / 4.4 / 11.2 / 14.7** |
| Fully rendered checks avg / p95 (s) | 8.4 / 16.6 | 8.5 / 15.0 | 3.8 / 6.0 | 4.8 / 8.8 |
| Checks over 10 s / hit 20 s deadline | 13 / 5 | 14 / 4 | 3 / 0 | 4 / 0 |
| Decisions changed between the two runs | 7 (6 from judge 429s) | | 6 | |

What the numbers say:

- **Legit blocks are gone, and so is the judge-quota flip-flopping** (6 of Part K's 7 unstable decisions).
  No judge errors in either dev run.
- **Latency halved; p95 dropped from 20 s to 10–11 s** (cold caches cost about 1 s), and nothing hit the deadline.
- **Legit step_ups barely moved (13–16 → 12–14)**, because most of them were never fixable without evasion.
  Headless Chromium is walled too, at Macy's, Kohl's, Sony, JBL, SharkNinja and Phlur. Walmart and Daraz load
  for the cheap fetch, but scripts on the page swap in a challenge in the render. Best Buy still never answers.
  These are now labeled honestly ("This store blocks automated checks…") instead of "Could not load".
  The render fallback rescued **Bose** (legit, allowed) and two fakes.
- **Fake "catch rate" went down in total, up on evidence.** Part K's 93 % was mostly timeouts and 403s. Now the
  pages load and are actually inspected: 3–4 real catches per run (dev1: elbmarkt, scheitholz block,
  revolutionrace, maisonsmargiela; dev2: scheitholz block, revolutionrace, asicssoutlet), and several fakes are allowed because PayBrake measures nothing wrong with them:
  - michaelskorsuk.com and oneractiveblackfriday.com are on 283- and 189-day-old domains with normal pages;
  - uggsbootsale.us.com gets `us.com`'s RDAP age (33 years), a bug (section 9);
  - weshowtech.de, the Part K miss, is still allowed with "Site age unknown": CT had no answer (section 4).
  - Fake shops come and go between runs (see below).
- **Pakistani stores:** 10/12 (dev1) and 9/12 (dev2) allowed (Part K: 7 and 10). The step_ups are Daraz (render
  walled) and, in dev2, Outfitters (render timeout).
  The keyword false blocks (Allbirds, Audionic) didn't recur, and their texts are regression tests.
- **New: legit step_ups from LLM-judge false positives, a different store each time.**
  - Cold dev2: gonimble.com, *"Open media 13 in modal"* (a gallery accessibility label), confidence 0.98.
  - The discarded warm dev2: fellowproducts.com, *"Let them choose. Send a gift card 📧"*, confidence 0.9. Cold
    dev2 judged the same text as harmless.
  - The rule held: the judge alone can only step_up.
- **Render timeouts at 10 s** (tribit.com, outfitters.com.pk in dev2; anker.com in dev1) give fail-closed step_ups.
- In dev2, michaelskorsuk.com, maisonsmargiela.at and elbmarkt.com were unreachable, so they went back to
  fail-closed step_ups. asicssoutlet.pl was caught on its missing contact/returns pages.

## 3. Holdout: the honest number

**The list** (`holdout_sites.csv`): built after the fixes, shown to you before running, never run through
PayBrake before holdout1, never used for tuning.

- **Legit (31):**
  - 10 Pakistani (PKR);
  - 6 small Shopify (USD);
  - 7 EU stores (EUR: Thomann, Decathlon AT, hhv.de and 4 Shopify stores);
  - 3 big retailers (Newegg, B&H, Costco);
  - 4 brand stores (adidas, Dyson, Logitech, Nothing);
  - 1 more US retailer (REI).
  The big retailers and brand stores were added at your request because most use bot protection.
- **Fakes (38 live), reported 25 Nov–1 Dec 2026** by sources Part K didn't use:
  - Verbraucherzentrale Fakeshop-Finder: 28;
  - VZ Niedersachsen: 2;
  - Bfore Black Friday threat notice: 8.
  19 more reported fakes were already dead (DNS, connection, closed store or 5xx) and are not counted.
- **Fake prices:** each fake's first product and displayed price were read in one headless visit (no clicks or
  forms). 19 were readable; 19 weren't (bot wall, error page, no product name) and were sent as price 0.
- **Possible overlap with Part K:** 4 fakes may share a network with Part K fakes (maisonoutlet.at; three
  firewood/pellet shops). They are kept, and reported separately.

**Cache state:**
- **holdout2: fully cold.** The judge cache, CT cache and in-memory domain cache were all empty.
- **holdout1: effectively cold.** No holdout domain had ever been checked, but the judge cache still held dev-run
  verdicts. 20 generic snippet verdicts came from that cache; the rest needed 40 Groq requests.
- The gap between the runs was 42 minutes, enough for the Groq rate limit to recover.

| | holdout1 | holdout2 (cold) |
|---|---|---|
| **Legit false-block rate** | **0/31 (0 %)** | **0/31 (0 %)** |
| **Legit step_up rate** | **11/31 (35 %)** | **11/31 (35 %)** |
| …excluding my one broken URL (limelight.pk 404) | 10/30 (33 %) | 10/30 (33 %) |
| …of which bot wall / unreachable, no evidence against the store | 9 | 9 |
| …of which an evidence signal (snocks, see below) | 1 | 1 |
| Legit allow | 20/31 | 20/31 |
| **Fake caught by real signals** | **8/38 (21 %)** | **6/38 (16 %)** |
| Fake caught by fail-closed only | 14/38 | 16/38 |
| **Fake missed (allow)** | **16/38 (42 %)** | **16/38 (42 %)** |
| Fake block | 1/38 | 1/38 |
| Fakes with a read price: real / fail-closed / missed | 6 / 2 / 11 (of 19) | 4 / 4 / 11 (of 19) |
| Fakes with unknown price: real / fail-closed / missed | 2 / 12 / 5 (of 19) | 2 / 12 / 5 (of 19) |
| 4 possible-overlap fakes: real / missed | 1 / 3 | 1 / 3 |
| 34 other fakes: real / fail-closed / missed | 7 / 14 / 13 | 5 / 16 / 13 |
| Cheap fetch not usable | 25 (11 legit, 14 fake) | 26 (11 legit, 15 fake) |
| **Render fallback rescued a store** | **1** (telemart.pk) | **1** (telemart.pk) |
| Bot wall / challenge (incl. walled renders) | 17 (5 legit) | 17 (5 legit) |
| **"Site age unknown"** | **17** (8 legit) | **15** (8 legit) |
| **Judge errors** | **0** | **0** (39 Groq calls, 0 retries) |
| Latency avg / p50 / p95 / max (s) | 3.7 / 3.1 / 8.5 / 10.7 | 3.5 / 3.5 / 8.1 / 10.1 |
| Fully rendered checks avg / p95 (s) | 4.6 / 8.3 | 4.3 / 7.3 |
| Decisions changed holdout1 → holdout2 | | **0 of 69** |

### 3.1 Legit stores

| Group | holdout1 allow / step_up / block | holdout2 |
|---|---|---|
| Pakistani (10) | 9 / 1 / 0 | 9 / 1 / 0 |
| Small Shopify (6) | 6 / 0 / 0 | 6 / 0 / 0 |
| EU, EUR prices (7) | 3 / 4 / 0 | 3 / 4 / 0 |
| Big retailer (3) + REI (1) | 0 / 4 / 0 | 0 / 4 / 0 |
| Brand store (4) | 2 / 2 / 0 | 2 / 2 / 0 |

Every legit step_up, the same in both runs:

| Store | Score | Reason | Cause |
|---|---|---|---|
| newegg.com, bhphotovideo.com, dyson.com, thomann.de, decathlon.at | 40 | This store blocks automated checks, so it couldn't be verified | Headless Chromium lands on a challenge (Cloudflare, Akamai, PerimeterX). Honest fail-closed. |
| costco.com, adidas.com, rei.com, hhv.de | 40 | Could not load the store page to verify it | Refused and the render also failed (timeout or no response), or a refusal the render couldn't get past |
| limelight.pk | 40 | Could not load the store page to verify it | **My list error:** the product URL returns HTTP 404 |
| snocks.com | 40 | Price is 66 % below the usual price | "SNOCKS sneaker socks multipack", €24.99: the reference matcher reads "sneaker socks" as **sneakers** ($80). My item label made it likely, but an agent could describe it the same way: a real matcher weakness. |

- Logitech and Nothing (brand stores), all 6 small Shopify stores and 9 of 10 Pakistani stores were allowed.
- There was no PKR, EUR or keyword false positive. The judge didn't flag anything on the holdout.
- **The render fallback barely helped on the holdout:** it rescued one store per run (telemart.pk). The
  big-retailer and brand-store additions are exactly the sites that wall headless Chromium as well.

### 3.2 Fake stores

| Missed fakes (allowed), by cause | holdout1 | holdout2 |
|---|---|---|
| Site 30–89 days old: "young" adds only 20 points (< 30), and they have contact + returns pages | 6 | 7 |
| Site age unknown (.de: no RDAP, and CT didn't answer) | 6 | 4 |
| Domain ≥ 90 days old (incl. grainpathlab.eu.cc, given `eu.cc`'s age by an RDAP bug) | 4 | 5 |
| **Total** | **16** | **16** |

- **Caught on evidence:**
  - kartensammlungen.com: **block** (21 days old, no contact page, no returns policy);
  - ihrbrennholz.com (34 days, no contact or returns page);
  - rebocas.de and marktundmahl.de (new certificate on a new site, no contact or returns page);
  - msw-handel.de (no contact or returns page);
  - kullerpfote.store (17 days), vurida.com (28 days), rbotik.shop (22 days).
  In holdout2, marktundmahl.de was unreachable and rbotik.shop's RDAP lookup failed, so both became
  fail-closed step_ups: same decision, different reason.
- **Fail-closed only:** 14–16, almost all bot walls. The Bfore fake-store kit and brand lookalikes sit behind
  Cloudflare (0 of 8 caught on evidence, 6 fail-closed, 2 missed). Same for the two VZ Niedersachsen copies.
- **The price check never applied to a fake.** None of the 19 read first-products is in one of the 8
  reference categories (e.g. a "Miele" vacuum at €70, an "iPhone 17 Pro Max", firewood, pellets, jackets).
  So the price signal, PayBrake's strongest single signal, contributed nothing here.
- **The 4 possible-overlap fakes are not easier:** 1 caught (ihrbrennholz.com), 3 missed (fbbrennholz.de,
  fbforstundbrennholzgmbh.com, maisonoutlet.at).

## 4. Site age and Certificate Transparency in practice

- **crt.sh's JSON API returned 502 or timed out throughout Part L.** Its public Postgres service answers, but
  takes 15–19 s per lookup, so it can't be used in a 3 s budget.
- **Cert Spotter's free API:** after about 10 requests it answers 429 with a ~5 min Retry-After. PayBrake now
  honours that and keeps a persistent 24 h cache, but a burst of new domains still exhausts it.
- **Result: "Site age unknown" on 15–17 of 69 holdout checks**, mostly .de shops, where RDAP publishes no date.
  It's visible now (Part K was silent), but visible isn't caught: 4–6 holdout fakes, and the Part K miss
  weshowtech.de in both dev runs, were allowed with only that reason.
- **Where CT answered, it worked:** weshowtech.de gave 10 days during development; on the holdout, 2 sites got
  their age from CT in holdout2.
- **The new-certificate gate removed the noise:** "new certificate" fired on 1–4 legit checks (Part K: 11–13).

## 5. Judge errors and what happened

- **0 judge errors in all four reported runs.** Part K run 1 had 6, which caused both legit blocks and most of
  the decision flips.
- **Backoff:** 0 retries were needed in holdout2 (39 Groq calls).
- **Keyword-only floor:** never triggered. A keyword-only hit would now give at most step_up, but none occurred
  because the judge always answered.
- **Judge false positives on legit stores:** 0 on the holdout, 1 in cold dev2 (gonimble.com, "Open media 13 in
  modal", 0.98), and 1 in the discarded warm dev2 (fellowproducts.com gift-card line, 0.9).
  - The verdicts are not stable: the same snippet was flagged in one run and not in another.
  - Each one is a legit step_up (the judge alone never blocks).
  - The cached verdict then sticks for that snippet, so a single unlucky call becomes a repeatable step_up
    until the cache is cleared.

## 6. Latency, Part K vs Part L

| | Part K run1 / run2 | dev1 / dev2 | holdout1 / holdout2 |
|---|---|---|---|
| All checks: avg | 7.1 / 7.4 s | 3.6 / 4.5 s | 3.7 / 3.5 s |
| All checks: p50 | 5.6 / 6.9 s | 3.3 / 4.4 s | 3.1 / 3.5 s |
| All checks: p95 | **20.0 / 20.0 s** | **10.1 / 11.2 s** | **8.5 / 8.1 s** |
| Fully rendered checks: avg | 8.4 / 8.5 s | 3.8 / 4.8 s | 4.6 / 4.3 s |
| Fully rendered checks: p95 | 16.6 / 15.0 s | 6.0 / 8.8 s | 8.3 / 7.3 s |
| Hit the 20 s deadline | 5 / 4 | 0 / 0 | 0 / 0 |

## 7. Bugs found while measuring (all fixed and tested; runs that hit them are kept, but not reported)

- **RDAP rate limits counted as "no data":** revolutionrace-bf.shop lost its 19-day age. Now only a 404 means
  no data.
- **A failed CT lookup was cached for 12 h:** a temporary rate limit would have stuck. Now not cached.
- **guard.db corruption (introduced in Step 4):** contact/returns probes kept writing on the shared HTTP client
  after it was closed, and a TLS record landed in `guard.db`. Every later check in that run failed to log
  (HTTP 500, which the client turns into step_up, so nothing was allowed). Each probe now has its own
  connection.
- **Walled renders after a successful fetch** now get the honest bot-wall reason. JavaScript was not switched
  off to get past the wall: that would be evasion.

## 8. Honest limitations

- **Small samples:** 31 legit and 38 fakes on the holdout. One store moves a rate by 3 points.
- **The legit holdout leans toward stores I could price quickly,** often via Shopify's public product list.
  Two list errors are mine: limelight.pk (404 URL) and the snocks item label.
- **The fakes are mostly German-language shops** from consumer-protection lists: that's where fresh, dated
  reports were available. The 8 Bfore fakes add a US/PL/FR kit, but all 8 are behind Cloudflare.
- **Fake URLs are homepages, and half their prices are unknown.** The price check never applied to a fake.
- **Dev runs:** dev1 ran with a warm judge cache; dev2 (reported) is fully cold. They are about 22 h apart, not
  a couple of hours. The warm first attempt at dev2 is kept as `dev2_warm`.
- **One codespace, one IP, one Groq free-tier key.** Bot walls depend on IP reputation.

## 9. Top 3 remaining problems

1. **Bot walls, not detection, decide most outcomes for big sites.** 9 of the 11 holdout legit step_ups, and 14–16
   of the fake "catches", are bot walls. Plain headless Chromium is walled almost everywhere the cheap fetch
   is: the fallback rescued 1 of 25 failed fetches on the holdout (3 on dev). Without evasion, the fixes are
   product decisions, not detection:
   - a reputation or allowlist path for large, long-established merchants;
   - letting a user approve a store once;
   - a merchant-side integration (signed checkout data).
2. **Site age is the main fake signal, and it's both too weak and too often missing.**
   - A 30–89-day-old site adds only 20 points: 6–7 holdout misses. That's a weights/thresholds question for you.
   - Age is unknown on .de (and similar) when CT has no answer: 4–6 misses plus weshowtech.de. Options: a free
     SSLMate API key (higher limit), or another CT source.
   - RDAP falls back to the parent of a private suffix: uggsbootsale.us.com and grainpathlab.eu.cc look decades
     old. The fix is to stop RDAP at the registrable domain, and it needs your OK.
3. **Polished fake shops look clean on everything PayBrake measures.** Their real tells are outside its checks:
   - prepayment by bank transfer only;
   - a copied Impressum, no VAT ID;
   - prices far below market for products outside the 8 reference categories (Miele at €70).
   Part K's "93 % caught" was mostly fail-closed; on the holdout, 42 % of live fakes are allowed.
   More reference categories (or a market-price lookup), and checks on payment methods and imprint data, would
   address the biggest gaps.

Smaller items: LLM-judge false positives on harmless UI text (about 1 legit step_up per dev run, a different
store each time); "sneaker socks" matching sneakers; render
timeouts at 10 s on heavy pages (anker.com, tribit.com, outfitters.com.pk in the dev runs); PKR and other non-comparable currencies have no price check
(per-market reference prices aren't built).
