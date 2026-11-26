# PayBrake
A guard that checks an AI agent's purchase before it pays:
1) is the store real, 2) was the agent manipulated, 3) does the cart match the user's request.
Returns allow / step_up / block + plain-language reasons + a signed evidence record.

## Stack
Python 3.12, FastAPI, Postgres (Neon), Redis (Upstash), Playwright, LightGBM + SHAP, PyNaCl, Python MCP SDK.

## Rules
- An LLM never makes the final allow/block decision. Rules + model decide; the LLM only compiles policies and words explanations.
- Fake test stores use fictional brands only, served locally.
- Small, surgical changes. Don't refactor working code unless asked.
- Every decision must be logged to the evidence table.

## Layout
/paybrake (api, scanner, detector, client)  /testsites  /demo  /benchmark  /tests