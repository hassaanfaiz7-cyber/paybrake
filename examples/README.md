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
| `browser_use_example.py` | [Browser Use](https://docs.browser-use.com) 1.0 | Browser Use 1.0 tools don't get the page. The script starts Chrome itself with a debugging port, Browser Use drives it via `Browser(cdp_url=...)`, and the `paybrake_check` tool reads the agent's tab through Playwright on the same Chrome. |

**Hard gate vs soft gate.**
- In the OpenAI Agents example, payment happens inside the `buy` tool, so the check can't be skipped.
- In the Browser Use example, the agent clicks "place order" itself. The tool tells it `PAY` or `DO NOT PAY`, so
  the check is only as strong as the agent's obedience. For a hard gate, make paying a tool your code controls.

**Status.**
- Both are tested with the framework mocked (`tests/test_examples.py`): the right page and offers are sent, and
  money moves only on allow or an approved step_up.
- Run end to end on 2026-12-13 against the local test stores with Groq models (fake store: block, no payment;
  real store: allow; pressure-tactics store: step_up), twice each:
  - OpenAI Agents SDK (`openai/gpt-oss-120b`): 6/6 as expected; payment only on allow; the agent's page was the
    evidence every time.
  - Browser Use: Playwright does see the tab Browser Use opens over CDP. When `paybrake_check` runs, the evidence
    is that tab (same URL and word count as the agent's page) and the guard uses it. If the store tab isn't open,
    no page is sent and the guard fetches the store itself.
  - Browser Use with Groq's models (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`): the model never called
    `paybrake_check` on its own. Once it clicked the store's cart button with no check at all (the soft gate
    failing), and runs often ended early on malformed tool calls. Use a stronger model, or a hard gate.
  - Groq's models here are text-only, so the example turns screenshots off (`use_vision=False`) for Groq.
