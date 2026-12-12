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
- Neither has been run end to end against a live model and a real store yet.
- The Browser Use example is written against the documented 1.0 API (`Tools`, `@tools.action`,
  `Browser(cdp_url=...)`). Whether Playwright sees the tabs Browser Use opens over CDP hasn't been verified.
