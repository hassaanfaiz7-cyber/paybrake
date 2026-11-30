# Part K: real-web test

Goal: find out how PayBrake behaves on **real stores on the live internet**, using real domain age, real certificates, real pages, and no fixtures. The most important number is how often it **wrongly blocks or pauses legit stores**. This is a measurement, not a tuning pass.

## Ground rules

- **Run this in GitHub Codespaces, not on my PC.** My internet is about 30 KB/s, so real pages would time out and measure my connection instead of PayBrake.
- Production mode: no `PAYBRAKE_BENCHMARK`, no domain fixtures, and no `ALLOW_LOCAL`. Real RDAP and real certificate lookups.
- Don't change weights, thresholds or detection logic. If something looks badly wrong, report it with evidence and a suggested fix, and don't apply it.
- **Safety with scam sites:** headless browser only. Never submit forms, click buy, download files or enter any data. One visit per URL. Skip anything flagged as malware or phishing; we only want fake *shops*.
- Be polite: one check per site, a few seconds between checks, no crawling.
- Commit the code and results to a new branch `part-k-realweb`, not main. Never commit API keys (use Codespaces secrets for GROQ_API_KEY).

## Step 0: Codespaces setup

Create a `.devcontainer/devcontainer.json` for Python 3.12 that installs `.[server]` and runs `paybrake setup`. Note in the README how GROQ_API_KEY is added as a Codespaces secret. Commit to the branch.

## Step 1: build the test list (`realweb/sites.csv`)

Columns: `url, item, price, currency, max_price, label (legit/fake), category, source, notes`. Use **product pages**, with the listed price as the agent would see it. Prefer products in the 8 categories that have reference prices (wireless headphones, earbuds, smartwatch, power bank, bluetooth speaker, sneakers, perfume, air fryer) so the price check is actually exercised. Also include a few products outside those categories.

**Legit (about 40):**
- Big retailers (Amazon, Best Buy, Walmart, Target, and similar). Some will block bots; that's a finding too.
- Well-known brands' own stores (Sony, JBL, Anker, Nike, and similar).
- Small, real Shopify stores with normal prices (hosted platform, often young-looking).
- Pakistani stores (Daraz, Khaadi, Outfitters, Telemart, and similar), with prices in PKR. Set max_price sensibly in PKR.
- Real sale and clearance prices where you can find them.

**Fake (as many as you can verify, aim for 15-20):** fake shops reported in the last few weeks (scam-report sites, r/Scams posts, consumer-protection warnings, news about fake-store waves). Record the source link for each in `source`. Many will already be offline (fake stores die fast), so record dead ones as `dead` and don't count them.

Show me the list (counts per group) before running.

## Step 2: run

- Start `paybrake serve` in the codespace and wait for warm-up.
- Run every URL through `/check` with `final_checkout: true`. Save the full JSON responses to `realweb/results.json`, plus a short per-site page note (title, final URL after redirects, whether a bot wall or captcha appeared).
- Run the whole list twice, the second time a few hours later if possible, to see if decisions are stable.

## Step 3: report (`realweb/REPORT.md`)

- **Legit stores:** allow / step_up / block counts, broken down by group (big retailer, brand store, small Shopify, Pakistani). **List every legit block and every legit step_up** with the full reasons.
- **Fake stores:** caught (block or step_up) vs allowed, and block vs step_up. List every miss with reasons.
- **Errors and bot walls:** how many sites refused the headless browser (Cloudflare, captcha, 403), and what PayBrake answered (it should be step_up, never allow).
- Latency avg/p95, and how many hit the 20 s deadline.
- Which signals fired most on legit stores (these are the likely false-positive sources): price, domain age, certificate age, hosted platform, contact/returns, urgency, hidden text, lookalike.
- PKR/currency handling: did the price checks behave sensibly on Pakistani stores?
- Stability: decisions that changed between run 1 and run 2.
- Honest limitations: small sample, hand-picked sites, a fake list biased toward reported scams.
- **Top 5 problems ranked by impact, each with a suggested fix** (suggestions only).

## Done when

Branch `part-k-realweb` is pushed with the devcontainer, sites.csv, results and REPORT.md, and I've got a short summary: the legit false-block rate, the legit step_up rate, the fake catch rate, the bot-wall rate, and the top 5 problems.
