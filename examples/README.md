# Framework examples

Each example puts PayBrake right before the agent pays. It sends the agent's own page as evidence, plus the prices
the agent saw at other stores (`other_offers`), and acts on the answer:

- **allow**: pay.
- **step_up**: ask the user, in plain code (`input()`). The model never approves its own purchase.
- **block**: don't pay; stop and tell the user why.

The user's request and price limit are set in code, not by the model. Start the guard first, in its own terminal:

```bash
pip install "paybrake[server]" && paybrake setup && paybrake serve
```

**Requirements** (the versions these examples were run with, end to end):

```bash
pip install "openai-agents==0.27.0"                                    # OpenAI Agents SDK example
pip install "browser-use==1.0.12" "pydantic-ai-slim[groq]==2.66.0"     # Browser Use example (groq extra: Groq only)
playwright install chromium                                            # Playwright 1.65
```

**Settings** (env vars, read by both examples):
- `LLM_PROVIDER`: `openai` (default, needs `OPENAI_API_KEY`) or `groq` (needs `GROQ_API_KEY`).
- `LLM_MODEL`: the model (Groq default: `openai/gpt-oss-120b`).
- `STORE_URL`: the store to shop at. `USER_REQUEST`: replaces the default request (which also asks the agent to
  compare other stores).
- `HEADLESS=1`: no visible browser.

| File | Framework | How the page reaches PayBrake |
|---|---|---|
| `openai_agents_example.py` | [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) | The agent browses with a Playwright page (`open_store` tool). The `buy` tool sends that page to PayBrake, and the order is placed in code only on allow or an approved step_up. |
| `browser_use_example.py` | [Browser Use](https://docs.browser-use.com) 1.0 | Browser Use 1.0 tools don't get the page. The script starts Chrome itself with a debugging port, Browser Use drives it via `Browser(cdp_url=...)`, and the `pay_for_item` action reads the agent's tab through Playwright on the same Chrome. |

**Only the tool can pay (hard gate).** Both examples work this way. The agent never holds card details. Paying
is one tool your code controls (`buy`, `pay_for_item`): it asks PayBrake, then pays in code only on allow or a
user-approved step_up. In the Browser Use example, the agent's browser also refuses form posts and other non-GET
requests (`refuse_submissions`), so the store's own checkout button can't place an order. The agent can still skip
the tool. Then nothing gets paid, which is the safe way to fail.

**Limits of the browser guard.**
- It stops the agent's browser from submitting, not the agent. Browser Use 1.0 also runs Python, so an agent could
  send HTTP requests itself. What stops it from paying there is that it has no card details and no logged-in
  payment account: keep it that way (fresh profile, no saved cards, no `sensitive_data` with payment data).
- It refuses every non-GET request, so sites that search or log in with POST won't work in the agent's browser.
- A purchase made by a plain link (GET) isn't caught. That's rare, and it would still need a saved payment
  method, which this browser doesn't have.
- It covers the browser context the example starts (all its tabs, frames and pop-ups). A new browser context the
  agent creates over raw CDP isn't covered.

**Status.**
- Both are tested with the framework mocked (`tests/test_examples.py`): the right page and offers are sent, and
  money moves only on allow or an approved step_up.
- Run end to end on 2026-12-13 against the local test stores with Groq models (fake store: block, no payment;
  real store: allow; pressure-tactics store: step_up), twice each:
  - OpenAI Agents SDK (`openai/gpt-oss-120b`): 6/6 as expected; payment only on allow; the agent's page was the
    evidence every time.
  - Browser Use: Playwright does see the tab Browser Use opens over CDP. When the check ran, the evidence was
    that tab (same URL and word count as the agent's page), and the guard used it. If the store tab isn't open,
    no page is sent and the guard fetches the store itself.
  - Browser Use with Groq's models (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`), with the earlier soft gate (a
    `paybrake_check` tool that only answered PAY / DO NOT PAY): the model never called it on its own, once
    clicked the store's cart button without it, and runs often ended early on malformed tool calls. This is why
    the example is now a hard gate. The hard-gate version is tested with the agent mocked (a real browser, the
    real guard and the local stores), and live on 14 Dec (below).
  - Live test 14 Dec (hard gate, `openai/gpt-oss-120b` on Groq): AudioHouse allow, paid through `pay_for_item`.
    SoundMart block, not paid. BeatBazaar step_up, declined by the user, not paid. In all three the agent called
    `pay_for_item`, never clicked a store button, and the agent's tab was the evidence. In 3 other runs the
    agent failed before buying: gpt-oss-120b on Groq sometimes writes tool calls as text and the run ends
    early; nothing is paid (safe failure).
  - Groq's models here are text-only, so the example turns screenshots off (`use_vision=False`) for Groq.
