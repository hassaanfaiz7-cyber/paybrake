# PayBrake
Brakes for AI agent payments. A guard that checks an AI agent's purchase right before it pays:
1) is the store real, 2) was the agent manipulated (e.g. by hidden text), 3) does the cart match the user's request.
Returns allow / step_up / block + plain-language reasons, and logs every decision as an evidence record.

## Stack
- Python 3.12 (package supports >= 3.10), pip package `paybrake` (base = httpx client; `[server]` extra = the guard)
- FastAPI + uvicorn: `POST /check`, `GET /decisions`; CLI `paybrake serve` / `paybrake setup`
- SQLite: decision/evidence log (`guard.db`), LLM judge verdict cache (`judge_cache.db`), CT site-age cache (`ct_cache.db`)
- httpx + BeautifulSoup (SSRF-safe fetch, stage 1) and Playwright headless Chromium (render, stage 2)
- Hidden-instruction model: TF-IDF + LightGBM, SHAP-style word explanations (via LightGBM pred_contrib)
- LLM judge: Groq `openai/gpt-oss-20b` via the OpenAI SDK; optional (needs GROQ_API_KEY)
- Site age: RDAP (stops at the registrable domain, bundled Public Suffix List) + SSLMate CT Search (SSLMATE_API_KEY)
- Weights, thresholds and judge settings: `paybrake/scanner/rules.yaml`
- Planned, not built: Postgres, Redis, a signed (PyNaCl) evidence ledger, an MCP server / framework integrations
  (examples live on the `examples` branch)

## Architecture (how a /check is decided)
- **Two paths to the page:**
  - Server path: PayBrake fetches the store itself (SSRF-safe).
  - page_evidence path: the agent sends what its own browser shows (`paybrake.collect_evidence(page)`, or
    `guard_checkout(..., page=page)`). The evidence is validated strictly (schema, 200 KB) and must be on the same
    registrable domain, or it's ignored with a reason and the server path runs.
  - Evidence that is a bot wall / block page, or has under 80 visible words and no price, is not verified.
  - One JS collector (`paybrake/evidence/collect.js`) serves both the SDK and the server render.
- **Two-stage scan (server path):**
  - Stage 1, in parallel: fetch, contact/returns probes, RDAP + CT site age, TLS certificate age, lookalike name,
    price vs reference, urgency, merchant signals.
  - Render fallback: if the cheap fetch is refused, Chromium renders the page. A bot wall is never treated as the
    store; it gives step_up.
  - Stage 2: a Chromium render for hidden text at final checkout or when stage 1 looks risky. Early return once
    stage 1 reaches block_at.
- **Site age:** RDAP date, else the first certificate in CT logs.
  - A CT lower bound of 30–89 days is ambiguous, so the age stays unknown.
  - A failed RDAP lookup without a clear CT age marks the check incomplete (step_up).
  - A new certificate counts only on a new site.
  - Domain checks are cached in memory for 12 h; CT answers are cached on disk.
- **Merchant signals:** prepay-only or crypto/gift-card-only payment; EU/German shops without an Impressum, or
  without a register/VAT ID; a company with only free-mail or mobile contacts.
- **other_offers:** prices the agent saw elsewhere. With 2 or more usable offers, a price under 50 % of their
  median is a signal, and it replaces the reference-price check.
- **Hidden text:** classified by the trained model. The LLM judge is asked too, and a judge flag counts only when a
  second, independent call agrees (double-check). Keyword rules are the fallback when the model can't load.
- **Points bands:** total score **0–29 allow, 30–59 step_up, 60+ block**. A confident model flag on hidden
  instructions and a price over the user's limit block outright. Unverified checks are at least step_up.

## Rules
- An LLM never makes the final allow/block call. Rules + the model decide; the LLM only gives a verdict as one input
  and words explanations.
- The LLM judge alone can only cause step_up. It counts toward block only when another risk signal also fires.
- Fail closed: an error, a timeout (20 s server deadline; the client waits 30 s), an unverified check, a failed
  lookup or an unreachable guard is never allow.
- No bot-wall evasion: no stealth, spoofing or captcha solving. A wall means "couldn't verify" (step_up).
- No Groq key = judge explicitly disabled (startup warning + `"judge": "disabled"` in responses), never silent.
- Every decision must be logged to the evidence table.
- Don't change the /check request/response fields, weights or thresholds without asking.
- Fake test stores use fictional brands only, served locally. Benchmark v1/v2 store sets are frozen; never put
  test-store text into prompts, examples, tests or training data.
- Never print, log or commit API keys; `.env` stays git-ignored.
- Small, surgical changes. Don't refactor working code unless asked.

## Workflow
- One branch per part (`part-k-realweb`, `part-l`, `part-m`, ...); merge into `main` with `--no-ff`, only after
  the full test suite passes on the branch and again on main.
- Tests: `.venv\Scripts\python -m pytest -q tests` (about 11 minutes; some tests start Chromium).
- Real-web runs and their write-ups live in `realweb/` (`TASK-*.md`, `REPORT-*.md`). Raw local results files such as
  `realweb/evidence_local_results*.json` aren't committed.
- `tasks/` is git-ignored (task notes, MORNING.md).
- Releases: bump the version in `pyproject.toml` and `paybrake/__init__.py`, add a `CHANGELOG.md` entry, then
  `python -m build` and `twine check dist/*`. Uploading to PyPI is done by hand.

## Layout
/paybrake (api, scanner, detector, evidence, client, cli.py, env.py)  /testsites  /demo  /benchmark  /realweb  /tests
