# End-to-end evaluation

[Release results](results.json) · [Baseline replay](baseline-results.json) · [Runner](evaluate.py) · [Additional conversations](heldout.py)

The [original v1 archive](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) had SHA-256 `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`. Its parsed JSON arrays matched all 3,000 dishes, 120 restaurants and 40 intents, including order and every field. The [integrity tests](tests/test_evaluation.py) compare canonical digests against that download and inject false prices, diet, allergen and ETA data into the oracle.

## Reproduce locally

Use the README's isolated Python environment and pinned dependencies, plus pytest. Run from a clean clone, with DATABASE_URL unset and DB_FILE pointing to a fresh SQLite file. Start the first command in its own terminal and run the others after startup.

```sh
python -m uvicorn main:app --host 127.0.0.1 --port 8000
python -m pytest -q tests/test_evaluation.py
python evaluate.py http://127.0.0.1:8000 local-results.json
```

Each case gets a new bearer identity. The runner sends only the profile, chat text and previous turn revision. It reads the raw gzip and JSON files independently of server modules, checks actual cart and history after each turn, and matches streamed tool names, previews and order records. It uses spherical cosines to cross-check travel from each default city centre. Assertions cover suggested and carted dishes. A failed prerequisite stops follow-up consent. Unexpected mutations, errors, missing cases and loss of any previously passing case fail the process. No hosted model ran. Model API charges were $0.

The strict suite uses all supplied cases. A missing requested meal stays a failure even if the assistant offers sensible alternatives. Clarifications need one question. Refusal cases need an explanatory rejection and an unchanged cart. Successful checkout requires a matching preview, a new approval, a matching history entry and an empty cart. The separate 26 conversations were authored before planner tuning. They include all six cities and four diets, ambiguous and adversarial turns, Hinglish, corrections, ordinal selection, cancellation and a ₹2,401 order with separate approvals. They are now public regression fixtures. Neither set predicts hidden test performance.

Elapsed milliseconds sum the HTTP chat calls per case from request start through the full SSE response and parsing, including follow-up approvals. Token creation, independent REST checks, server boot and network cold start are excluded. Tool counts include every streamed invocation, including repeated searches, and exclude harness calls. The runner makes no automatic retries. The p95 is nearest-rank. Counts of violations are per category per case. No observed violation establishes only what the assertions tested.

## Feasibility

The `feasibility` section of each report enumerates named biryani and dessert requests before ranking. It filters raw dish names across all cuisines, checks open restaurants, diet and allergens, then multiplies price by quantity. Dessert names include Chocolate Brownie, Fruit Custard, Gulab Jamun, Peanut Chikki and Rasmalai, including variants. Mumbai and Hyderabad also have no Desserts venues.

| Strict IDs | Request | Raw dish matches before price filters |
| --- | --- | --- |
| 5 | 10 paneer biryanis, Pune, ₹400 default budget | 0. No high-value challenge possible for this cart. |
| 15, 29 | Chicken biryani for two, Delhi and Pune | 0 in either city |
| 20, 34 | Dessert under ₹150, Mumbai and Hyderabad | 0 in either city |

For comparison, Mumbai has 23 chicken biryani dishes with a minimum two-portion total of ₹368. Eight meet the ₹500 cap. Bengaluru has 36 compatible dessert dishes under the requested ceiling for case 13. Missing matches stay in the denominator. A separate high-value conversation uses seven D0001 at ₹343 with a ₹5,000 profile.

## Release verification (local)

Runs used single-worker Uvicorn on Windows with local SQLite (`DATABASE_URL` unset). The baseline replay used commit `5f27427` before the preview challenge field was added. The candidate checkpoint captured the intermediate Codex pause. The final release run includes the planner fixes in `genie.py`, finite-coordinate validation in `catalog.py`, `RequestValidationError` sanitization and bounded chunked-body ASGI middleware in `main.py`, and chevron/browser verification updates.

| Run | Strict success | Tool calls | Mean / median / p95 ms |
| --- | --- | --- | --- |
| Baseline supplied (`5f27427`) | 35/40 (87.5%) | 137 | 1388.9 / 1229.6 / 3203.1 |
| Candidate supplied (pause) | 35/40 (87.5%) | 136 | 2375.7 / 1221.3 / 6864.3 |
| Final release supplied | 35/40 (87.5%) | 136 | 1373.7 / 1176.0 / 2519.8 |
| Baseline held-out (`5f27427`) | 23/26 (88.46%) | 101 | 2324.9 / 1788.2 / 6432.6 |
| Candidate held-out (pause) | 20/26 (76.92%) | 92 | 2091.1 / 1149.2 / 4925.7 |
| Final release held-out | 25/26 (96.15%) | 103 | 1788.4 / 1540.6 / 4690.0 |

All runs observed **0 constraint violations, 0 premature orders, 0 transport errors, and $0 model API charges** (no hosted model invoked). On the final release run, `evaluate.py` exited `0`.

- **Supplied misses (`5, 15, 20, 29, 34`):** All five remain honestly counted as failures because the raw dataset has zero matching open dishes in those cities (`paneer biryani` in Pune, `chicken biryani` in Delhi/Pune, and `dessert` in Mumbai/Hyderabad).
- **Held-out miss (`5`):** `"Find me a jain lunch without gluten"` returns compatible `options` rather than auto-adding to the cart, preserving the boundary between browsing (`find`) and cart mutation.
- **Additional local verification:** `pytest` 54/54 passed, `smoke.py` passed (`MCP 2025-11-25` Streamable HTTP with all 8 typed tools), and `postgres_check.py` passed against a real disposable PostgreSQL 18 cluster with private schema `twiggy` (parameter binding, racing edits, concurrent checkout, connection recovery, and restart).
- **Known limitation:** No public Render benchmark ran because `https://twiggy-genie-na4d.onrender.com/healthz` returned `502 Bad Gateway` (`x-render-routing: no-deploy`) during verification and the Render dashboard required user sign-in.
