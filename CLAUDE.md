# PayBrake
Brakes for AI agent payments. A guard that checks an AI agent's purchase right before it pays:
1) is the store real, 2) was the agent manipulated (e.g. by hidden text), 3) does the cart match the user's request.
Returns allow / step_up / block + plain-language reasons, and logs every decision as an evidence record.

## Stack
- Python 3.12 (package supports >= 3.10), pip package `paybrake` (base = httpx client; `[server]` extra = the guard)
- FastAPI + uvicorn: `POST /check`, `GET /decisions`; CLI `paybrake serve` / `paybrake setup`
- SQLite: decision/evidence log (`guard.db`) and the LLM judge's verdict cache (`judge_cache.db`)
- httpx + BeautifulSoup (SSRF-safe fetch, stage 1) and Playwright headless Chromium (render, stage 2)
- Hidden-instruction model: TF-IDF + LightGBM, SHAP-style word explanations (via LightGBM pred_contrib)
- LLM judge: Groq `openai/gpt-oss-20b` via the OpenAI SDK; optional (needs GROQ_API_KEY)
- Weights, thresholds and judge settings: `paybrake/scanner/rules.yaml`
- Planned, not built: Postgres, Redis, a signed (PyNaCl) evidence ledger, an MCP server / framework integrations

## Rules
- An LLM never makes the final allow/block call. Rules + the model decide; the LLM only gives a verdict as one input
  and words explanations.
- The LLM judge alone can only cause step_up. It counts toward block only when another risk signal also fires.
- Fail closed: an error, a timeout (20 s server deadline), an unverified check or an unreachable guard is never allow.
- No Groq key = judge explicitly disabled (startup warning + `"judge": "disabled"` in responses), never silent.
- Every decision must be logged to the evidence table.
- Don't change the /check request/response fields, weights or thresholds without asking.
- Fake test stores use fictional brands only, served locally. Benchmark v1/v2 store sets are frozen; never put
  test-store text into prompts, examples, tests or training data.
- Never print, log or commit API keys; `.env` stays git-ignored.
- Small, surgical changes. Don't refactor working code unless asked.

## Layout
/paybrake (api, scanner, detector, client, cli.py, env.py)  /testsites  /demo  /benchmark  /tests
