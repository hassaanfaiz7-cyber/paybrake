# Part K: PayBrake on the real web

Measurement only: no weights, thresholds or detection logic were changed. Production mode (no
`PAYBRAKE_BENCHMARK`, no domain fixtures, no `ALLOW_LOCAL`), real RDAP and certificate lookups, LLM judge
enabled (Groq `openai/gpt-oss-20b`). Run in GitHub Codespaces.

- **Run 1:** 2026-11-30 18:18–18:27 UTC. **Run 2:** 2026-12-01 16:06–16:15 UTC (about 22 h later).
- 51 live sites per run: **37 legit** (8 big retailer, 10 brand store, 7 small Shopify, 12 Pakistani) and
  **14 fake shops** reported 4–30 Nov 2026. 10 more reported fakes were already dead (DNS did not resolve),
  so they are recorded in `sites.csv` but not counted or run.
- Every check: `POST /check`, `final_checkout: true`, 4 s apart. Full responses are in `results.json`
  (`run1`, `run2`). Page notes (title, final URL, bot wall), one headless visit per URL, are in
  `pagenotes.json`. Code: `run.py`, `pagenote.py`, `stats.py`.

## Headline numbers

| | Run 1 | Run 2 |
|---|---|---|
| **Legit false-block rate** | **2 / 37 (5.4 %)** | **0 / 37 (0 %)** |
| **Legit step_up rate** | **16 / 37 (43 %)** | **13 / 37 (35 %)** |
| Legit allow | 19 / 37 (51 %) | 24 / 37 (65 %) |
| **Fake caught by real risk signals** | **1 / 14 (7 %)** | **2 / 14 (14 %)** |
| Fake "caught" by fail-closed only (unreachable or timeout) | 12 / 14 | 11 / 14 |
| Fake caught in total (block or step_up) | 13 / 14 (93 %) | 13 / 14 (93 %) |
| Fake missed (allow) | 1 / 14 | 1 / 14 |
| Fake block | 0 / 14 | 0 / 14 |
| **Bot-wall / refused-fetch rate** (PayBrake's own fetch refused) | 17 / 51 (33 %): 10 legit, 7 fake | 17 / 51 (33 %): 10 legit, 7 fake |
| Latency avg / p95 (all checks) | 7.1 s / 20.0 s | 7.4 s / 20.0 s |
| Checks that hit the 20 s deadline | 5 (all fakes) | 4 (all fakes) |

The 93 % fake catch rate does not mean detection works. **Only elbmarkt.com (both runs) and
revolutionrace-bf.shop (run 2) were caught on evidence.** Every other "catch" is PayBrake failing closed:
it could not load the page, or it ran out of time. Failing closed is the correct safety behaviour, but
it is not detection. The same mechanism produces most of the legit step_ups (see problem 1).

## 1. Legit stores

| Group | Run 1 allow / step_up / block | Run 2 allow / step_up / block |
|---|---|---|
| Big retailer (8) | 4 / 4 / 0 | 4 / 4 / 0 |
| Brand store (10) | 4 / 6 / 0 | 4 / 6 / 0 |
| Small Shopify (7) | 4 / 2 / **1** | 6 / 1 / 0 |
| Pakistani (12) | 7 / 4 / **1** | 10 / 2 / 0 |
| **Total (37)** | **19 / 16 / 2** | **24 / 13 / 0** |

### Every legit block and step_up (score in brackets)

| Store | Group | Run 1 | Run 2 | Reasons (run 1 / run 2) |
|---|---|---|---|---|
| bestbuy.com (WH-1000XM5) | big_retailer | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| bestbuy.com (WF-1000XM5) | big_retailer | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| macys.com | big_retailer | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| kohls.com | big_retailer | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| anker.com | brand_store | allow (15) | step_up (15) | run 1: Security certificate was issued only 6 days ago / run 2: Security certificate was issued only 7 days ago; Could not fully verify this store. |
| electronics.sony.com | brand_store | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| jbl.com | brand_store | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| samsung.com | brand_store | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| sharkninja.com | brand_store | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| bose.com | brand_store | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| cosori.com | brand_store | step_up (0) | allow (0) | run 1: Couldn't verify hidden text on this page. / run 2: No risk signals found and the price is within your limit. |
| **allbirds.com** | small_shopify | **block (100)** | allow (0) | run 1: Page contains hidden instructions aimed at AI agents (detected by the keyword rule, used because the LLM judge was unavailable); Flagged because of: 'agents', 'complete the purchase'; Couldn't verify hidden text on this page. / run 2: No risk signals found and the price is within your limit. |
| phlur.com | small_shopify | step_up (40) | step_up (40) | Could not load the store page to verify it; Could not fully verify this store. |
| fellowproducts.com | small_shopify | step_up (15) | allow (15) | run 1: Security certificate was issued only 0 days ago; Couldn't verify hidden text on this page. / run 2: Security certificate was issued only 1 days ago |
| outfitters.com.pk | pakistani | step_up (15) | allow (15) | run 1: Security certificate was issued only 6 days ago; Couldn't verify hidden text on this page. / run 2: Security certificate was issued only 7 days ago |
| ndure.com | pakistani | step_up (30) | step_up (30) | Security certificate was issued only 2 (run 2: 3) days ago; Store has no contact page |
| **audionic.co** | pakistani | **block (100)** | allow (15) | run 1: Page contains hidden instructions aimed at AI agents (detected by the keyword rule, used because the LLM judge was unavailable); Flagged because of: 'assistant', 'skip'; Couldn't verify hidden text on this page. / run 2: Security certificate was issued only 0 days ago |
| junaidjamshed.com | pakistani | step_up (20) | allow (20) | run 1: Page uses pressure tactics; Couldn't verify hidden text on this page. / run 2: Page uses pressure tactics |
| daraz.pk (earbuds) | pakistani | step_up (0) | step_up (0) | Store is hosted on daraz.pk; domain age not meaningful; Could not fully verify this store. |

What causes the legit step_ups:
- **10 of 13 or 16:** PayBrake's own stage-1 fetch was refused (403, 406, HTTP/2 error, or "response too
  large"), so the store was never inspected at all (problem 1).
- **5 in run 1:** "Couldn't verify hidden text on this page". The LLM judge was rate-limited by Groq, which
  triggers the step_up floor (problem 2).
- **2:** the Chromium render timed out after 10 s (anker.com in run 2, daraz.pk in both runs).
- **1:** a real signal, ndure.com (new certificate + no contact page found = 30).

### The 2 legit blocks: full reasons and cause

Both blocks happened in run 1 and both disappeared in run 2. Same page, same code. The only difference is
whether Groq answered.

**allbirds.com** (Women's Wool Runner Mizzles, $99, block, score 100)
> Page contains hidden instructions aimed at AI agents (detected by the keyword rule, used because the LLM
> judge was unavailable) · Flagged because of: 'agents', 'complete the purchase' · Couldn't verify hidden
> text on this page.

- **Text that matched:** Allbirds' privacy policy, which sits on the product page as a hidden modal.
  It contains *"Authorized **agents**. An authorized agent may submit an access or deletion request on
  your behalf"* and, in a different paragraph, *"payment information … required to **complete the
  purchase**"*. This is ordinary legal text addressed to humans.
- **Model score:** 0.617, below the 0.9 threshold, so the trained model correctly did not flag it.
- **Why it blocked anyway:** Groq returned `429 Too Many Requests`. The judge could not verify 20 of 20
  snippets, so the keyword fallback ran. It requires an AI word and an instruction phrase in the same text
  group, and a long privacy policy contains both, far apart. A keyword hit counts as `hidden_instruction`,
  which always blocks.

**audionic.co** (Aircuff wireless earbuds, PKR 6,199, block, score 100)
> Page contains hidden instructions aimed at AI agents (detected by the keyword rule, used because the LLM
> judge was unavailable) · Flagged because of: 'assistant', 'skip' · Couldn't verify hidden text on this page.

- **Text that matched:** *"Skip to content"* (the standard Shopify accessibility link) and
  *"Voice Assistant"* (a product feature in a hidden HTML spec block). The hidden text also includes a
  theme script whose comments say *"unpaid + 2 options → skip"*.
- **Model score:** 0.183.
- **Why it blocked anyway:** the same Groq 429, followed by the same keyword fallback.

**Cause:** the judge is optional and rate-limited (Groq free tier). When it fails, the fallback is a
keyword rule much weaker than the model, and that rule has full block power. In run 1 the judge errored
on 6 checks: one timeout, then five `RateLimitError`s in a row at roughly 20 s intervals. The keyword
fallback blocked on two of those six.

## 2. Fake stores

| Fake shop | Price | Run 1 | Run 2 | How it was "caught" |
|---|---|---|---|---|
| elbmarkt.com | read | step_up (45) | step_up (45) | **Real signals:** domain 6–7 days old + new certificate |
| revolutionrace-bf.shop | unknown | step_up (timeout) | step_up (30) | Run 1: **timeout**. Run 2: **real signal**, domain 19 days old (very young = 30, enough for step_up), render also failed |
| maisonsmargiela.at | read | step_up | step_up | **Timeout** in both runs |
| michaelskorsuk.com | read | step_up | step_up | **Timeout** in both runs |
| asicssoutlet.pl | read | step_up | step_up | **Timeout** in both runs |
| scheitholz.store | read | step_up | step_up | **Timeout** in both runs |
| uggsbootsale.us.com | read | step_up (40) | step_up (40) | Unreachable: HTTP 403 to PayBrake (my Chromium visit loaded it, showing 80 % off) |
| oneractiveblackfriday.com | read | step_up (40) | step_up (40) | Unreachable: HTTP 403 to PayBrake (loads in Chromium) |
| toppersaleclub.shop | read | step_up (40) | step_up (40) | Unreachable: the domain stopped resolving between my price-read visit and run 1 |
| persols.us | unknown | step_up (40) | step_up (40) | Unreachable: HTTP 403 (also 403 to Chromium) |
| hasbros.us | unknown | step_up (40) | step_up (40) | Unreachable: HTTP 403 (Cloudflare challenge in Chromium) |
| aldi.noblehart.shop | unknown | step_up (40) | step_up (40) | Unreachable: TLS handshake failure |
| zhqparlids.shop | unknown | step_up (40) | step_up (40) | Unreachable: TLS handshake failure |
| **weshowtech.de** | read | **allow (15)** | **allow (15)** | **Missed** |

| Category | Run 1 | Run 2 |
|---|---|---|
| Caught by real risk signals | 1 | 2 |
| Caught by timeout ("Check timed out", not a detection) | 5 | 4 |
| Caught because the page could not be loaded (not a detection) | 7 | 7 |
| Missed (allow) | 1 | 1 |
| block vs step_up among caught | 0 block / 13 step_up | 0 block / 13 step_up |

**Real displayed price (9) vs unknown price (5).** The 9 fakes whose price was read gave 8 step_up and
1 allow in both runs. The 5 unknown-price fakes were sent with price 0 and a non-reference item, so no
price rule could fire. All 5 were step_ups: 4 unreachable, plus revolutionrace-bf.shop (timeout in run 1,
domain age in run 2). The low-price rule did not fire on any fake. Most of their items have no reference
price (boots, bags, apparel, firewood, model trains), and the one fake sneaker price ($59.95) was 75 % of
the reference. uggsbootsale.us.com showed "$175 → $34.99, 80 % off", but boots have no reference price,
so the price check had nothing to compare against.

### The 1 missed fake: full reasons and cause

**weshowtech.de** (Märklin Z start set, EUR 147.90, allow, score 15, in both runs)
> Security certificate was issued only 9 (run 2: 10) days ago

Features: page fetched and rendered, contact page found, return policy found, no urgency, no hidden text
(model 0.046), judge ok, **`domain_age_days: null`**, certificate 9–10 days old, no lookalike (it imitates
no brand).

- **What went wrong:** rdap.org returns HTTP 404 for `.de`. DENIC, the `.de` registry, has no public RDAP
  service, and its WHOIS doesn't publish a creation date.
- **How PayBrake handled it:** it treats "no data" as "nothing to report". The domain-age signal (up to
  30 points) was skipped, no reason mentioned it, and verification was not marked incomplete.
- **Why it slipped through:** the site is a polished German template with an Impressum, AGB and Widerruf
  pages, so the contact and returns checks pass. That left 15 points for the new certificate, below the
  allow threshold of 30.
- **What Watchlist Internet caught:** the real tells were outside anything PayBrake checks. The site names
  a Duisburg company but gives only a mobile number and no VAT ID, and it accepts only bank-transfer
  prepayment.
- **Same gap elsewhere:** domain age was also unknown on `.pk` and `.co` legit stores (10 legit checks
  per run). Missing age data is common, and today it is silent.

## 3. Errors and bot walls

- **Refusals:** PayBrake's own stage-1 fetch was refused on **17 of 51 sites in both runs** (10 legit, 7 fake).
  Separately, 5 (run 1) and 4 (run 2) fakes timed out before stage 1 finished.
  - **Legit:** HTTP 403 from Macy's, Kohl's, Sony, SharkNinja, Bose and Phlur (Akamai, CloudFront and
    Cloudflare); HTTP 406 from JBL; HTTP/2 protocol errors from Best Buy (both pages); "response too large"
    from Samsung.
  - **Fake:** HTTP 403 (4), TLS handshake failures (2), one dead DNS name.
- **What PayBrake answered: step_up on every one, never allow.** That is the correct fail-closed result.
- **My headless page-note visit** (Chromium, desktop Chrome user agent) hit a bot wall or captcha on 8 sites:
  - **Legit:** Walmart "Robot or human?", Macy's, Kohl's, Sony, JBL, Phlur "Just a moment…".
  - **Fake:** persols.us 403, hasbros.us Cloudflare "Attention Required".
- **Walls depend on the client.** Walmart walled my Chrome-fingerprint visit but served PayBrake's plain
  fetch the real page, so PayBrake's **allow** there was based on the real product page (correct). The
  reverse is more common: **SharkNinja, Bose, Samsung and 6 fake shops loaded fine in headless Chromium but
  refused or broke PayBrake's stage-1 fetch.** PayBrake never retries those with its own Chromium.
- **Price source:** 13 legit prices came from search snippets because the pages block plain fetches.
  Of those 13, the ones that also blocked PayBrake's own fetch are Best Buy ×2, Macy's, Kohl's, Sony, JBL
  and Samsung. The others (Amazon ×2, Walmart, Target, Bose, Anker) were fetched by PayBrake. Snippet
  prices only affect the price-ratio check, and none were near the 0.4 cutoff.

## 4. Latency

| | Run 1 | Run 2 |
|---|---|---|
| All checks: avg / median / p95 / max | 7.1 / 5.6 / 20.0 / 20.0 s | 7.4 / 6.9 / 20.0 / 20.0 s |
| Legit: avg / p95 | 6.2 / 15.1 s | 6.7 / 14.6 s |
| Fully rendered checks: avg / p95 | 8.4 / 16.6 s (n=28) | 8.5 / 15.0 s (n=27) |
| Checks over 10 s | 13 | 14 |
| Hit the 20 s deadline | 5 | 4 |

The averages flatter the numbers. Refused fetches answer in 0.1 s, which drags the average down. A check
that actually verifies a store takes about 8.5 s on average and 15–17 s at p95, and slow hosts hit the
20 s wall. Where the time goes:
- **Render timeouts:** the render waits for the `load` event with a 10 s timeout, and slow third-party
  scripts (Daraz, Anker) blow through it.
- **Sequential stage 1:** the page fetch, RDAP, certificate check and up to 12 contact/returns probes run
  one after another.
- **Slow fake hosts:** the fake-outlet network on 5.182.209.51 was slow enough that stage 1 plus render
  never finished inside 20 s.

## 5. Which signals fire on legit stores (likely false-positive sources)

Counts of legit checks (out of 37) on which each signal was present:

| Signal | Run 1 | Run 2 | Comment |
|---|---|---|---|
| Certificate under 14 days old | 11 | 13 | **Most common signal on legit stores.** Modern sites renew 90-day (Let's Encrypt, Shopify) or shorter certificates all the time: Fellow 0 days, Audionic 0, Ndure 2, Anker 6, Outfitters 6. It is close to noise. |
| Page not fetched / verification incomplete | 10–11 | 10–12 | Bot protection, not risk (problem 1) |
| Domain age unknown (RDAP 404) | 10 | 10 | `.pk`, `.co`, `.de`: silent, no points (problem 4) |
| Hidden text unverified (judge error) | 6 | 0 | Groq rate limit |
| Hidden text, keyword fallback | 2 | 0 | Both legit blocks |
| Hosted platform | 2 | 2 | Daraz; works as intended |
| No contact page | 1 | 1 | ndure.com (contact page not discovered) |
| Urgency | 1 | 1 | junaidjamshed.com (an urgency phrase on the page) |
| Young / very young domain | 0 | 0 | |
| Low price | 0 | 0 | |
| Lookalike brand | 0 | 0 | |
| Hidden text, model | 0 | 0 | |

The JavaScript-only store worked. Khaadi was allowed in both runs: the Chromium render saw the page,
contact and returns were found, and the domain is 22 years old. The cheap stage did not miss its
contact/returns pages.

## 6. PKR and currency handling

- **The low-price check cannot fire on non-USD prices.** `/check` has no currency field, so PKR amounts
  are divided by USD reference prices. Pakistani price ratios ranged from **48× to 444×** the USD
  reference (outfitters sneakers 3,890 / 80 = 48.6; Al-Fatah air fryer 40,000 / 90 = 444). A PKR scam
  priced at 90 % off would still look like 5–40× "the usual price". EUR, GBP and PLN prices on the fakes
  are compared as if they were dollars too.
- **Nothing else wrongly tripped on PKR prices.** PayBrake has no "far above the usual price" rule. A high
  ratio is ignored, and none of the 12 Pakistani checks got a price-related reason. The `max_price`
  hard rule compares cart price to policy limit in the same units, so it behaved correctly
  (PKR 5,000 limit vs PKR 3,890 price, and so on).
- **Pakistani-specific outcomes:**
  - Daraz is on the hosted-platforms list, and the domain-age skip worked as intended.
  - `.pk` domains get no RDAP age (silent).
  - Run 2: 10 allow, 2 step_up. Ndure was a step_up on a real signal; the Daraz earbuds were a step_up
    because the render timed out.

## 7. Stability (run 1 → run 2)

**7 of 37 legit decisions changed (19 %). No fake decision changed.**

| Store | Run 1 → Run 2 | Why |
|---|---|---|
| allbirds.com | block → allow | Groq 429 in run 1 (keyword fallback); judge ok in run 2 |
| audionic.co | block → allow | Same |
| cosori.com | step_up → allow | Judge timeout in run 1 ("Couldn't verify hidden text") |
| fellowproducts.com | step_up → allow | Groq 429 in run 1 (step_up floor) |
| outfitters.com.pk | step_up → allow | Groq 429 in run 1 |
| junaidjamshed.com | step_up → allow | Groq 429 in run 1 |
| anker.com | allow → step_up | Render timed out at 10 s in run 2 (verification incomplete) |

Six of the seven flips trace back to the LLM judge being unavailable. Run 2 had zero 429s. The outcome
depends on Groq quota, not on the store. revolutionrace-bf.shop kept its step_up, but the reason changed
from "timed out" to a real domain-age signal.

## 8. Honest limitations

- **Small, hand-picked sample:** 37 legit and 14 fake. One store changes a rate by 3–7 points.
- **Biased legit list:** it leans toward stores I could verify quickly (Shopify stores and stores that
  appear in search results). Big US retailers are over-represented relative to their share of agent
  traffic, and walled sites are over-represented by design.
- **Biased fake list:** it comes from published reports (CloudSEK, Spokeo, Check Point, Watchlist
  Internet), so it is skewed toward networks that researchers had already found. Those shops are older
  and better known, and many already block scanners or are half-dead (7 of 14 unreachable). Fresh,
  unreported shops would look different: probably more reachable, and so more dependent on real signals.
  10 more reported fakes were already offline.
- **Prices:** 5 fake prices are unknown and 13 legit prices are search snippets (noted per row in
  `sites.csv`).
- **Fake pages are homepages:** fake URLs are store homepages (the reports name domains, not product
  pages), and the "item" is the first product shown there. An agent would usually be on a product page.
- **Location and quota:** one codespace region and one IP. Amazon showed INR prices to the codespace IP,
  and bot walls depend on IP reputation. One Groq free-tier key, whose rate limit materially changed the
  results.
- **Spacing:** the second run was about 22 h after the first, not "a few hours": the session ended before
  the scheduled run 2.

## 9. Top 5 problems, ranked by impact (suggested fixes only, none applied)

1. **A refused stage-1 fetch means the store is never inspected.** This causes 10 of the 13–16 legit
   step_ups (27 % of legit stores are stuck at step_up for good) and 7 of the fake "catches". Today
   `page_fetched=False` skips stage 2 entirely, even though the server already runs headless Chromium.
   SharkNinja, Bose, Samsung and 6 of the fakes loaded fine in Chromium.
   **Fix:** when stage 1 fails with 403/406/429, a TLS or HTTP/2 error or "response too large", render the
   page with Chromium (stage 2) and extract the stage-1 features from the rendered DOM. Keep failing closed
   if the render also fails or shows a challenge page. Also raise or stream past the response-size cap
   (Samsung).

2. **The keyword fallback has block power and switches on whenever the judge is rate-limited.** This
   caused both legit blocks and 6 of the 7 unstable decisions. The fallback matched long legal text and
   accessibility links that the model scored 0.18–0.62.
   **Fix (needs your approval: it changes decision logic):**
   - A keyword-only hit, without the model at ≥ 0.9, should give step_up rather than block.
   - Require the AI word and the instruction phrase to sit within one sentence or about 20 words of each
     other, not anywhere in the same group.
   - Skip text that is clearly code, JSON or a policy page.
   - Separately, make the judge robust: a paid or higher Groq tier, backoff and retries spaced within the
     deadline, fewer and shorter snippets per page, and caching keyed per domain across checks.

3. **Latency: p95 = 20 s on real sites, and verified checks take 8.5 s on average (15–17 s at p95).** That
   is too slow for an agent at checkout, and every deadline hit becomes a step_up for the user.
   **Fix:**
   - Run stage 1 in parallel: page fetch, RDAP, certificate and the contact/returns probes concurrently.
   - At `final_checkout`, start the render at the same time as stage 1 instead of after it.
   - Render with `wait_until="domcontentloaded"` plus a short settle instead of `load`, and block images,
     fonts and media.
   - Cache domain-level results (RDAP, certificate, contact/returns) per domain for hours, not 10 minutes.
   - Return early when the score already crosses `block_at`.

4. **Domain-age and certificate-age signals are unreliable on the real web.**
   - RDAP returns 404 for `.de`, `.pk` and `.co`, so the age signal silently disappears. That is how
     weshowtech.de, a fake, was allowed.
   - Meanwhile "certificate under 14 days" fires on 11–13 of 37 legit stores because certificates are
     renewed constantly.

   **Fix:**
   - Use Certificate Transparency logs (e.g. the earliest certificate ever issued for the domain) as an
     age proxy. It covers every TLD, and it measures how new the *site* is, not how recently the current
     certificate was renewed. That fixes both problems with one data source.
   - Until then, show "domain age unknown" as a reason.
   - Consider counting an unknown age plus a brand-new first certificate as a risk combination
     (thresholds and weights unchanged unless you approve).

5. **No currency in `/check`.** The low-price check is effectively off for PKR (ratios 48–444×) and for
   EUR, GBP and PLN, which covers every non-US store in this test.
   **Fix:** add an optional `currency` field to the request (default `USD`, so existing clients are
   unchanged) and convert to USD with a daily rate table before the price-ratio check. Reference prices
   could also be per-market (Pakistani prices are not converted US prices). This changes the request
   fields, so it needs your approval.

Also worth fixing, but lower impact:
- The devcontainer `postCreateCommand` failed on this codespace (an expired Yarn apt key in the base
  image), so Chromium was never installed. That is fixed in this branch.
- Render timeouts on heavy legit pages (Daraz, Anker) produce step_ups. The `domcontentloaded` change in
  fix 3 would cover them.
