# Part M: the agent's own page, quick fixes, merchant signals

**Status (2026-12-07):**
- **Done:** Steps 1–4, the dev re-run, and both holdout v3 runs (cold, 36 minutes apart).
- **Done (2026-12-12):** the PC evidence test (section 9), the bot-wall fix, and the fail-closed fix (section 8.4).

Numbers come from `realweb/stats_m.py` (it builds on `stats_l.py`) and `benchmark/evidence_parity.py`. Every run:
production mode, GitHub Codespaces, LLM judge on (Groq `openai/gpt-oss-20b`), real RDAP / CT / certificates.

## Summary

**Holdout v3 (30 legit; 41 fresh fakes reported 2–4 Dec; two cold runs, identical headline numbers):**

- **Legit false-block rate: 0/30** in both runs.
- **Legit step_up: 11/30 (37 %).** 9 of them are fail-closed (8 walled big stores, 1 unreachable); 2 come from
  older evidence signals (holy.com, mvmt.com). **No legit decision was caused by a new Part M signal.**
- **Fresh fakes:**
  - **caught on real signals: 29/41 (71 %)**;
  - fail-closed only: 5/41;
  - **missed: 7/41 (17 %)**;
  - blocked: 13/41.
  - Part L's holdout was 16–21 % caught on real signals and 42 % missed, but on a different, older fake set
    (section 8.1).
- **Site age is still the workhorse.** Many fresh fakes were 0–10 days old.
  - The young-site change (20 → 30) added 3 catches.
  - The merchant signals added **1 catch** (zalurexen.com) and turned **7 step_ups into blocks**. They hit
    **0 legit decisions** (one legit store got 15 points from a bug, fixed after the runs).
- **Non-German fakes (8, CERT Polska):** 7/8 caught (6 on real signals + 1 fail-closed in run 1; 7 real in run 2),
  **all by site age**. No merchant signal fired on them, so the imprint signals' advantage is German-only.
- **Firewood/pellet shops (7, possibly the same network as Part K/L fakes):** 5 caught on real signals, 1
  fail-closed, 1 missed, 4 blocked. They are reported separately.
- **Stability:** 2 of 80 decisions changed between the runs, both older Bfore fakes. That traces to an RDAP rate
  limit, and a fail-closed gap I propose to fix (section 8.4).
- **Latency:** p95 10.1 s and 7.9 s; 0 timeouts; 0 judge errors.
- **Evidence path:** same decisions as the server path on all 80 (v1) and 96 (v2) frozen benchmark stores. On real
  walled stores it still needs your PC run (section 9).
- **Your SSLMate key's limit is 100 queries/hour, not 1,000.** That's SSLMate's free plan.
- **Reputation feeds:** none of the free sources checked allows commercial use and covers fake shops. Nothing is
  integrated (section 5).

**Top 3 remaining problems** (section 10):
1. walled big stores still all step_up on the server path, and the evidence path is the fix, not yet measured on
   real Chrome;
2. site age carries most catches but is often unknown (30–89-day CT ambiguity, RDAP rate limits), so fakes on
   older or unknown-age domains with clean pages get through;
3. the fake data is German-heavy, and the imprint rules have been checked on only 6 legit EU shops.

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
  `e6bee61`.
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

## 4. Step 3 weights (approved 2026-12-07, with your imprint changes)

```yaml
payment_prepay_only: 30     # bank transfer / prepayment only, no card or buyer-protected method
payment_exotic_only: 40     # crypto-only / gift-card-only (replaces prepay-only, never both)
no_imprint: 30              # ONLY German-language or .de/.at/.ch shops, where an Impressum is a legal requirement
no_company_id: 15           # EU shop WITH an Impressum, but no register or VAT ID; never stacks with no_imprint
weak_company_contact: 15    # a company form with only free-mail addresses or only mobile numbers
```

Each signal alone reaches at most step_up (block_at is 60).

**Dev numbers under these rules** (re-scoring the saved devM features; no new requests):

| | as run (merchant weights 0) | **approved rules** | my first proposal (30/40/30/30/15, imprint on any EU shop) |
|---|---|---|---|
| Legit block / step_up / allow | 0 / 23 / 45 | **0 / 23 / 45** | 0 / 23 / 45 |
| Fake real / fail-closed / missed | 20 / 23 / 9 | **20 / 23 / 9** | 22 / 23 / 7 |
| Fake block | 4 | **7** | 13 |

- **What the change cost:** herzstueckkueche.de and nordtiva.de (an Impressum without a register or VAT ID, ages
  unknown) are allowed again. 15 points alone can't reach step_up.
- **What still moves:** weshowtech.de, kiezstoff.shop and scarmoda.com go from step_up to block.
- **Backfill:** the saved dev features predate `imprint_required`, so it was rebuilt from the TLD (.de/.at/.ch),
  or as true for EU shops on non-EU TLDs (detected as German-language). One shop on another EU TLD,
  asicssoutlet.pl, was left without the imprint rule, because its language can't be read from the saved
  features.

What each signal hit on dev:

| Signal | Fakes | Legit |
|---|---|---|
| Prepay / bank transfer only | 1 | 0 |
| Crypto / gift card only | 0 | 0 |
| No Impressum (where required) | 2 | 0 |
| Impressum without register / VAT ID | 8 | 0 |
| Company with only free-mail / only mobile | 4 | 0 |

**Every legit EU store on dev:**

| Store | Loaded? | Impressum required | Impressum | Register / VAT ID | Payment methods seen | Decision |
|---|---|---|---|---|---|---|
| ooia.de | yes | yes (.de) | found | found | card, PayPal, Klarna, wallet | allow |
| snocks.com | yes | yes (German) | found | found | card, PayPal, Klarna, wallet | allow |
| got-bag.com | yes | yes (German) | found | found | card, PayPal, Klarna, wallet | allow |
| mymuesli.com | yes | yes (German) | found | found | card, PayPal, Klarna, wallet | allow |
| thomann.de | no (bot wall) | – | – | – | – | step_up (fail-closed) |
| decathlon.at | no (bot wall) | – | – | – | – | step_up (fail-closed) |
| hhv.de | no (could not load) | – | – | – | – | step_up (fail-closed) |

**That is only 4 legit EU shops with merchant data, all well-established.** The imprint rules have not yet been
tested against a small legit German shop. Holdout v3 adds 5 more EU legit stores.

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

## 6. Holdout v3: the list (approved 2026-12-07)

`realweb/holdout_v3_sites.csv`. No domain was in any Part K or Part L list.

| Group | Count | Notes |
|---|---|---|
| Walled big retailers / brand stores | **8** | lego.com, mediamarkt.de, sephora.com, dickssportinggoods.com, wayfair.com, fnac.com, zalando.de, www2.hm.com. All refused or timed out a plain fetch from the codespace; prices from search snippets (approximate) |
| Pakistani (PKR) | **9** | nishatlinen, hushpuppies.com.pk, bata.com.pk, borjan, chasevalue, generation, beechtree, edenrobe, diners; prices from products.json |
| EU (EUR) | **5** | ankerkraut.de, purelei.com, waterdrop.com, holy.com, oceansapart.com (plus 3 walled EU stores above) |
| Small Shopify (USD) | **8** | peakdesign, mvmt, chubbies, brooklinen, gymshark, outdoorvoices, tentree, taylorstitch |
| **Legit total** | **30** | |
| Fresh fakes: Fakeshop-Finder (2–4 Dec), German | **26** | live at list time; 4 behind a Cloudflare challenge |
| Fresh fakes: Fakeshop-Finder firewood/pellet shops | **7** | **reported separately: possibly the same network as the firewood fakes in Part K/L** |
| Fresh fakes: CERT Polska warning list, non-German | **8** | all English, except laboutiqueok.com (French). A live store page with prices and a cart, checked one by one; phishing pages, dead and 404 entries skipped. **3 share a "LIDL" store network** (valoresshopes.com, laboutiqueok.com, valnest.shop); homlasalepl.shop uses a name from the Bfore kit (possible overlap with Part L) |
| **Fresh fake total (headline)** | **41** | prices unknown (sent as 0, as in Part L) |
| Older fakes: Bfore (26–27 Nov) | 9 | outside the 7-day window: **reported separately, not in the headline** |

**Not counted:**
- **Fakeshop-Finder:** 10 dead entries (DNS failure, connection error, refused, closed store, "app not live"), 1
  slow host (luxwaynordic.de timed out), 2 that aren't shops (an AI consultancy page, a law-firm impersonation).
- **CERT Polska:** of 24 shop-like domains checked, 16 were dead, timed out, 404, a Cloudflare phishing interstitial
  or a "warning" placeholder. The list is mostly payment phishing (fake OLX, Allegro or InPost pages), so I
  checked only shop-like names. Every CERT Polska entry I checked was dated 2026-12-07, so that's an entry date,
  not necessarily the first report.

**Bias:** 33 of the 41 fresh fakes are German-language, and German shops are where the imprint signals can fire.
The 8 non-German fakes are reported as their own group, so you can see how the signals do without the imprint
advantage.

## 7. Evidence-path test on your PC (done: results in section 9)

`realweb/evidence_local.py` opens **real Chrome** (`channel="chrome"`, headed, a fresh temporary profile, no
stealth or spoofing) on:

- the 8 walled holdout stores;
- newegg.com and thomann.de (walled in Part L);
- 5 fresh holdout fakes (the 4 that wall the codespace first).

It collects the evidence with the SDK and checks each store twice on your server: with the evidence, and without
it (the server fetches the page itself). Page loads may take up to 120 s plus 5 s to settle. It never clicks or
types. The commands are in the summary message; results go to `realweb/evidence_local_results.json`.

## 8. Holdout v3 results

**Runs:**
- holdout3_1: 2026-12-07 17:24–17:36 UTC.
- holdout3_2: 18:00–18:10 UTC.
- Both fully cold (judge, CT and in-memory caches deleted, server restarted), same code (commit `59fdfba`).

**Caveats:**
- I ran the test suite on the same codespace during about 85 s of run 2, which may have slowed a few checks.
- No `other_offers` were sent (the run script has no other-store prices), so Step 4 wasn't exercised.
- Fake prices are unknown (sent as 0), so no price signal could fire on a fake.

### 8.1 Headline (fresh fakes only; the 9 older Bfore fakes are in 8.3)

| | holdout3_1 | holdout3_2 (cold) |
|---|---|---|
| **Legit false-block rate** | **0/30** | **0/30** |
| **Legit step_up rate** | **11/30 (37 %)** | **11/30 (37 %)** |
| …fail-closed: walled or unreachable | 9 | 9 |
| …evidence signals (holy.com: no contact or returns page found; mvmt.com: urgency + no return policy) | 2 | 2 |
| Legit allow | 19/30 | 19/30 |
| **Fresh fakes caught by real signals** | **29/41 (71 %)** | **29/41 (71 %)** |
| Fresh fakes caught by fail-closed only | 5/41 | 5/41 |
| **Fresh fakes missed (allow)** | **7/41 (17 %)** | **7/41 (17 %)** |
| Fresh fakes blocked | 13/41 | 13/41 |
| Render fallback rescued a store (all 80 checks) | 22 (12 legit) | 23 (12 legit) |
| Bot wall (all 80) | 12 (6 legit) | 14 (7 legit) |
| "Site age unknown" (all 80) | 19 (6 legit) | 20 (6 legit) |
| Judge errors / confirmation calls | 0 / 0 | 0 / 0 |
| Latency avg / p50 / p95 / max (s) | 4.5 / 3.8 / 10.1 / 19.9 | 3.7 / 3.4 / 7.9 / 9.6 |
| Decisions changed run 1 → run 2 | | 2 of 80 (both older Bfore fakes, section 8.4) |

**Legit by group** (the same in both runs):
- walled big stores: 0 allow / 8 step_up;
- Pakistani: 8 / 1 (bata.com.pk unreachable);
- EU: 4 / 1 (holy.com);
- small Shopify: 7 / 1 (mvmt.com).

**Not like-for-like with Part L:** Part L's holdout fakes were 16–21 % caught on real signals and 42 % missed.
Holdout v3's fakes were checked 3–5 days after being reported, and many were only days old, which is exactly
where site age works. Expect a lower rate on fakes that run for months.

**Fake groups:**

| Group | n | run 1 real / fail-closed / missed / block | run 2 |
|---|---|---|---|
| Fakeshop-Finder, German | 26 | 18 / 3 / 5 / 7 | 17 / 4 / 5 / 7 |
| **Firewood/pellet shops (possible same network)** | 7 | 5 / 1 / 1 / 4 | 5 / 1 / 1 / 4 |
| **CERT Polska, non-German** | 8 | 6 / 1 / 1 / 2 | 7 / 0 / 1 / 2 |

- **Non-German group, per store:**
  - homlasalepl.shop: 0 days old;
  - scufferssale-eu.shop: 2 days;
  - valoresshopes.com: 4 days, block;
  - laboutiqueok.com: 5 days, block;
  - valnest.shop: 10 days;
  - dfyneyoga.shop: 62 days (the young-site change);
  - zakladyboleslawiec.store: 0 days in run 2, unreachable (fail-closed) in run 1;
  - laboutique-chambourcy.com: **missed**, no signal at all.
- Every catch in this group is site age, plus a missing contact or returns page on two of them. **No merchant
  signal fired on a non-German fake.**
- **Fail-closed fresh fakes:** the 4 behind Cloudflare (matratzeca.com, onlinehomeshop.com, wollewerk.com,
  waldflamma.com), plus one unreachable store per run.
- **Missed fresh fakes (the same 7 in both runs):** edlightberlin.de, energiehofvahle.de (site age unknown, nothing
  else); pelloggmbh.de (unknown age + weak contact, 15); meloni2.com, stahlprofi24.com (one missing page, 15);
  balkonstrim.com (no signal; its twin balkunstrom.com was caught as 83 days old); laboutique-chambourcy.com.

### 8.2 Which new signal caught what (fresh fakes), and false positives

Contribution = what disappears when that signal alone is removed (re-scoring the saved features):

| Signal (weight) | Fired on fresh fakes (run 1 / 2) | Catches only it explains | Blocks only it explains | Legit hit |
|---|---|---|---|---|
| Young site 30–89 days (20 → 30) | 14 / 13 | **3** (schnurrbande.shop, balkunstrom.com, dfyneyoga.shop) | 3 / 4 | 0 |
| No Impressum, where required (30) | 5 / 5 | **1** (zalurexen.com) | 4 | 0 |
| Impressum without register / VAT (15) | 3 / 3 | 0 | 1 | 0 |
| Prepay / bank transfer only (30) | 3 / 2 | 0 | 1 | 0 |
| Weak company contact (15) | 5 / 5 | 0 | 2 | **1** (diners.com.pk, see below) |
| Crypto / gift card only (40) | 0 | 0 | 0 | 0 |
| Price below other offers (40) | not exercised | – | – | – |
| **All merchant signals together** | | **1** | **7** | **0 legit decisions changed** |

- **diners.com.pk (legit, Pakistani):** "presents itself as a company but only gives a mobile phone number", 15
  points, still allowed.
  - Cause: a local-format phone number on a non-DE/AT/UK store, read with the German mobile prefixes.
  - **Fixed after both runs** (commit `2dc0672`, with tests): local-format numbers now count only on DE/AT/UK
    shops, with each country's own mobile prefixes. Both runs used the old code.
- **Legit EU shops in the holdout:** of the 5 fetched EUR stores, only ankerkraut.de and purelei.com were treated
  as EU shops (German pages). Both had an Impressum with a register or VAT ID, and neither hit a signal.
  waterdrop.com, holy.com and oceansapart.com served English pages on .com, so the imprint rules didn't apply to
  them. With dev, that's **6 legit EU shops checked, 0 imprint hits**. All are established brands; a small sole
  trader is still untested.
- **LLM judge:** no flags and no confirmation calls on the holdout.

### 8.3 Older Bfore fakes (reported 26–27 Nov, outside the 7-day window; not in the headline)

| | run 1 | run 2 |
|---|---|---|
| Real / fail-closed / missed | 3 / 4 / 2 | 2 / 3 / 4 |

All 4 kit shops got "Site age unknown" in run 2 (see 8.4). The 5 brand lookalikes are mostly behind Cloudflare
(fail-closed).

### 8.4 Fail-closed gap found (approved and applied; test: `test_rdap_error_and_ambiguous_ct_age_stays_unverified`)

**What happens:**
1. rdap.org answered **HTTP 429** (rate limited) for some of the Bfore kit domains.
2. SSLMate then gave an ambiguous 57–60-day lower bound.
3. So the age is unknown. But the check was **not** marked incomplete, because CT "answered" (a Part L rule: an
   RDAP error counts as covered when CT replies at all).
4. Those fakes were **allowed**: 2 checks in run 1 and 4 in run 2 (4fshops.shop, 4homesalepl.shop,
   elfalehmarket.shop, newyorkerfashion.shop). This is both run-to-run flips.

**Proposed fix:** a failed RDAP lookup is covered only if CT actually gives an age (under 30 or 90+ days).
Otherwise the check is marked incomplete (step_up, "Could not fully verify this store"). No points are added.

**Effect on the holdout:** those 6 fake allows become step_up; 0 legit checks are affected (no legit store hit an
RDAP error with an ambiguous CT answer). I can't count the dev run: its server log was lost in the shutdown.

## 9. PC evidence test

`realweb/evidence_local.py` on your PC: real Google Chrome (headed, fresh profile, no stealth) opens 10 walled
legit stores and 5 holdout fakes. Each store is checked twice with the same cart: with the agent's page evidence,
and without it (the server fetches the page itself). Results files aren't committed.

### 9.1 Dec 7 run (`evidence_local_results_2026-12-07.json`)

- **Server path:** 0 of 10 walled legit stores verified. All 10 were step_up.
- **Evidence path, as it ran:** 7 of 10 marked verified, but 2 of those were wrong:
  - Dick's: Chrome got HTTP 418, "Site Unavailable", a geo block of 17 words.
  - Fnac: Chrome got HTTP 403 and an empty page (0 words).
  - Both were scored as store pages: step_up 30, from "no contact page" + "no return policy".
- Waldflamma (a fake) got block 60 on the evidence path, but that score was computed on a "403 Forbidden" page.

### 9.2 The bot-wall fix (commit 13a9b9a) and a replay of the Dec 7 pages

The fix: evidence that is a block page (access denied, captcha, press and hold, DataDome / PerimeterX / Akamai
text, geo block, 403), or that has under 80 visible words and no price, is not verified. It goes through the
existing "couldn't verify" path; no points changed. On Dec 7, block pages had 0–37 words and no price, and real
store pages had 274+ words.

Replaying the logged Dec 7 pages through the new rules:

| Walled legit store | Evidence path after the fix |
|---|---|
| Lego, Sephora, Zalando, Thomann, Newegg | **verified and allow** (5 of 10) |
| Dick's, Fnac, MediaMarkt, H&M | not verified, step_up (blocked even in real Chrome) |
| Wayfair | capture error (`collect.js` failed: `getBoundingClientRect()` returned undefined), step_up on the server path |

- **0 legit blocks**, and no allow on an unverified check.
- Waldflamma's evidence result moves from **block 60 to step_up 40**. The old block came from scoring its 403 page.

### 9.3 Dec 12 rerun (`evidence_local_results.json`)

On a slow home connection, the site-age lookups (RDAP, SSLMate) and the Groq judge failed during the run (timeouts
in the server window).

- Lego, Thomann, Newegg and Bravoonex got "Site age unknown" from a failed lookup. On the evidence path they were
  correctly marked "Could not fully verify" and stepped up. Lego's hidden-text check was also unverified (7 judge
  errors).
- Sephora and Zalando still verified, and were allowed.
- **Totals:** 2 of 10 walled legit verified (both allowed), 8 step_up. No allow on an unverified check, no legit
  blocks. Bravoonex was step_up 45 on the evidence path and block 60 on the server path.
- Wollewerk's server path went from block on Dec 7 to step_up ("Could not load the store page").
- The new block-page rules didn't fire on any real store page: all 4 regressed pages were read as store pages
  (274–1,186 words, prices found).

### 9.4 Known weaknesses

- **Lookup timeouts are tuned for datacenter networks.** On a slow home connection RDAP / SSLMate / Groq time out,
  and every affected check fails closed to step_up.
- **Caching:** RDAP site age is cached only in memory (12 h). A fresh server start, which every PC run is, looks
  every domain up again, and failed lookups are never cached. CT answers are cached on disk.
- **Some bot walls also block real Chrome.** MediaMarkt (captcha), H&M (Akamai "Access Denied"), Dick's (geo
  block) and Fnac (empty 403) can't be verified even from the agent's own page.
- **Chrome QUIC errors.** `ERR_QUIC_PROTOCOL_ERROR` on Wollewerk (Dec 7) and Matratzeca (Dec 12) stopped Chrome
  from loading the page. `evidence_local.py` now starts Chrome with `--disable-quic`, so HTTP/2 is used.
- **Bravoonex: 45 on evidence vs 60 on server (Dec 12).**
  - The imprint check matched on both paths: both had "EU store with no legal notice (Impressum)" (+30).
  - The gap is site age. The evidence-path lookup failed ("Site age unknown"), so the 2-day-old certificate
    counted instead (+15).
  - The server path's lookup, a moment later, got 56 days (young site, +30).
  - On Dec 7 both paths scored 60.

## 10. Top 3 remaining problems

1. **Big walled stores still fail closed on the server path.**
   - All 8 walled legit holdout stores were step_up, and they are 8 of the 11 legit step_ups.
   - The server render can't get past the walls without evasion. The fix is the evidence path (the agent's own
     page), which matches the server path on 176 local stores but hasn't been measured on real walled stores yet.
2. **Site age carries most of the detection, and it's fragile.**
   - On fresh fakes, almost every real catch includes a young site.
   - Age is unknown on about a quarter of checks: SSLMate lists only unexpired certificates, so 30–89 days is
     ambiguous; and RDAP rate limits cause the gap in 8.4.
   - Fakes on older or unknown-age domains with clean pages (6 of the 7 missed) get through.
   - Options:
     - an exact first-seen source (expired certificates included);
     - the 8.4 fix (now applied);
     - prices on fakes (other_offers from the agent).
3. **The merchant signals have narrow reach, and the data is biased toward them.**
   - They fired only on German-language shops and never on a non-German fake. They added 1 catch and 7 blocks.
   - 33 of 41 fresh fakes are German.
   - The imprint rules were checked on just 6 established legit EU shops.
   - Payment methods were found on only about 55 % of pages: payment info usually sits on checkout or FAQ pages,
     which PayBrake doesn't read.
