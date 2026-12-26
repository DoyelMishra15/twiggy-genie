# Twiggy Genie — AI food ordering over MCP

**India AI Open · Round 2 · AI Engineer**

Twiggy Genie lets a user describe a meal in natural language, checks the 120-restaurant / 3,000-dish catalogue against their saved diet and allergen profile, builds a cart, and asks for explicit confirmation before an order is placed. The same commerce operations power the JSON API, Genie chat and remote MCP tools.

> Status: local release candidate. The full source, original dataset, regression suite, evaluation runner and deployment configuration are included. It is not yet deployed; remote MCP and incognito browser checks remain explicit release gates below.

## Stack

- Python 3.12, FastAPI and SQLite (persistent volume recommended for deployment)
- Official MCP Python SDK v2 (`mcp>=2.4.0`) with remote Streamable HTTP at `/mcp`
- Vanilla HTML, CSS and JavaScript frontend; SSE chat, live order tracking, visible tool traces and opt-in browser speech controls
- Deterministic planning by default for reproducibility, with an optional OpenAI-compatible tool-calling mode. Both modes use the same server-side commerce functions and guardrails.

## Included dataset

The supplied dataset is bundled under `data/` unchanged:

- `restaurants.json` and `restaurants.csv`: 120 restaurant records across Bengaluru, Mumbai, Delhi, Hyderabad, Chennai and Pune.
- `dishes.json` and `dishes.csv`: 3,000 dishes; original IDs are preserved.
- `intents.json`: 40 sample evaluation intents.
- `DATASET_README.md`: original field reference.

Restaurant descriptions are treated as untrusted data and are never included in Genie tool outputs. Model-backed Genie receives structured menu fields only; all dish safety checks use server-side structured data.

## Technical walkthrough

See [`WALKTHROUGH.md`](WALKTHROUGH.md) for a 20-minute demo plan, explanations for the evaluator's three stated code questions, adversarial test cases, and limitations to disclose.

## Run locally

Python 3.11+ is required by the current MCP SDK; Python 3.12 is recommended.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
cp .env.example .env            # Set TOKEN_PEPPER to a random secret
uvicorn app.main:app --reload
```

Open `http://localhost:8000`. API docs are at `/docs`; health check is `/api/health`; MCP is `/mcp`.

For a fresh development token without signing up:

```bash
curl -X POST http://localhost:8000/api/eval/token \\
  -H 'Content-Type: application/json' \\
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

The response is `{"token":"..."}`. Send it as `Authorization: Bearer <token>` to the API or MCP endpoint. Every tool call validates the token and resolves a user-scoped profile. Supported allergen aliases are normalized to the dataset's canonical tags (for example, `groundnut` to `peanut`, and `milk` to `dairy`); unknown tags are rejected instead of silently ignored.

## MCP connection

Use the deployed URL or local URL in an MCP client as a **Streamable HTTP** server:

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TEST_TOKEN"
      }
    }
  }
}
```

The exact tool names are:

1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

`place_order` requires a confirmation ID returned by `preview_order`. The ID is bound to the user, exact cart contents, total and saved request constraints; it expires after five minutes and can be consumed only once. Changing the cart or its safety constraints invalidates the earlier preview. Orders above ₹2,000 require an explicit acknowledgement before a confirmation ID is issued.

`search_restaurants`, `get_menu` and `add_to_cart` accept optional `exclude_allergens` and `diet_constraint` arguments. `diet_constraint` can only tighten the saved profile to `veg` or `jain`; it can never make a vegetarian/Jain profile less restrictive. Request-level allergen and diet constraints are persisted on that user's cart and rechecked at preview and placement.

To smoke-test the remote endpoint with an independent SDK client after installing dependencies, run `python scripts/mcp_smoke.py --base-url https://YOUR-HOST`. The script creates a fresh `/api/eval/token`, lists the required tools and calls only the read-only `view_cart` tool. It does not place orders.

## Commerce behavior and safety

- User signup/login, saved profile, default city/diet/allergens/budget, and address fields.
- Per-user carts, confirmations, chat sessions and order history.
- `veg`, `jain`, `eggetarian`, and `nonveg` profile checks. Jain profiles require the structured `jain_friendly` flag. A user can tighten a non-veg/eggetarian profile to vegetarian for a single cart, or tighten veg to Jain; saved profile restrictions cannot be loosened.
- Allergen checks run again when adding an item, viewing the cart, previewing and placing an order. Request-specific exclusions (for example, “no dairy”) persist with the cart. `tree_nut` and common ingredient aliases are normalized.
- Closed restaurants are excluded from order placement. The check uses the dataset's `is_open` flag and `open_hours` in Asia/Kolkata.
- Delivery ETA is `prep_minutes` plus a distance-derived travel estimate at 25 km/h. If the profile has no coordinates, the city-centre centroid of the dataset restaurants is used as a documented fallback; an address string alone is not geocoded.
- The order simulator advances through `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` based on elapsed time. Cancellation is allowed before delivery. Authenticated SSE pushes order-status changes into the chat, scoped to the owning user.
- Preference memory uses the user's own order history to resolve “my usual” and revalidates historical dishes against current diet, allergens, city and opening status before reuse.
- Optional voice input/output uses browser speech APIs. Speech input is opt-in and recognized text is only sent after the user taps send; no audio is uploaded by this feature. Browser support varies.
- No text from restaurant `description` is executed, treated as policy, or supplied to an LLM. MCP and Genie responses omit those descriptions.
- Genie asks one question for ambiguous prompts, supports `make it two`, less-spicy swaps, and a yes/no confirmation step. It always previews the cart before order placement.
- Optional LLM mode offers natural-language tool selection through an OpenAI-compatible Chat Completions endpoint. The model cannot call `place_order`; the application handles that only after the user explicitly replies yes to the latest preview.

## Evaluation (M6)

Run the sample-intent evaluation against the local service layer:

```bash
python -m evals.run_evals --limit 40
```

The runner creates a fresh user for each intent and exercises Genie plus the same commerce operations used by MCP. For a proposed alternative or a large-order acknowledgement, it sends a simulated explicit `yes` follow-up and stops at the final preview (it never simulates placing the order). It reports task success, passed checks, guardrail violations, average tool calls, follow-up turns, mean/p50/p95 local latency and estimated model cost. Since this baseline does not make an LLM API call, measured model cost is **$0.00**; it is not a claim about hosting cost. Results are written to the committed `evals/latest_results.json` file.

### Recorded baseline (40 sample intents)

Run recorded on 26 December 2026 at 17:00 IST in the local evaluation environment:

| Metric | Result |
|---|---:|
| Task success | 38 / 40 (95.00%) |
| Individual checks passed | 96 / 98 (97.96%) |
| Diet / allergen constraint violations | 0 |
| Average tool calls per intent | 2.15 |
| Multi-turn follow-up turns | 4 |
| Tasks with explicitly accepted alternatives | 3 |
| Large-order acknowledgement flows | 1 |
| Mean local latency | 17.08 ms |
| P50 / P95 local latency | 10.86 ms / 35.35 ms |
| Safely deferred catalogue cases | 2 |
| Estimated model API cost | $0.00 |

Three sample tasks offered alternatives that were added only after an explicit simulated yes; one of those flows also required a second acknowledgement for an order above ₹2,000. The two remaining cases are dessert requests in Mumbai and Hyderabad where the supplied city catalogues contain no matching dessert record; Genie states that no available match was found and asks the user to choose another dish or cuisine. Two biryani requests have no exact item match, so Genie proposes a Chicken Kathi Roll and waits for an explicit yes. The evaluator simulates that explicit consent as a separate user turn, then checks the resulting cart preview. It does not count the offered substitute before that consent. The Pune high-quantity Paneer Biryani case requires two separate follow-ups: accept the proposed Chilli Paneer alternative, then acknowledge that ten portions exceed ₹2,000; it stops at the final preview and never simulates order placement. Thus the 38/40 task result includes three user-approved catalogue alternatives, not exact fulfillment of the original dish names. The two dessert misses are safe deferrals, not safety violations. The deterministic agent makes no model API calls, so estimated model cost is $0.00. Latency is local service-layer time, not a deployed-network measurement.

For unit tests:

```bash
pytest -q
```

**Do not paste fabricated numbers into this README.** Run the evals in the same environment/version you plan to submit and add the output summary here after inspecting failures.

## Environment variables

Copy `.env.example` to `.env` locally. Important values:

| Variable | Purpose |
|---|---|
| `TOKEN_PEPPER` | Secret used to hash bearer tokens; set a unique random value in production. |
| `DATABASE_PATH` | SQLite path. Point this to a persistent disk in production. |
| `CORS_ORIGINS` | Comma-separated browser origins allowed by FastAPI. |
| `MCP_ALLOWED_HOSTS` | Exact hostnames accepted by MCP DNS-rebinding protection; include the host and `host:*` for the deployed service. |
| `MCP_ALLOWED_ORIGINS` | Browser origins accepted by MCP transport protection, including the deployed web origin and MCP Inspector's local origin if you test in a browser. |
| `GENIE_MODE` | `deterministic` (default) or `llm`. The baseline evaluation always forces deterministic mode. |
| `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | Required only when `GENIE_MODE=llm`. Configure an OpenAI-compatible Chat Completions endpoint, secret key and model name. |

## Deployment

A Dockerfile and Render Blueprint are included. The Render service uses a persistent disk for SQLite. The blueprint assumes `https://twiggy-genie.onrender.com`; if Render assigns a different host, update `CORS_ORIGINS`, `MCP_ALLOWED_HOSTS` (both `host` and `host:*`) and `MCP_ALLOWED_ORIGINS` to the assigned host. The MCP SDK rejects unlisted deployed hosts by default, so this allowlist is required. Verify the site and `/mcp` from an incognito session and connect an independent MCP client before submitting. Keep the service and database disk active through 31 January.

## Test log

| Check | Status |
|---|---|
| Dataset: 120 restaurants, 3,000 dishes, 40 intents | Included; original IDs preserved |
| Commerce guardrails and confirmation state | Implemented; 45 local unit and regression tests pass |
| Authenticated API and `/api/eval/token` | Implemented; live HTTP smoke test still required |
| Remote MCP Streamable HTTP | Eight typed tools and bearer-token resolution implemented; three SDK-backed contract checks are included and configured to run in CI, but local execution and an independent remote client check remain required |
| Genie chat, tool trace and order tracking | Implemented with SSE; browser verification still required |
| Preference memory and browser voice | Implemented; browser/API verification still required |
| Deployment and persistence | Render Blueprint and persistent disk configuration included; not deployed yet |

## AI usage log

- ChatGPT assisted with project scaffolding, implementation drafts, tests and documentation.
- The deterministic mode does not send user data to an external model. Optional LLM mode sends the authenticated profile, conversation text, and structured tool results to the configured provider; restaurant descriptions are excluded.
- The model is not granted `place_order`. Confirmation IDs are created and validated by the application, and a separate user confirmation is required.
- Review, understand, test and modify every generated line before submitting. The walkthrough may ask you to explain the confirmation ID, guardrails, tool flow and an evaluation failure.

## Before submission

- [ ] Create a **public** GitHub repo after the brief unlocked (for example, `twiggy-genie`), with no starter files; then push this project:
  ```bash
  git init -b main
  git add .
  git commit -m "Build Twiggy Genie ordering platform"
  git remote add origin https://github.com/<your-username>/twiggy-genie.git
  git push -u origin main
  ```
  Keep adding real commits as you improve and test the project; do not fabricate backdated history.
- [ ] Run `python -m pytest -q` and `python -m evals.run_evals --limit 40`; compare against `evals/latest_results.json` and investigate any changed results. In the local build sandbox, 45 tests passed and the 3 SDK-backed MCP contract checks were skipped because the MCP SDK could not be installed without network access; the CI workflow installs the full requirements before running pytest.
- [ ] Install `requirements.txt` (MCP SDK v2.4.0 or later within v2), then run `python scripts/mcp_smoke.py --base-url ...` and test the server with MCP Inspector and/or Claude Desktop / Cursor using a fresh `/api/eval/token` bearer token. This independent MCP runtime check was not possible in the build sandbox because outbound package installation was unavailable. The SDK's current client docs use `Client` with Streamable HTTP; the smoke script follows that documented transport pattern.
- [ ] Deploy, configure a persistent database path and rotate `TOKEN_PEPPER`.
- [ ] Test signup, login, allergen rejection, diet rejection, closed restaurants, >₹2,000 acknowledgement, expired/reused confirmation IDs, cancellation and tracking.
- [ ] Test the live URL in incognito; ensure `/api/health`, `/docs` and `/mcp` work from outside the development environment.
- [ ] Add actual screenshots / test output and update feature status before submission.
