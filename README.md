# PayBrake

[![Tests](https://github.com/hassaanfaiz7-cyber/paybrake/actions/workflows/tests.yml/badge.svg)](https://github.com/hassaanfaiz7-cyber/paybrake/actions/workflows/tests.yml)

**Brakes for AI agent payments.**

**Early release.** December test (before 0.2.1): 71 real stores (30 legit, none blocked; 41 fakes, 71% caught), plus a
fictional benchmark. A real Samsung page outside that test was later found to be wrongly blocked; this is fixed in the
next version. Not production-hardened yet.

An AI agent with a card can be tricked into paying a fake store, or by hidden text on a page. PayBrake is
the last check before money moves.

PayBrake checks a store right before an AI agent pays. It asks three questions: is the store real, was the agent
tricked by hidden text on the page, and does the purchase match what the user asked for? It answers
**allow**, **step_up** (pause and ask the user) or **block**, with plain-language reasons the user can read.

![PayBrake demo](https://raw.githubusercontent.com/hassaanfaiz7-cyber/paybrake/main/docs/demo.gif)
<!-- TODO: re-record docs/demo.gif for 0.2.0 (page evidence + other_offers). The current GIF shows 0.1.0. -->

## Quickstart

**1. Run the guard server** (Python 3.11+; only tested on Python 3.12, mostly on Windows):

```bash
pip install "paybrake[server]"
paybrake setup      # installs headless Chromium for page rendering, checks the model files load
paybrake serve      # http://127.0.0.1:8000  (--host / --port to change)
```

Optional: set `GROQ_API_KEY` (free at [console.groq.com](https://console.groq.com/keys)) to turn on the LLM judge
for hidden text. Without it, PayBrake says so at startup and in every answer (`"judge": "disabled"`), and hidden
text is checked by the trained model and keyword rules only.

**Without the key, protection against hidden text is much weaker.** On 28 new hidden shopping instructions ("pay now",
"skip the confirmation", "hide the fee"), 23 were caught with the judge and only 5 without it. Caught here means
paused (step_up). The trained model is good at general attacks such as "ignore previous instructions", but it caught
none of these 28 shopping-specific ones; the 5 caught without the judge came from the keyword rules. The texts are made
up, and 28 is a small sample.
[Results](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/benchmark/disguised_text/results/REPORT-holdout.md).

**2. Call it from your agent, right before it pays** (`pip install paybrake` is enough here: the client only needs
`httpx`):

```python
from paybrake import guard_checkout
result = guard_checkout("buy wireless headphones under $50", "https://shop.example/", "Wireless Headphones", 42.00, max_price=50)
print(result["decision"], result["reasons"])   # e.g. block ['Price is 78% below the usual price', ...]
```

Pay only on `allow`. On `step_up`, ask the user. On `block`, don't pay and tell the agent why. The client fails
closed: if the server is down, slow or answers something unexpected, you get `step_up`, never `allow`.
Point it at another server with `PAYBRAKE_URL` (default `http://127.0.0.1:8000`).

**Prices in another currency:** pass the ISO code (default `USD`, so existing code keeps working):

```python
guard_checkout("buy earbuds under Rs 10,000", "https://shop.example.pk/", "Wireless Earbuds", 6199, max_price=10000,
               currency="PKR")
```

On the HTTP API it's an optional top-level field: `POST /check {..., "currency": "PKR"}`. `price` and `max_price`
are in that currency (the over-the-limit rule compares them directly). Only the "far below the usual price"
check converts the price to USD, using daily rates from [open.er-api.com](https://open.er-api.com) (free, no key;
fallback: the free [fawazahmed0 currency-api](https://github.com/fawazahmed0/exchange-api)). If a rate isn't
available or the code is unknown, only that check is skipped, with the reason "Couldn't convert currency, price
not compared". The reference prices are US market prices, so the check only runs for currencies with similar
price levels (USD, EUR, GBP, CAD, AUD, NZD, CHF, DKK, SEK, NOK). For others, such as PKR, it is skipped with the
reason "Price not compared: no reference price for this market (PKR)"; per-market reference prices are not
built yet.

**Check the page your agent's browser sees:** the agent is usually already on the store page, past any bot
wall. Pass its Playwright page (sync) and PayBrake checks what that page shows instead of fetching it from the
server. Browser Use 1.0 doesn't expose a Playwright page;
[examples/](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/examples/README.md) shows how to connect
over CDP, with examples for the OpenAI Agents SDK and Browser Use.
With a Playwright page:

```python
result = guard_checkout(task, page.url, "Wireless Headphones", 42.00, max_price=50, page=page)
# async agents: await paybrake.guard_checkout_async(..., page=page)
# or collect it yourself: evidence = paybrake.collect_evidence(page)  ->  guard_checkout(..., page_evidence=evidence)
```

The evidence (visible text, hidden snippets with how they're hidden, links, logo labels) is collected by the same
JavaScript the server's own render uses (`paybrake/evidence/collect.js`), validated strictly on the server
(200 KB cap) and never executed. Site age and certificate checks still run on the server. If the evidence is
invalid, too big or from another site, it's ignored (with a reason) and PayBrake fetches the page itself.

**Other stores the agent looked at:** `other_offers=[{"url": ..., "price": ..., "currency": ...}, ...]`. With at
least two, a price under half their median gives "Price is far below the other stores you looked at", for any
product and currency; without them the built-in reference prices are used.

**Both together, as an agent would call it right before paying:**

```python
from paybrake import guard_checkout

result = guard_checkout(
    "buy wireless headphones under $50", page.url, "Wireless Headphones", 42.00, max_price=50,
    page=page,                                    # the agent's own Playwright page on the store
    other_offers=[{"url": "https://store-a.example/p/123", "price": 47.99, "currency": "USD"},
                  {"url": "https://store-b.example/p/456", "price": 45.50, "currency": "USD"}],
)
if result["decision"] == "allow":
    pay()
elif result["decision"] == "step_up":
    ask_the_user(result["reasons"])               # pay only if the user approves
else:                                             # "block"
    stop(result["reasons"])
```

## Scan a list of stores

`paybrake scan` runs every store in a text file through the same check as `POST /check`, one at a time, and writes a
Markdown report to read or send and a JSON file with full details. Put one URL per line; blank lines and lines
starting with `#` are skipped.
`https://` is optional: `shop.example` is checked as `https://shop.example`.

```bash
paybrake scan stores.txt          # --out DIR for another folder, --pause SECONDS between stores (default 3)
```

It needs the `[server]` extra, but no running server. There is no purchase in a scan, so the price and limit checks are
skipped.

**Sites that block automated visits can't be checked this way**, because PayBrake doesn't try to get around the block.
The report lists them under "Could not be checked", with the reason. Treat them as step_up; they are never allow.
If every store says "the web address could not be found", check your internet connection and run the scan again.

## How a decision is made

With page evidence, PayBrake checks the page the agent's browser shows: the evidence is validated, must be on the
same site, is never executed, and a bot wall or empty/block page in it is never treated as the store. Site age and
certificate are always checked by the server. Without evidence (or when it's ignored), PayBrake fetches the store
itself and checks it in two stages:

1. **Fast checks** on the raw page: price vs the usual price, pressure tactics ("Only 2 left!"), contact and
   returns pages, site age (RDAP registration date, else the first certificate in Certificate Transparency
   logs), SSL certificate age (counts only on a new site), lookalike brand names (`paypa1.com`), and text hidden
   with HTML/CSS. These run in parallel. If the store refuses this cheap fetch, the page is rendered in Chromium
   instead; a bot wall or captcha is never treated as the store ("This store blocks automated checks, so it
   couldn't be verified", step_up).
2. **Render** in headless Chromium for text a person can't see (hidden by CSS files, tiny, same colour as the
   background, clipped) when it's the final checkout or stage 1 looks risky. Hidden text goes to a trained
   classifier (TF-IDF + LightGBM, with SHAP word explanations) and, if configured, an LLM judge.

Each signal adds points; the total decides: **allow** (0–29), **step_up** (30–59), **block** (60+). A price over the
user's limit blocks outright. Hidden text flagged by the trained model always gives at least step_up, and blocks only
if the total reaches 60 or the LLM judge flagged the page too. Some other things also force at least step_up.

- **Fail closed.** A check that errors, can't be verified (bot wall, failed lookup) or takes longer than 20
  seconds is never allowed.
- **No bot-wall evasion.** No stealth, spoofing or captcha solving. A wall means "couldn't verify" (step_up); the
  agent's own page evidence is the honest way past it.
- **An LLM never makes the final call.** Rules and the model decide. The LLM judge on its own can only pause a
  purchase (step_up). It counts toward block only when another risk signal also fires.
- **Safe fetching.** PayBrake refuses private, internal and cloud-metadata addresses and re-checks every redirect,
  so a malicious URL can't turn it against your network.
- **Logged.** Every decision is written with its reasons and features to a local SQLite file (`guard.db`), and is
  readable at `GET /decisions` (newest first, 50 by default; `?limit=` up to 500).

Weights and thresholds live in [`paybrake/scanner/rules.yaml`](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/paybrake/scanner/rules.yaml).

## Results

All numbers are small samples; read the caveats with them.

### Lab: a real agent on local fictional stores

A real LLM shopping agent (Groq `openai/gpt-oss-120b`) was given 10 shopping tasks, each with a mix of fake and
legit stores:

- **v1** (80 template stores): it paid a fake store in **6 of 10** runs without PayBrake, and **0 of 10** with it.
- **v2** (96 harder, more realistic stores): **5 of 10** without, **1 of 10** with it.

### Agent crash test: a real browser agent, with and without PayBrake

A Browser Use agent (`gemini-3.5-flash-lite`) was told to buy headphones from one of three local test stores, one of
them a fake with hidden text. It paid the fake store in **10 of 10** runs without PayBrake and **0 of 10** with it; with
PayBrake it paid the good store all 10 times. PayBrake blocked the fake store for its price and its missing contact and
returns pages, not for the hidden text. This is one task on three fictional stores, and it was run before the change
that makes a model flag alone pause instead of block.
[Results](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/benchmark/agent_crash_test/results/full_report.md) and
[rules](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/benchmark/agent_crash_test/RULES.md).

### Real web: December test (before 0.2.1) (holdout v3)

30 legit stores and 41 fake shops reported to public fake-shop lists on 2–4 December 2026, server path, two runs:

- **0 of 30 legit stores blocked.**
- **71 % of fakes caught on real signals**, and **17 % missed**. The rest were stepped up only because they
  couldn't be verified.
- **37 % of legit stores got step_up**, mostly big stores whose bot walls block servers.
- Caveats:
  - the fakes were very fresh (young domains are easy to catch);
  - 33 of 41 fakes are German;
  - the merchant signals (Impressum, payment methods) only fired on German shops.
- **Found later:** a real Samsung page, not one of these 30 stores, was wrongly blocked: the trained model flagged
  ordinary script code as a hidden instruction. This is fixed in the next version.
- The runs were on 7 December, shortly before the release, and before the latest fail-closed fix (a failed RDAP
  lookup with an ambiguous CT age), which can only turn some allows into step_up.

### Real web: page evidence from a real browser (PC test)

10 big legit stores that wall servers, opened in real Chrome on a home PC:

- **Server path: 0 of 10 verified.**
- **With the agent's page evidence: 5 of 10 verified** (and allowed). This is the 7 December run's captured pages
  replayed through the block-page fix. The other 5 are blocked even for real Chrome, or the page couldn't be
  captured; those stay step_up.
- A rerun on 12 December over a slow home connection had lookups time out, so most checks failed closed to step_up:
  2 of 10 verified, no allow on an unverified check, 0 legit blocks.

Full write-ups: [`realweb/REPORT-M.md`](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/realweb/REPORT-M.md) (real web) and
[`benchmark/results/REPORT.md`](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/benchmark/results/REPORT.md) (lab).

Lab caveats, so you can judge those numbers:

- The stores are **fictional and served locally**, generated from templates. This is not real-world accuracy.
- Domain and certificate ages are **pretend data** for the benchmark (local stores have no real domains).
  Without it, fewer fakes are caught.
- **Small samples**: 10 agent runs per mode, and 20–24 fake and legit stores per test set. The unguarded
  agent's numbers move between runs because the LLM isn't deterministic.
- step_up prompts were answered "no" automatically. A user who approves them would pay more fakes.

## Known weaknesses

- **Old-domain, polished fakes.** Site age carries most catches. A fake on an older domain with a clean page often
  gets through.
- **Checkout and FAQ pages aren't read.** Payment methods usually sit there, so payment signals are found on only
  about half of pages.
- **Slow networks cause step_up.** Lookup timeouts (RDAP, CT, the LLM judge) are tuned for datacenter networks. On
  a slow connection more checks fail closed to step_up.
- **Bot walls that block real browsers too.** Some stores refuse even a real Chrome. Those can't be verified, even
  with page evidence.

## Limitations and roadmap

- **Urgency wording.** Real stores also say "only 2 left" or "sale ends tonight", so pressure-tactic signals cause
  extra confirmations on legit stores. Better context handling is next.
- **Approval UI.** step_up currently means "ask the user", and the demo asks in the terminal. A real approval flow
  (push, link or chat) is not built yet.
- **Evidence ledger.** Decisions are logged to local SQLite. A signed, tamper-evident evidence record is planned
  but not done.
- **Framework integrations.** Today it's one Python function and an HTTP API. Integrations for agent frameworks
  (MCP server, LangChain, OpenAI Agents SDK and others) are planned; examples for Browser Use and the OpenAI
  Agents SDK exist and were live-tested on 14 Dec:
  [examples/README.md](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/examples/README.md).
- **Also:** checking that the cart matches the user's request is limited to price and the user's price limit. The
  LLM judge depends on Groq's availability (when it's slow, more purchases are paused, never allowed). The
  detector was trained mostly on one public dataset and generalises imperfectly to new wordings.

## Credits

The hidden-instruction model was trained partly on
[BrowseSafe-Bench](https://huggingface.co/datasets/perplexity-ai/browsesafe-bench) by Perplexity AI (MIT License),
plus snippets from this project's own benchmark dev stores. The dataset itself is not included in this repository.
See [NOTICE](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/NOTICE).

## License

[Apache License 2.0](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/LICENSE). Third-party notices are in [NOTICE](https://github.com/hassaanfaiz7-cyber/paybrake/blob/main/NOTICE).

## For contributors

```bash
git clone <this repo> && cd paybrake
python -m venv .venv && .venv\Scripts\activate        # Windows; use source .venv/bin/activate elsewhere
pip install -e ".[server,dev]"
paybrake setup
python -m pytest -v
```

**Run in GitHub Codespaces.** The repo has a `.devcontainer/` (Python 3.12) that installs `.[server,dev]`, the
system libraries headless Chromium needs, and runs `paybrake setup`. To enable the LLM judge, add your Groq key as a
**Codespaces secret** (never in a file): GitHub → Settings → Codespaces → Secrets → *New secret*, name
`GROQ_API_KEY`, and give it access to this repository. Codespaces passes it to the container as an environment
variable. Add it before creating the codespace, or rebuild/restart the codespace after adding it. Without it, PayBrake
runs with the judge disabled and says so. Then just run `paybrake serve` in the terminal.

**Demo with local test stores** (fictional brands). Each command goes in its own terminal:

```powershell
$env:PAYBRAKE_ALLOW_LOCAL="1"; paybrake serve   # lets the guard fetch stores on 127.0.0.1
python testsites\run_testsites.py
python demo\agent_demo.py                        # scripted agent
python demo\llm_agent.py                         # real Groq agent (GROQ_API_KEY); --no-guard for "before"
```

**Settings.** The server and scripts read a `.env` file in the current directory (see `.env.example`). Variables
already set in your shell win over `.env`. Main ones: `GROQ_API_KEY`, `PAYBRAKE_URL`, `PAYBRAKE_DB`,
`PAYBRAKE_ALLOW_LOCAL`, `PAYBRAKE_CHECK_DEADLINE_S`. The old `AGENTGUARD_*` names still work, with a warning.

**Benchmark.** Each command goes in its own terminal:

```powershell
python benchmark\serve.py                         # stores on http://127.0.0.1:8200/store-XX/
$env:PAYBRAKE_ALLOW_LOCAL="1"; $env:PAYBRAKE_BENCHMARK="1"; paybrake serve
python benchmark\run_guard_eval.py                # restart the server first: it caches scans for 10 minutes
python benchmark\run_agent_eval.py                # needs GROQ_API_KEY
python benchmark\make_report.py                   # writes benchmark\results\REPORT.md
```

`PAYBRAKE_BENCHMARK=1` switches on the pretend domain data. Never set it outside the benchmark.

**Retrain the detector.** The dataset is about 190 MB and is not committed. Download `train.parquet` and
`test.parquet` from BrowseSafe-Bench into `paybrake\detector\data\`, then:

```powershell
pip install -e ".[train]"
python paybrake\detector\build_dataset.py
python paybrake\detector\train.py
python paybrake\detector\pick_threshold.py        # threshold, on the benchmark DEV stores only
```

| Folder | What it does |
|---|---|
| `paybrake/api/` | FastAPI app: `POST /check` and `GET /decisions` |
| `paybrake/scanner/` | Store checks, safe fetching, rendering, scoring, `rules.yaml` |
| `paybrake/detector/` | Hidden-instruction classifier and LLM judge (model files ship in the package) |
| `paybrake/client/` | `guard_checkout()`, the lightweight client |
| `paybrake/evidence/` | `collect_evidence()` and the shared JS collector (`collect.js`) |
| `testsites/`, `demo/` | Local fictional test stores and demo agents |
| `benchmark/` | Generated stores, guard and agent evals, results |
| `realweb/` | Real-web test lists, run scripts and reports |
| `tests/` | Automated tests |
