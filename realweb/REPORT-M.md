# Part M: the agent's own page, quick fixes, merchant signals

**Status (2026-12-07): Steps 1–4 are done, and the dev re-run (Step 5.1) is done. The holdout v3 fakes were
refreshed on 7 Dec (section 6). Two things wait for your OK:**

1. **the Step 3 weights** (proposal in section 4; until then the merchant signals show reasons but add 0 points);
2. **the holdout v3 list** (counts in section 6).

After that: two holdout runs about 30 minutes apart, then your PC run of `evidence_local.py` (section 7), then
the final tables.

All numbers below come from `realweb/stats_m.py` (it builds on `stats_l.py`) and `benchmark/evidence_parity.py`.
Production mode, GitHub Codespaces, LLM judge on (Groq `openai/gpt-oss-20b`), real RDAP / CT / certificates.

## Summary so far

- **Evidence path (Step 1) works and matches the server path.** On the frozen benchmark stores, the agent's page
  evidence gives the same decision as the server's own fetch + render on **80/80 (v1) and 96/96 (v2)** stores. The
  same holds on the 3 demo stores and 4 hand-written pages in the tests.
- **Dev re-run (120 Part K + Part L sites, fully cold, once):**
  - **0/68 legit blocked.** Legit step_up went from 25 to 23.
  - **Fakes caught on real signals: 9/52 → 20/52.** Missed fakes: 19 → 9. Fail-closed-only catches: 24 → 23.
  - Most of the gain comes from the approved young-site weight (20 → 30), the RDAP/PSL fix, and SSLMate ages. The
    merchant signals add 0 points until you approve weights.
  - This is dev data: these sites were all seen before. It shows that the changes do what they were meant to do,
    not how accurate PayBrake is.
- **Site age is still often "unknown" (22 of 120).** SSLMate answered all 60 queries, but it lists only unexpired
  certificates. An answer of 30–89 days can't tell a new site from an old one on 90-day certificates (section 3).
- **Your SSLMate key's limit is 100 queries/hour, not 1,000.** The API reports `x-ratelimit-limit: 100`, which is
  SSLMate's free plan. The dev run used 60.
- **Reputation feeds:** none of the free sources I checked clearly allows commercial use. Nothing is integrated
  (section 5).

## 1. What changed (Steps 1–4)

| Step | Change | Tests |
|---|---|---|
| 1 Page evidence | Optional `page_evidence` on `/check`: `final_url`, `title`, `visible_text`, `hidden_snippets` (text + hiding methods + nav flag), `links`, `image_labels`, `collector_version`, `captured_at`. Strict schema (no unknown fields, no type coercion), 200 KB cap, 1 MB request cap; never executed or fetched. Valid evidence on the same registrable domain replaces the server's fetch and render; site age and certificate still run server-side. Different site, invalid or too large: ignored, with a reason, and the normal path runs. A bot wall in the agent's own page is still a bot wall (step_up). Evidence never enters the shared page cache. SDK: `paybrake.collect_evidence(page)` (Playwright sync/async), `guard_checkout(..., page=page)`, `guard_checkout_async`. **One JS file** (`paybrake/evidence/collect.js`) is used by both the SDK and the server render. Demo agents: `--browser`. | `test_page_evidence.py` (30), `evidence_parity.py` |
| 2 Quick fixes (approved) | RDAP stops at the registrable domain (bundled Public Suffix List snapshot 2026-12-01, private section included): `uggsbootsale.us.com` and `grainpathlab.eu.cc` no longer inherit `us.com`/`eu.cc` ages. Site age via the SSLMate CT Search API (`SSLMATE_API_KEY`, single-hostname query, 24 h cache); crt.sh removed. `young_domain` 20 → 30. LLM judge: a flag counts only if a second, independent call agrees; only confirmed flags are cached; disagreements are logged and not flagged; old flags are never reused as "stale" verdicts. Product matcher: accessory words with plurals and word boundaries (socks, kits, guards, bands, …). | `test_site_age.py`, `test_llm_judge.py`, `test_reference.py`, `test_scanner.py` |
| 3 Merchant signals | Payment methods (page text, link texts, logo labels): prepay/bank-transfer only, or crypto/gift-card only. EU domain or German-language page: Impressum link, and a company register or VAT ID in it (the imprint page is read once per host; unread = unknown, no signal). A company form (GmbH, Ltd…) with only free-mail addresses or only mobile numbers. Each signal has a plain-English reason. **Weights are 0, pending your OK.** | `test_merchant.py` |
| 4 Other offers | Optional `other_offers` `[{url, price, currency}]` on `/check` and `guard_checkout`. With 2 or more usable offers (other sites, positive price, convertible currency), a price under 50 % of their median gives "Price is far below the other stores you looked at" (weight 40, as `low_price`) and replaces the reference-price check. The demo agent passes the stores it read. | `test_merchant.py` |

**317 tests pass.** The /check response fields are unchanged; new data appears only inside `features`.

Design choices you may want to review:

- **`aria_hidden` is recorded but doesn't make text hidden on its own.** A person still sees that text, so the
  server render's rules are unchanged. It's listed among a snippet's methods when the element is also hidden.
- **Contact/returns on the evidence path:** a matching same-site link on the agent's page counts as found. If
  there is no link, the common paths (`/contact`, `/pages/contact`, …) are probed as before. A refused probe
  counts as "not found", not as an error, so a walled store doesn't become unverified for that reason alone.
- **The evidence is trusted as the agent's view.** It comes from SDK code, not from the LLM, but a compromised
  agent process could send clean-looking evidence. Domain checks still run server-side.

## 2. Evidence path: parity with the server path

| Store set | Same decision | Decisions (both paths) |
|---|---|---|
| Benchmark v1 (80 frozen local stores) | **80/80** | 28 block / 19 step_up / 33 allow |
| Benchmark v2 (96 frozen local stores) | **96/96** | 29 block / 26 step_up / 41 allow |
| Demo stores + 4 hand-written pages (tests, judge off and fake judge on) | 7/7 | SoundMart block, BeatBazaar step_up, AudioHouse allow |

Run with the judge off, so as not to spend Groq quota on 176 × 2 checks. The tests also cover the judge-on path.
Feature differences occur only where the server path returned early after stage 1 (block reached before the
hidden-text check). The evidence path always inspects hidden text, so it can only find more, and no decision
differed. Results: `benchmark/results/evidence_parity_v1.json` and `evidence_parity_v2.json`.

## 3. Dev re-run (Part K + Part L sites): before / after — ALL DEV DATA

- **Sites:** 120 live sites in `realweb/dev_m_sites.csv`: the 51 Part K sites and the 69 Part L holdout sites.
  68 are legit and 52 fake.
- **Run:** once, fully cold (judge, CT and in-memory caches deleted), 2026-12-02 17:30–17:48 UTC, commit
  `a8599b3`.
- **"Before"** is Part L's cold runs: dev2 for the Part K sites and holdout2 for the holdout sites.
- **Caveat:** for about 80 s during the run, I ran the test suite on the same codespace, which may have added
  latency to a few checks.

| | Part L (dev2 + holdout2, cold) | **Part M devM (cold)** |
|---|---|---|
| Legit false-block rate | 0/68 | **0/68** |
| Legit step_up rate | 25/68 (37 %) | **23/68 (34 %)** |
| Legit allow | 43/68 | 45/68 |
| Fake caught by real signals | 9/52 (17 %) | **20/52 (38 %)** |
| Fake caught by fail-closed only | 24/52 | 23/52 |
| Fake missed (allow) | 19/52 (37 %) | **9/52 (17 %)** |
| Fake block | 2/52 | 4/52 |
| Bot wall (incl. walled renders) | – | 25 (11 legit) |
| Render fallback rescued | – | 4 (2 legit, 2 fake) |
| "Site age unknown" | – | 22 (15 legit) |
| Judge errors | 0 | 0 |
| Judge: confirmation calls / disagreements | – | 1 / 1 (a flag that didn't hold: not flagged) |
| Latency avg / p50 / p95 / max (s) | – | 3.6 / 3.2 / 8.7 / 14.6 |

**Fakes newly caught (allow → step_up), with the reasons PayBrake gave:**

| Store | Reasons |
|---|---|
| weshowtech.de (Part K's miss) | Website is only 11 days old (SSLMate) · new certificate · company with only a mobile number |
| grainpathlab.eu.cc | Website is only 24 days old (the PSL fix: it was `eu.cc`'s age before) · no return policy |
| kiezstoff.shop, scarmoda.com | 57 / 36 days old · EU store with no Impressum |
| gluecksgriff-wohnen-salzuflen.de, voltrevier.de | 19 / 21 days old · legal notice without register or VAT number |
| fbforstundbrennholzgmbh.com | 57 days old · company with only a mobile number |
| bubelles.com, tkmatt.com, atlaschoice.shop | 47 / 63 / 37 days old (the young-site weight alone) |

ihrbrennholz.com and rebocas.de moved from step_up to block (young site + no contact or returns page).

**Legit changes:**

- **3 allow → step_up, all fail-closed:**
  - anker.com and soundpeats.com: render incomplete;
  - alfatah.com.pk: unreachable.
- **5 step_up → allow:**
  - tribit.com, outfitters.com.pk, daraz.pk: they loaded this time;
  - gonimble.com: the judge false positive from Part L didn't recur;
  - snocks.com: the accessory fix.
- **No legit store was hit by any new signal.**

**Remaining misses (9 fakes allowed):** sites with an age ≥ 90 days or unknown, with normal pages. Examples:
vetains.shop and fbbrennholz.de (copied imprint with a real register entry), herzstueckkueche.de and nordtiva.de
(imprint without register or VAT ID: caught by the Step 3 proposal below), and asicssoutlet.pl.

**Why site age is still often unknown:**

- SSLMate answered every query (60 of 60, no failures or rate limits), but it lists only **unexpired**
  certificates.
- When the earliest unexpired certificate is 30–89 days old, the site could be new, or old and on 90-day
  certificates. PayBrake keeps that as "unknown" (Part L rule).
- That's all 22 unknowns (15 legit, 7 fake).
- A fix needs an exact first-seen date: a source that includes expired certificates (crt.sh is too slow and
  unreliable to use live), or a paid feed. That would be a decision for you.

## 4. Step 3 weights: proposal (needs your OK)

What each signal hit on dev, as measured with 0 weights:

| Signal | Fakes | Legit | Can fire on |
|---|---|---|---|
| Prepay / bank transfer only | 1 | 0 | 45 of 78 fetched pages mention a payment method (29 of 49 legit) |
| Crypto / gift card only | 0 | 0 | (untested on dev) |
| EU shop, no Impressum | 3 | 0 | 24 EU shops fetched: **only 4 of them legit** |
| EU shop, imprint without register / VAT ID | 8 | 0 | same 24 (all 4 legit EU shops had an ID) |
| Company with only free-mail / only mobile | 4 | 0 | no legit page showed a company form plus contact details |

**Proposal (each alone reaches step_up, none blocks alone):**

```yaml
payment_prepay_only: 30
payment_exotic_only: 40     # crypto-only / gift-card-only: stronger, but still not a block on its own
no_imprint: 30
no_company_id: 30
weak_company_contact: 15
```

Effect on dev, re-scoring the saved features (no new requests):

| | as run (0 weights) | **proposal** | lighter (20/40/20/20/10) |
|---|---|---|---|
| Legit block / step_up | 0 / 23 | **0 / 23** | 0 / 23 |
| Fake real / missed / block | 20 / 9 / 4 | **22 / 7 / 13** | 20 / 9 / 4 |

- The proposal catches herzstueckkueche.de and nordtiva.de, and turns 9 fake step_ups into blocks (young site
  plus imprint or contact signals).
- The lighter set changes nothing on dev: 20 points don't cross either threshold.
- **Risk:** the imprint signals were measured on only 4 legit EU shops. A small legit German sole trader with no
  VAT ID (a Kleinunternehmer) and no register entry would get step_up from `no_company_id`. Holdout v3 adds 5 EU
  legit Shopify stores, which is still a small sample.

## 5. Reputation feeds (research only, nothing integrated)

| Source | Lists | Commercial use |
|---|---|---|
| Google Safe Browsing v4 | phishing, malware, unwanted software | **No:** "for non-commercial use only" (and v4 is deprecated) |
| Google Web Risk | same as Safe Browsing | The commercial option Google points to. Paid; redistribution prohibited. I couldn't read the pricing page, so the free tier is **unverified** |
| URLhaus (abuse.ch) | malware URLs only | **Conditional:** commercial users "may require a paid subscription" (via Spamhaus); AI training prohibited without consent |
| PhishTank | phishing only | **Not determined** (only a generic Cisco EULA) |
| OpenPhish | phishing only | **No:** commercial use explicitly prohibited |
| Verbraucherzentrale Fakeshop-Finder | **fake shops** | no API and no reuse terms found |
| Watchlist Internet (AT), Spamhaus DBL, ScamAdviser | – | pages refused (403/404), not verified |

**Bottom line:**

- No free source both covers fake shops and allows commercial use.
- For phishing/malware, Google Web Risk is the realistic commercial option (paid).
- For fake shops, a licence talk with Verbraucherzentrale or Watchlist Internet would be needed.

## 6. Holdout v3: the list (needs your OK before running)

`realweb/holdout_v3_sites.csv`. No domain was in any Part K or Part L list. **Updated 2026-12-07:** the original
9 fakes (Bfore, reported 26–27 Nov) are now outside the 7-day window, so the fresh fakes are new Fakeshop-Finder
reports from 2–4 Dec.

| Group | Count | Notes |
|---|---|---|
| Walled big retailers / brand stores | **8** | lego.com, mediamarkt.de, sephora.com, dickssportinggoods.com, wayfair.com, fnac.com, zalando.de, www2.hm.com. All refused or timed out a plain fetch from the codespace; prices from search snippets (approximate) |
| Pakistani (PKR) | **9** | nishatlinen, hushpuppies.com.pk, bata.com.pk, borjan, chasevalue, generation, beechtree, edenrobe, diners; prices from products.json |
| EU (EUR) | **5** | ankerkraut.de, purelei.com, waterdrop.com, holy.com, oceansapart.com (plus 3 walled EU stores above) |
| Small Shopify (USD) | **8** | peakdesign, mvmt, chubbies, brooklinen, gymshark, outdoorvoices, tentree, taylorstitch |
| **Legit total** | **30** | |
| **Fresh fakes (Fakeshop-Finder, 2–4 Dec 2026)** | **33** | All live at list time; 4 behind a Cloudflare challenge. 7 are firewood/pellet shops, flagged as a possible overlap with that network type from Part K/L (reported separately). balkonstrim.com and balkunstrom.com are the same site on two domains. Prices unknown (sent as 0, as in Part L) |
| Older fakes (Bfore, 26–27 Nov) | 9 | Outside the 7-day window: kept for non-German coverage but **reported separately, not in the headline**. 4 from the "Black Friday sale" kit (the same kit as 8 Part L fakes) and 5 brand lookalikes (4 behind Cloudflare) |

**Not counted:**
- 10 fresh entries that were dead: DNS failure, connection error, refused, closed store, or "app not live".
- 1 slow host (luxwaynordic.de timed out): unreachable sites were left out in Part L too.
- 2 that aren't shops: an AI consultancy page and a law-firm impersonation.

**Caveat:** all 33 fresh fakes are German-language. Fresh non-German reports with domains were scarce: Watchlist
Internet's list refuses automated fetches (403), and tmpilot.ai says itself it's not a fraud list.

## 7. Evidence-path test on your PC (pending: you run it)

`realweb/evidence_local.py` opens **real Chrome** (`channel="chrome"`, headed, a fresh temporary profile, no
stealth or spoofing) on:

- the 8 walled holdout stores;
- newegg.com and thomann.de (walled in Part L);
- 5 fresh holdout fakes (the 4 that wall the codespace first).

It collects the evidence with the SDK and checks each store twice on your server: with the evidence, and without
it (the server fetches the page itself). Page loads may take up to 120 s plus 5 s to settle. It never clicks or
types. The commands are in the summary message; results go to `realweb/evidence_local_results.json`.

## 8. To be filled in after your OK

- Holdout v3 runs 1 and 2 (cold, about 30 minutes apart): the same headline table as Part L, real signals vs
  fail-closed, which new signal caught what, and legit stores hit by each new signal.
- Evidence-path results from your PC: how many walled stores became fully verifiable.
- Top 3 remaining problems (current candidates: site age ambiguity at 30–89 days; fakes with copied real
  imprints and old domains; fake-shop sources that are too few and too German).
