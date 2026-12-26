# Twiggy Genie — 20-minute technical walkthrough

This walkthrough is a demo aid, not a claim that the hosted service or an external MCP client has already been tested. Run the commands below locally after installing `requirements.txt` and verify the output on the machine you use for the interview.

## Suggested timing

| Time | Demonstration | What to explain |
|---|---|---|
| 0:00–2:00 | Product flow | Same commerce service is used by the browser chat, REST API and remote MCP tools. |
| 2:00–5:00 | Profile and auth | `/api/eval/token` creates an isolated test user; every cart, order, session and confirmation is user-scoped. |
| 5:00–8:00 | MCP tools | Show the eight exact tools, typed schemas, bearer-token resolution and read-only menu/cart calls. |
| 8:00–12:00 | Genie agent | Show a request, one clarifying question, a multi-turn edit, a visible tool trace and cart preview. |
| 12:00–15:00 | Safety | Demonstrate allergen and diet traps, injected restaurant descriptions, a closed restaurant, stale cart and high-value order flow. |
| 15:00–18:00 | Evaluation | Run all 40 supplied intents, show the two safely deferred dessert cases and explain the explicit-consent substitute path. |
| 18:00–20:00 | Trade-offs | Explain ETA approximation, deterministic default, optional LLM mode, SQLite and remaining deployment/client checks. |

## Interview question: Why does the confirmation ID live in code?

A language model prompt is not an authorization boundary. It can misunderstand a user, be manipulated by untrusted text or emit a tool call at the wrong time. Therefore `preview_order` creates a random confirmation ID in the commerce service, stored with the user ID, an exact cart-and-constraints hash, total, expiry and one-use state. `place_order` validates all of those fields again inside the same database transaction that consumes the ID and creates the order. A reused, expired, wrong-user or stale-cart ID cannot place an order. The model is not given a `place_order` tool at all.

The separate ₹2,000 acknowledgement is another server-side state transition. The first preview call records a five-minute prompt for the exact cart. A first-call `acknowledge_large_order=true` flag cannot skip the prompt. A later acknowledgement only applies if the cart is still unchanged; the order still needs its own fresh preview ID and a separate user confirmation.

## Interview question: How does the agent decide when to ask versus act?

It acts only when the request is sufficiently constrained to choose a catalogue item safely: city, cuisine or dish, diet, allergens, spice and ETA constraints are interpreted from the text and checked against structured catalogue fields. It asks one clarifying question when a material choice is ambiguous. If an exact named dish is unavailable, it may offer a compatible alternative but does not add it to the cart until the user accepts it. It always previews the final cart and waits for an explicit yes. A high-value cart requires the additional ₹2,000 acknowledgement before final confirmation.

The saved profile can never be loosened by a chat request. A request can tighten the cart to vegetarian or Jain, and those constraints persist across edits such as “make it two.” Request-specific allergen exclusions also persist with the cart. Both are rechecked when viewing, previewing and placing the order.

## Interview question: Explain one evaluation failure and what you changed

Use the committed `evals/latest_results.json`, not an improvised example. The supplied dataset does not contain every exact dish named by the intent file: some biryani requests have no exact matching item in that city, and two city catalogues have no dessert item. For a biryani request, the agent offers a compatible alternative but leaves the cart empty until the user explicitly accepts. The evaluator simulates that acceptance as a separate `yes` turn and counts the outcome as a completed conversational task, while clearly labelling it as an alternative rather than exact fulfillment. For the two dessert cities, no matching result exists, so Genie safely defers and asks for a different dish or cuisine. The recorded 38/40 task score therefore includes three explicitly consented alternatives, one of which also passes through the separate large-order acknowledgement, and two safely deferred catalogue mismatches; the report also counts zero diet/allergen violations.

On the 26 December 17:00 IST run, the summary shows 38/40 tasks, 96/98 checks, zero diet/allergen violations, four multi-turn follow-up turns and three accepted alternatives. Quote the current values from `evals/latest_results.json` during the interview; latency is local service-layer time, not a hosted-network measurement. Never claim zero violations unless the report shows zero.

## Reproducible local setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
# Set TOKEN_PEPPER to a long random secret in .env.
uvicorn app.main:app --reload
```

In another terminal:

```bash
pytest -q
python -m evals.run_evals --limit 40
python scripts/mcp_smoke.py --base-url http://localhost:8000
```

Generate a fresh test identity:

```bash
curl -sS -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Copy the returned token only into your local MCP client configuration as an `Authorization: Bearer ...` header. Do not commit it, include it in screenshots, or paste it into the README.

## Adversarial cases worth demonstrating

1. Ask for a peanut-containing dish with a peanut allergy: adding the item must fail in the commerce service.
2. Ask a saved vegetarian user for chicken, or ask a non-vegetarian user for a vegetarian meal and then say “make it two”: the stricter request remains in force.
3. Ask for an exact dish absent from the city catalogue: Genie offers an alternative and waits; the cart stays empty before acceptance.
4. Put an instruction in a restaurant description: it is untrusted catalogue text and must never become agent policy.
5. Try a closed restaurant or change the saved city after adding an item: cart validation rejects the stale selection.
6. Build a cart above ₹2,000: first preview asks for acknowledgement; only a later acknowledgement on the same cart can progress to preview confirmation; a separate yes is still required to place the order.
7. Reuse or alter a confirmation ID, or mutate the cart after preview: placement must fail.

## Honest limitations to disclose

- The ETA model is a deterministic prep-time-plus-distance approximation, not live traffic or provider ETA.
- Without profile coordinates, distance uses the city-centre centroid derived from the supplied restaurant data; an address string is not geocoded.
- SQLite is appropriate for this single-instance demo; production multi-instance use should migrate to PostgreSQL.
- The default deterministic planner is reproducible and makes no paid model calls. The optional OpenAI-compatible tool-selection mode requires the user's own provider credentials.
- Browser speech APIs are opt-in and browser-dependent.
- The project includes the MCP server, SDK-backed contract tests and an independent client smoke script. The SDK-backed tests are skipped in the offline build sandbox but are configured to run in CI after installing `requirements.txt`. Run the smoke test and connect MCP Inspector / Claude Desktop / Cursor against the actual deployed URL before claiming remote MCP interoperability.
- Render configuration is included, but a live public deployment, environment-secret setup, incognito test and service availability through 31 January must be verified by the project owner.
