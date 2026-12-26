# Architecture — Twiggy Genie

## System overview

```mermaid
flowchart TD
  U[User] --> W[Genie Web UI]
  W -->|SSE chat + live order stream| A[Genie Agent]
  C[Claude / Cursor / MCP Inspector] -->|Streamable HTTP + Bearer token| M[MCP Server]
  W -->|REST + Bearer token| API[FastAPI Commerce API]
  A --> S[Shared Commerce Service]
  M --> S
  API --> S
  S --> G[Diet + allergen + open-state guardrails]
  S --> D[(SQLite user data)]
  S --> J[Seeded JSON catalogue]
  S --> O[Order lifecycle simulator]
```

The MCP server, REST API and Genie agent share the same commerce service functions. This avoids separate implementations of cart mutation, allergen checks and order confirmation. Genie uses a deterministic parser by default and supports an optional OpenAI-compatible tool-calling mode; neither mode can bypass server-side guardrails or the user confirmation step.

## Main components

- `app/main.py`: FastAPI routes, request validation, SSE stream and ASGI mounting/lifespan for MCP.
- `app/mcp_server.py`: official MCP SDK server and the eight required typed tools. Each tool extracts a bearer token from request headers and resolves the user before calling the commerce layer. Transport DNS-rebinding protection uses explicit allowed Host and Origin lists from environment variables.
- `app/agent.py`: conversational state, query parsing, clarification, tool trace and explicit confirmation transitions.
- `app/commerce.py`: shared catalogue queries, ETA calculation, cart checks, preview/placement transaction, simulator and cancellation. Cart safety constraints persist separately from items: request-level allergen exclusions and an optional stricter `veg`/`jain` diet are revalidated at each boundary.
- `app/security.py`: signup/login, PBKDF2 password hashing, opaque random bearer tokens and per-user lookup.
- `app/db.py`: SQLite schema and connection helper.
- `app/catalog.py`: loads the provided dataset and builds lookup indexes.
- `static/`: responsive chat UI, editable preferences, cart preview and tool activity trace.

## Data model

```mermaid
erDiagram
  USERS ||--o| CARTS : owns
  USERS ||--o{ CONFIRMATIONS : previews
  USERS ||--o| BUDGET_PROMPTS : acknowledges
  USERS ||--o{ ORDERS : places
  USERS ||--o{ CHAT_SESSIONS : chats
  USERS {
    string id PK
    string email UK
    string password_hash
    json profile_json
    string token_hash UK
    float created_at
  }
  CARTS {
    string user_id PK,FK
    json items_json
    json constraints_json
    string diet_constraint
    float updated_at
  }
  CONFIRMATIONS {
    string id PK
    string user_id FK
    string cart_hash
    float total
    float expires_at
    boolean used
  }
  BUDGET_PROMPTS {
    string user_id PK,FK
    string cart_hash
    float expires_at
  }
  ORDERS {
    string id PK
    string user_id FK
    json items_json
    float subtotal
    float delivery_fee
    float total
    string status
    float created_at
    float updated_at
    string cancelled_reason
  }
  CHAT_SESSIONS {
    string id PK
    string user_id FK
    json state_json
    float updated_at
  }
```

Catalogue records are bundled JSON, not mutated by user actions. Original restaurant and dish IDs are used end-to-end.

## Trust boundaries and safety

1. Every REST route that reads or mutates user data requires a bearer token. Every MCP tool performs the same token lookup from the Streamable HTTP request headers. User ID is never accepted as a tool argument.
2. The profile is loaded server-side. A client or LLM cannot override profile diet/allergens by supplying new tool arguments.
3. Structured dish fields drive diet and allergen decisions. Restaurant `description` is untrusted text and is never used as a tool instruction or part of the agent's decision prompt.
4. Guardrails are called at cart add, cart view, preview and final placement. This protects against stale carts and API callers that bypass Genie.
5. A preview ID is random, user-bound, cart-and-constraints-hash-bound, five-minute, and single-use. Final placement rechecks the cart hash, total, saved and request-level diet, allergens and restaurant availability.
6. Request-level diet can only tighten the saved profile (`nonveg`/`eggetarian` → `veg`/`jain`, or `veg` → `jain`). The server rejects `nonveg`/`eggetarian` as request-level overrides and carries a stricter accepted value with the cart.
7. Order tracking streams authenticated state changes only to the owning user. Preference memory is derived from that user's own order history and rechecks current constraints before reuse.
8. The ₹2,000 gate is implemented in the commerce layer. The first preview records a five-minute prompt tied to the exact cart hash. A first-call acknowledgement flag cannot bypass the prompt; a later acknowledgement is accepted only for the same unchanged cart. Genie asks the user first.

## ETA and order simulation

Delivery ETA is dish preparation time plus travel time. Distance uses haversine between restaurant coordinates and profile coordinates. Until a production geocoder is added, missing profile coordinates fall back to the mean restaurant coordinates for the saved city; this fallback is exposed in the code and documented in the UI/README. Travel speed is a transparent 25 km/h approximation.

The simulator derives order status from elapsed time since creation. That means no background worker is required for this demo; every track request advances the saved status. Status order is `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`. A cancellation before `DELIVERED` moves the order to `CANCELLED`.

## Key trade-offs and next improvements

- SQLite keeps the project portable for the challenge. Production multi-instance deployment should move to PostgreSQL and use migrations.
- Deterministic Genie remains the default for repeatable evaluation. Optional model-backed planning uses the same shared tool interface and a deterministic dish allowlist; `place_order` is intentionally withheld from the model and remains behind an application-controlled confirmation gate.
- Browser speech is an opt-in client capability. The app submits recognized text through the same chat API; it does not add a separate voice-ordering authority.
- ETA uses a simple city travel-speed approximation, not live traffic or address geocoding.
- The order simulator uses elapsed-time transitions rather than a queue/worker. A production service would consume provider webhooks or scheduled jobs.
- Add stronger email verification, password reset, rate limiting, structured audit logs and a real geocoder before production use.
