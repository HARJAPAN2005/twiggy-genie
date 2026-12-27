# Architecture and safety boundaries

One Python process serves three logical components. A shared tool registry makes it possible to exercise the same checks through a browser, JSON request or independent MCP client.

```mermaid
flowchart TD
  Browser[Genie web chat] -->|POST and SSE| Planner[Constrained planner]
  Planner -->|FastMCP call_tool| Registry[Typed MCP tools]
  Client[External MCP client] -->|Bearer HTTP| Transport[Streamable HTTP]
  Transport --> Registry
  API[Commerce JSON routes] --> Registry
  Registry --> Catalog[Catalogue and eligibility]
  Registry --> Commerce[Cart and checkout]
  Commerce --> Catalog
  Commerce --> DB[(Postgres or SQLite)]
  DB --> Simulator[Time-based order status]
  Simulator -->|SSE| Browser
```

## Where to read the code

| File | Responsibility |
| --- | --- |
| main.py | ASGI lifecycle, sessions, bounded chunked/fixed body limit (`BodyLimitMiddleware`), validation error sanitization, HTTP boundary, revision guard, `/api/context` (IST mealtime + cached Open-Meteo weather with fallback), REST façade, SSE and UI assets |
| gateway.py | Official FastMCP server (`Registry` strict input validation, `spice_level` bounds `0..5`), structured outputs and user resolution |
| catalog.py | Seed data, profile validation (finite coordinates within 50 km), distance, eligibility and filtering |
| commerce.py | Atomic edits, checkout capability, order snapshots, cancellation and simulator |
| storage.py | SQL transactions, Argon2id passwords and bearer sessions |
| genie.py and retrieval.py | Language parsing, state transitions, fuzzy dish lookup and tool orchestration |
| web/ | Responsive interface, streamed text and tool trace, live cart and voice support |

## Identity and state

After signup, login or evaluation bootstrap, a user gets a random opaque session token. The server stores its SHA-256 digest and expiry. Requests resolve a user before dispatch. The external SDK context reads the authenticated request state. Internal calls install a task-local identity for one call and reset it in a finally block. Tool arguments never select the acting shopper.

The SQL schema stores shoppers by uid, sessions by token digest and orders by order ID with an index on uid and creation time. Each shopper has one small JSON aggregate for profile, cart lines, version, pending preview and conversation. Order snapshots preserve line prices and delivery details separately. Every order query scopes by uid. SQLite serializes writes with BEGIN IMMEDIATE. PostgreSQL locks the shopper row with SELECT FOR UPDATE and uses a bounded connection pool. The transaction rolls back failed changes, including a swap whose replacement is incompatible.

There is one active cart and one current preview per user across tabs. A new preview supersedes the previous one. The browser holds the bearer in sessionStorage. Use HTTPS, a dedicated database and fictional data. Production hardening would add per-account rate limits, session cleanup, a retention policy, and OAuth for hosts that require it. The in-process turn locks assume a single worker. Multiple replicas would require shared conversation coordination.

## Catalogue

The bundled restaurant JSON and losslessly compressed dish JSON preserve the provided IDs. Startup validates 120 restaurants with 25 dishes each. Raw descriptions are discarded before indexing or serializing. No prompt, name-matching index or tool result consumes those descriptions. The UI creates text nodes for user and catalogue values. The evaluator reads intents separately and the planner has no access to expected outcomes.

The profile's diet and listed allergens are mandatory. Veg excludes egg and meat, Jain additionally requires jain_friendly, eggetarian accepts veg and egg, and nonveg allows all categories. Additional search restrictions only narrow eligibility. A direct dish ID is rechecked in commerce. Each search result has one matching dish that simultaneously satisfies price, spice, dietary and ETA conditions. Restaurant rating and dish rating are distinct.

The simulator treats is_open as authoritative. Delivery is restricted to the selected city. Travel time is the ceiling of great-circle distance in kilometres times 60/24. Individual ETA adds prep_minutes. Cart ETA uses the slowest item assuming parallel preparation. Address text is a label. Coordinates default to a fixed city centre and can be overridden as a pair. No geocoder, traffic or service fees are assumed.

## Ask, suggest or act

A turn parses dish, cuisine, amount, servings, ETA, heat and exclusions. A vague request or a quantity edit without an item gets one question. Character 2–4 gram TF-IDF vectors provide spelling suggestions using cosine similarity and a margin over the runner-up. A fuzzy match requires selection. On an unavailable named dish the planner can relax the dish or cuisine to propose alternatives. It preserves the user's exclusions and never silently adds the alternative.

A specific feasible request produces a version-checked cart edit followed by preview. A quantity edit sets the absolute count. A swap replaces the target atomically and can lower the spice ceiling. An explicit total limit is passed down to commerce. A profile budget is a default that can be exceeded with further consent. Only an affirmative turn with the current pending checkout key can invoke placement. A budget exception to add an item leads to a preview first. Trace events omit confirmation IDs. Text deltas stream after the decision. Memory reuses the last non-cancelled single-line order through a new search and preview.

## Why confirmation lives in code

A client can call a tool without ever showing a prompt. The database is the shared authority for both clients. A successful preview binds a fresh 24-byte random capability to its owner, five-minute expiry, cart version and full priced snapshot. The commerce record contains the digest. Genie's private conversation temporarily holds the raw capability to complete a later affirmative turn. Cart and profile mutations revoke the preview.

```mermaid
flowchart TD
  Preview[Preview] --> First[Await approval]
  First --> Check{Valid ID and snapshot?}
  Check -->|No| Reject[Reject]
  Check -->|Yes| Cost{Above budget or ₹2000?}
  Cost -->|No| Commit[Insert order and consume ID]
  Cost -->|Yes| Rotate[Rotate confirmation ID]
  Rotate --> Second[Await second approval]
  Second --> Verify{New ID valid?}
  Verify -->|Yes| Commit
  Verify -->|No| Reject
```

Placement rechecks time, user, cart, prices, restaurant and diet under lock. Order insertion, clearing the cart and invalidating the capability commit together. Concurrent reuse leaves one winner. A high-value first attempt returns placed=false and invalidates the old ID. The original expiry still applies. External clients are responsible for obtaining human consent. Possession of an ID proves the protocol step, not what an external host displayed.

## Data model

| Table | Columns | Purpose |
| --- | --- | --- |
| `shoppers` | `uid` (PK), `email` (unique), `password_hash`, `state` (JSON) | One user aggregate holding profile (city, address, coords, diet, allergens, budget), cart lines, version, active preview snapshot/digest, and conversation state. |
| `sessions` | `digest` (PK), `uid` (FK → `shoppers`), `expires` | SHA-256 digests of opaque bearer tokens with 7-day expiry and immediate logout revocation. |
| `orders` | `id` (PK), `uid` (FK → `shoppers`), `placed`, `snapshot` (JSON), `cancelled` | Immutable priced order and delivery snapshots indexed by `(uid, placed DESC)` with durable cancellation flag. |

## Trade-offs

- **Deterministic planner over hosted LLM:** Rules + char 2–4 gram TF-IDF guarantee `$0` evaluator cost, fast responses, zero API-key dependency, and predictable safety boundaries, at the cost of narrower handling of unseen phrasing or long compound requests.
- **SQLite default with PostgreSQL support:** Zero-config local startup and verified PostgreSQL 18 schema (`twiggy`) row locking. On Render free tier without `DATABASE_URL` attached, SQLite storage is ephemeral across restarts/sleeps.
- **In-process turn locks & single worker:** Simple, race-free locking per shopper bucket for one Uvicorn worker; horizontal scaling across multiple replicas would require distributed locks and shared rate limiting.
- **Bearer-only MCP auth:** Directly matches the challenge's `/api/eval/token` contract with no OAuth discovery layer; OAuth-only MCP clients would require an adapter.
- **Simulated ETA & status:** Great-circle distance + `prep_minutes` with elapsed-time stage derivation keeps live tracking reliable across sleep without background workers, without modeling live traffic or riders.

## Order simulation and failure handling

Status is derived from elapsed server time since the committed order. Every STEP_SECONDS the order advances through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. A durable cancellation flag stops progression. Cancellation is permitted during the first two stages. The SSE endpoint checks the owned order every two seconds, emits changes and closes at terminal status. Reopening Orders resumes from authoritative state. No background job is required during hosting sleep.

If a network response is lost after checkout, check history before trying again. The same confirmation cannot place another order. A new checkout requires a new preview. A reset chat drops the pending conversational approval. The catalogue is synthetic, so every order is simulated.
