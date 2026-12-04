# Running costs (Phase 2: real AI models)

_Estimate made 2026-12-04. Prices change; the table the system actually uses is `services/api/app/pricing.py`._

## 1. Prices (USD per 1 million tokens)

| Model | Used by | Input | Cached input | Output |
|---|---|---|---|---|
| Claude Opus 5.5 | Director (planning) | $4.00 | $0.20 | $20.00 |
| Claude Sonnet 5.5 | Research, QA | $2.00 | $0.10 | $10.00 |
| Claude Haiku 5.5 | (option for simple steps) | $0.10 | $0.01 | $0.50 |
| GPT-6.2 Sol | Strategy (proposed) | $2.00 | $0.10 | $10.00 |
| GPT-6.1 Terra | Strategy (cheaper option) | $1.00 | $0.05 | $5.00 |
| Claude Code (local) | Developer | included in the founder's Claude subscription: no API bill | | |

Sources: OpenAI: https://developers.openai.com/api/docs/pricing (standard tier, ≤272K context). Anthropic: Claude API pricing table.
A token is roughly ¾ of a word; 1 million tokens is about 750,000 words.

## 2. Cost of one founder request

Typical request: Director plan, Research, Developer build, QA review. Assume half of the requests also use Strategy and 30% need one QA rework round.

| Step | Model | Tokens in / out (assumed) | Cost |
|---|---|---|---|
| Plan | Opus 5.5 | 3,000 / 4,000 (incl. thinking) | $0.092 |
| Strategy (50% of requests) | GPT-6.2 Sol | 4,000 / 3,000 | $0.019 |
| Research | Sonnet 5.5 | 5,000 / 4,000 | $0.050 |
| Build | Claude Code | — | $0 (subscription) |
| QA review (+30% rework) | Sonnet 5.5 | 8,000 / 2,000 | $0.047 |
| **Total** | | | **≈ $0.21 per request** |

Real requests vary a lot: a big research task can cost $0.50+. That is why the system has hard caps and records the real cost of every call.

## 3. Monthly estimate

| Use | Requests | Per month |
|---|---|---|
| Light | 2 a day (~60) | **≈ $13** |
| Normal | 5 a day (~150) | **≈ $32** |
| Heavy | 15 a day (~450) | **≈ $95** |

Cheaper variant: Director on Sonnet 5.5 instead of Opus 5.5 → about $0.16 per request (normal use ≈ $24/month), at some cost in planning quality.
Fixed costs in Phase 2: none (PostgreSQL, Docker, the API and Claude Code run on this PC).

## 4. How spend is controlled

- **Hard caps** (monthly, daily, per request). Before every real model call the system estimates the worst-case cost and refuses the call if any cap could be crossed. The request then stops as `blocked`, with the reason, and can be resumed after the founder raises the cap (`POST /tasks/{id}/resume`).
- **Caps start at $0** — no real call is possible until the founder sets them (`PUT /budget`). Every change is in the audit log.
- **Every call is recorded** (`GET /usage`, `GET /budget`): model, tokens, real cost, request.
- **Unknown model = refused**: a model without a price in `pricing.py` cannot be called.
- **Provider-side limit too** (recommended, done by the founder): set a monthly spend limit in the Anthropic Console and in the OpenAI dashboard slightly above the cap, as a second safety net.
- **Claude Code** never sees the API keys (they are removed from its environment), so it always uses the subscription and cannot create an API bill.

## 5. Proposed caps (awaiting founder approval)

| Cap | Proposed |
|---|---|
| Monthly | $40 |
| Daily | $5 |
| Per request | $1 |
