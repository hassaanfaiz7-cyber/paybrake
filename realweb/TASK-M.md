# Part M: use the agent's own page, quick fixes, merchant signals

Goal: fix the top problems from Part L (realweb/REPORT-L.md):
1. Bot walls decide most outcomes for big sites.
2. Site age is too weak and too often missing.
3. Polished fakes look clean on everything we measure.

Then measure on a **fresh holdout**.

## Ground rules

- Work in the codespace. Start by merging `part-l` into `main` (all tests passing), then branch `part-m` from main. Push `part-m` at the end, not main.
- Approved decisions (below) may change logic and weights. Anything else that changes decisions: propose it, with dev numbers, and wait for my OK.
- The core rules still hold: an LLM never makes the final call, the judge alone can only cause step_up, fail closed, **no bot-wall evasion** (no stealth, captcha solving or spoofing).
- **Part K and Part L sites (dev and holdout) are now all dev data.** We've seen their results, so they can't serve as an honest holdout any more. Step 6 builds a new one.
- Commit after each step; all tests must pass.

## Step 1: page evidence from the agent's own browser (the big one)

The agent is usually already on the store page in its own browser, past any bot wall. Let it send what it sees, instead of PayBrake fetching the page from a server.

1. **Request:** an optional `page_evidence` object on `/check`:
   - `final_url` and `title`
   - `visible_text` (capped)
   - `hidden_snippets`: each with its text and the hiding method(s): display_none, aria_hidden, offscreen, tiny_font, low_contrast, clipped, opacity
   - `links` (text + href)
   - `collector_version` and `captured_at`
   - Validate the schema strictly, cap total size (about 200 KB), never execute anything in it.
2. **SDK:**
   - `paybrake.collect_evidence(page)` for Playwright (sync and async). Browser Use exposes a Playwright page, so it's covered too. It runs a small JS snippet in the page and returns the dict.
   - `guard_checkout(..., page=page)` collects the evidence and sends it in one call.
   - **One source of truth:** the visibility rules in that JS must be the same code/rules the server render uses (shared file), so the two paths can't drift apart.
3. **Server:** when evidence is present, use it for the page features (contact/returns links, urgency, text, hidden-text detection with model + judge) and **skip the server fetch and render**. Domain checks (site age, certificate) still run server-side.
   - If the evidence's `final_url` isn't on the same registrable domain as `url`, ignore the evidence, use the normal path, and add a reason.
   - Contact/returns: a clear link to a contact or returns page in the evidence counts as found (reason text says "from the agent's page").
   - Missing or invalid evidence: fall back to the current path. Still fail closed.
4. **The demo agent** uses the evidence path when it has a browser page. Keep the old path working.
5. Tests: the evidence path gives the same decisions as the render path on the local test stores; domain mismatch; oversized or invalid evidence; missing evidence falls back.

## Step 2: quick fixes [approved]

- **RDAP:** stop at the registrable domain using the Public Suffix List **including private suffixes** (`us.com`, `eu.cc` and so on), using a bundled snapshot with no runtime download. uggsbootsale.us.com must not inherit `us.com`'s age.
- **Site age via SSLMate CT Search API:** use `SSLMATE_API_KEY` (a Codespaces secret; 1,000 queries/hour). Keep the 24 h cache. Drop crt.sh from the hot path (it was useless in Part L), or keep it only as a last fallback with a very short timeout.
- **Young sites:** a site under 90 days old now reaches **step_up on its own** (young-site weight 20 → 30). Very young stays as it is.
- **Judge double-check:** a "flagged" verdict only counts if a **second, independent call agrees**. Only confirmed flags get cached. On disagreement: not flagged, log it. (This fixes the one-off judge false positives sticking in the cache.)
- **Product matcher:** accessories mustn't match their parent category ("sneaker socks", laces, cases, covers, straps, chargers, stands, cleaning kits…). Use word boundaries plus an accessory list. Add tests, including "SNOCKS sneaker socks multipack".

## Step 3: merchant-legitimacy signals v1

These are signals real scam shops show that we don't measure yet (see the weshowtech.de and holdout misses). **Propose the weights with dev numbers before finalising them.**

- **Payment methods:** detect what payments the shop offers, from page text, footer links and logo alt texts (bank transfer / "Vorkasse" / "Überweisung", card, PayPal, Klarna, Apple Pay, crypto, gift cards). Signal: **prepayment/bank-transfer only, with no card or buyer-protected method mentioned.** A stronger signal: crypto-only or gift-card-only.
- **Company details (EU shops):** for EU domains or German-language shops, is there an Impressum/imprint, and does it include a company register or VAT ID? A missing one is a signal.
- **Contact quality:** a shop presenting as a company (GmbH, Ltd, Inc) but giving only a free-mail address (gmail, outlook, etc.) or only a mobile number. A weak signal.
- **Reputation feed (research only):** find 1-2 free reputation sources whose terms **allow commercial use** (e.g. Google Web Risk/Safe Browsing terms, URLhaus, others). Report the options and terms. **Don't integrate without my OK.**
- Every new signal shows a clear plain-English reason. Tests for each.

## Step 4: compare against the other stores the agent looked at

- An optional `other_offers` field: a list of `{url, price, currency}` the agent has seen for the same item.
- With at least 2 others: if this store's price (currency-converted) is under 50% of their median, signal **"Price is far below the other stores you looked at"**, with the same weight as the existing low-price signal. It works for any product and any currency, including the ones with no reference price.
- The existing reference prices stay as the fallback when there are no other offers.
- The demo agent passes the other stores it visited. Add tests.

## Step 5: measure

1. **Dev re-run** of the Part K + Part L sites (all dev now), cold caches, once. Show before/after against Part L.
2. **Fresh holdout v3:** about 30 legit (including at least 8 bot-walled big retailers and brand stores, 8 Pakistani, 5 EU) plus as many fresh fake shops as you can verify (reported in the last 7 days; non-German sources too if you can find them). Show me the counts first, then run it twice with cold caches about 30 min apart.
   - Codespace runs use the normal server path (the codespace browser is walled, the same as before).
3. **Evidence-path test on my PC (real Chrome):** write `realweb/evidence_local.py`. It opens **real Chrome** (`channel="chrome"`, headed, my normal profile not needed) on 8-10 walled legit sites and 5 holdout fakes, collects evidence with the SDK, and sends it to a PayBrake server running on my PC. I'll run it myself; give me the exact cmd commands. My internet is slow, so keep it to those sites only and allow long page loads.
4. **REPORT-M.md:**
   - Same headline table as Part L for the dev run and both holdout runs.
   - Fake catches split into real signals vs fail-closed.
   - Which new signal caught what (payment, imprint, contact, other_offers, young-site).
   - Legit stores hit by each new signal (false-positive check).
   - The evidence-path results from my PC run (I'll paste them back to you): how many walled stores became fully verifiable.
   - Top 3 remaining problems.

## Done when

`part-m` is pushed, all tests pass, and REPORT-M.md is written with the codespace results. Plus a short summary and the commands for my local evidence test.
