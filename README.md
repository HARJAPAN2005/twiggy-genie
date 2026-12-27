# Twiggy Genie

[Open Genie](https://twiggy-genie-na4d.onrender.com/) · [API reference](https://twiggy-genie-na4d.onrender.com/docs) · [Architecture](ARCHITECTURE.md) · [Benchmark results](results.json)

Order from 120 fictional restaurants across six Indian cities in a browser or a Streamable HTTP MCP client. All orders, delivery events and prices are simulated. No payments are collected. Use fictional addresses and test credentials.

The free web service may take a minute to wake. Check [/healthz](https://twiggy-genie-na4d.onrender.com/healthz) for the current storage mode. In SQLite mode the hosted instance has ephemeral storage. After a restart, reload the page or mint a fresh token. PostgreSQL is supported through a server-side environment variable.

## Two-minute demo

1. Open the app. A guest starts in Bengaluru with a vegetarian profile and a ₹500 default budget. Edit the profile to exclude peanuts. Sign up to return to a saved profile on the same database.
2. Ask **Something spicy under ₹300 in 30 minutes, no peanuts**. Expand the tool trace. Check the unit price, listed allergens, total and ETA. Say **no** to leave the cart unpurchased.
3. Say **clear cart**, then **Order spicy paneer under ₹1000**, **make it two**, and **swap the paneer for something less spicy**. Each successful change gives you a new preview. Say **yes** only for the version you want.
4. Watch the status change or cancel before preparation. A later **my usual** can repeat the latest non-cancelled single-line order, with a fresh eligibility check and preview.
5. For the high-value test, set the budget to ₹5,000 and order **7 D0001**. Seven dosas cost ₹2,401. The first yes requests a second approval. Only the next yes creates an order.

Try **Mujhe kuch teekha chahiye 300 ke andar, bina peanuts**. Speech input uses browser recognition with en-IN and leaves the transcription editable. The speaker toggle reads responses. Availability and privacy depend on browser speech services. Suggestions change by time of day in India.

## Connect an MCP client

The endpoint is `https://twiggy-genie-na4d.onrender.com/mcp`. Use Streamable HTTP with an Authorization header on every request. The evaluation endpoint creates a fresh isolated account each time. Tokens expire in seven days or earlier on logout or ephemeral data loss.

PowerShell with Node installed:

```powershell
$base = "https://twiggy-genie-na4d.onrender.com"
$body = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$token = (Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $body).token
npx -y @modelcontextprotocol/inspector@2.21.0 --cli "$base/mcp" --transport http --header "Authorization: Bearer $token" --method tools/list
npx -y @modelcontextprotocol/inspector@2.21.0 --cli "$base/mcp" --transport http --header "Authorization: Bearer $token" --method tools/call --tool-name get_menu --tool-arg restaurant_id=R001
```

Any platform with Python dependencies installed can run `python smoke.py https://twiggy-genie-na4d.onrender.com`. This uses the official MCP client, initializes a session, checks schemas and calls all eight tools over HTTP. It creates and cancels one simulated order. Do not commit bearer tokens.

| Tool | Inputs and behaviour |
| --- | --- |
| search_restaurants | Optional query, cuisine, veg, diet, exclude_allergens, min_rating, max_price per dish, max_eta in minutes, min_spice, max_spice, restaurant_id, limit, sort by rating/price/eta. Each best_match satisfies all filters. |
| get_menu | restaurant_id. Returns profile-compatible dishes and venue availability. |
| add_to_cart | dish_id, quantity (1–50), action (add/set/remove/swap), optional replace_id for swap, expected_version and hard max_total. One restaurant per cart. |
| view_cart | No arguments. Returns line items, version, total, ETA and over_budget. |
| preview_order | No arguments. Display the cart and ask before using the returned confirmation_id. |
| place_order | confirmation_id. Check placed. If false, ask again and supply second_confirmation_id as confirmation_id only after approval. On success read order_id and order. |
| track_order | Optional order_id, defaults to latest. usual=true excludes cancelled orders. |
| cancel_order | order_id. Allowed during PLACED or ACCEPTED only. |

The browser uses the same registered tools through an in-process SDK call. The JSON equivalent is POST /api/tools/{name} with the tool arguments as the body. See /docs for signup, login, profile, history, chat and order events. API calls use the same bearer header. This is the challenge's bearer flow, with no OAuth discovery. Clients that insist on OAuth need an adapter.

## Run locally

Python 3.12. No model key or external database is needed.

```powershell
git clone https://github.com/HARJAPAN2005/twiggy-genie.git
cd twiggy-genie
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8000
```

Open http://127.0.0.1:8000. On macOS/Linux use python3.12 and .venv/bin/python. In a second terminal from the repository root, with DATABASE_URL unset:

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install pytest playwright
& $py -m pytest -q
& $py smoke.py
& $py evaluate.py http://127.0.0.1:8000 local-results.json
& $py -m playwright install chromium
& $py browser_check.py
```

## Evaluation

Local single-worker Uvicorn with SQLite (`DATABASE_URL` unset), 40 supplied intents + 26 held-out conversations. [Per-task report](results.json) · [Evaluation details](EVALUATION.md).

| Metric | Supplied (40) | Held-out (26) |
| --- | ---: | ---: |
| Strict success | 35/40 (87.5%) | 25/26 (96.15%) |
| Observed constraint violations | 0 | 0 |
| Premature orders / transport errors | 0 / 0 | 0 / 0 |
| Mean agent tool calls per task | 3.40 | 3.96 |
| Mean / median / p95 task latency | 1344.9 / 1128.0 / 2558.1 ms | 1838.7 / 1336.1 / 4598.5 ms |
| Model API charges | US$0 | US$0 |

The runner creates separate users, submits text through the streaming chat endpoint, checks the cart and order history independently against the raw dataset, and sends yes for successful confirmation-required cases. Timings include streamed chat and applicable confirmation turns, excluding account setup and independent assertions. Tool counts come from trace events. Local results exclude hosting and browser speech costs. The benchmark is small and repetitive. Zero detected violations does not establish safety for unseen inputs.

**Five supplied failures remain visible.** Case 5 requests ten paneer biryanis in Pune with a ₹400 default. Cases 15 and 29 request chicken biryani in Delhi and Pune. Cases 20 and 34 ask for desserts in Mumbai and Hyderabad. Those cities lack the corresponding open catalogue matches. Held-out case 5 (`"Find me a jain lunch without gluten"`) returns selectable options rather than silently adding to the cart. The high-value path is also exercised with eligible dishes (`7 × D0001 = ₹2,401`) in automated tests, `smoke.py` and `browser_check.py`. Case 6 names a missing venue, so the suite separately checks all eight injected descriptions.

The test suite (`pytest -q`) covers 55 cases including ownership, invalid quantities, `NaN`/`Infinity` coordinates, bounded chunked `Transfer-Encoding`, `spice_level=0` searchability (`430` mild/sweet dishes), `/api/context` live weather/time-of-day endpoint, replay, expiry, concurrent checkout, closed kitchens, diet, allergies, two approvals, exact ₹1,999/₹2,000/₹2,001 boundary, cancellation cutoff (`39.999s` vs `40s`), tab revision binding, suggestions, Hinglish and multi-turn edits. `postgres_check.py` verifies real PostgreSQL 18 schema `twiggy`, parameter binding, racing edits, concurrent checkout, reconnect and restart. `browser_check.py` covers desktop, mobile, landscape and recovery flows. `smoke.py` verifies the Streamable HTTP MCP transport (`MCP 2025-11-25`) with JSON Schema validation for all eight tools.

## Deploy

Run a Python web service using `pip install -r requirements.txt` and `python -m uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1`, health check /healthz. On Render the public hostname is detected automatically. For another HTTPS host set PUBLIC_HOST to the hostname. MCP_ORIGINS can contain comma-separated trusted origins. Do not use wildcard origins.

Set DATABASE_URL to a dedicated PostgreSQL connection string with TLS and schema permissions for persistent state. DB_SCHEMA=twiggy targets a pre-created private twiggy schema. Without DATABASE_URL the default is local twiggy.db, configurable with DB_FILE. STEP_SECONDS defaults to 20. Never expose database credentials in frontend code.

## Scope, feature status & AI usage log

| Area | Status | Notes |
| --- | --- | --- |
| M1 Auth & profile | Complete (SQLite live; PG local) | Argon2id signup/login/logout, guest & `/api/eval/token` isolation, city/address/coords/diet/allergens/budget. PG 18 private schema `twiggy` verified via `postgres_check.py`; Render currently uses ephemeral SQLite. |
| M2 Commerce API | Complete | 120 venues, 3,000 dishes, single-dish joint filters including `spice_level` `0..5`, distance ETA (50 km cap), closed-venue blocking, full order lifecycle & cancellation cutoff. |
| M3 MCP server | Complete | Authenticated Streamable HTTP `/mcp` with all 8 exact typed tools, `MCP 2025-11-25`, verified via Python SDK and `@modelcontextprotocol/inspector@2.21.0`. |
| M4 Genie agent | Complete | Rule-based + char 2–4 gram TF-IDF planner (no hosted LLM), multi-turn edits, swaps, ordinals, clarifying questions, preview-first checkout. |
| M5 Guardrails in code | Complete | Allergens, diets, >₹2,000 & over-budget two-step rotating confirmations, all 8 injected venue descriptions stripped at load time. |
| M6 Evals | Complete | Reproducible `evaluate.py` with independent raw-dataset oracle: `35/40` supplied (`0` violations), `25/26` held-out (`0` violations), `$0` model cost. |
| G1–G3 | Complete | Streaming SSE + readable pill tool trace (G1), `"my usual"` + proactive reorder banner (G2), live 5-step SSE order tracking pushed into chat (G3). |
| Bonus | 3/4 live | Opt-in browser voice I/O (`en-IN`, editable transcript), Hinglish, IST time-of-day + `/api/context` weather suggestions (graceful fallback). Group orders via shared link are not built. |

**Test logins / no password required:** No pre-seeded personal credentials are shipped. Open the live app to start immediately as an isolated **Guest** (Bengaluru, veg, ₹500), click **Sign in → Create an account** with any fictional test email and 10+ character password, or call `POST /api/eval/token` to mint a fresh isolated bearer token.

**Environment template:** See [.env.example](.env.example). No API keys or external database are required to run locally.

**AI usage log:** Built and reviewed with AI coding assistants (Codex and Antigravity) across architecture review, implementation, test authoring, visual/responsive QA, bug fixes (including `spice_level=0`, `NaN` validation, and chunked body handling), and documentation. All code, tests, benchmarks, and live deployments were executed and verified locally and on Render; the final submission and declaration are reviewed and submitted by the author.

**Limitations:** The planner uses deterministic language rules and character n-gram TF-IDF matching (no hosted generative model). Unknown phrasing, long compound orders, and unsupported ingredients can require rephrasing. Hinglish covers a limited vocabulary. Allergen filtering relies solely on the supplied metadata and cannot certify cross-contact or unlisted ingredients. No real delivery, payment, group ordering, or medical assurance is provided.
