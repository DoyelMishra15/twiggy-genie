# Twiggy Genie — Round 2 local release candidate

**Release check:** 26 December 2026, 17:00 IST  
**Challenge:** India AI Open · AI Engineer · Build

## Verified locally

- 45 unit and regression tests passed. The MCP-SDK-dependent contract-test module was skipped locally because the MCP package could not be installed in the offline build environment. Three SDK-backed contract checks are included and configured in the GitHub Actions workflow after dependencies are installed.
- All 40 supplied intents were evaluated using the deterministic agent and a fixed 12:00 Asia/Kolkata availability clock.
- 38/40 conversational tasks completed (95%); 96/98 checks passed (97.96%).
- Zero diet/allergen constraint violations.
- Three proposed alternatives were added only after an explicit simulated user acceptance. One of those flows additionally required the separate acknowledgement for a cart above ₹2,000.
- Two dessert requests were safely deferred because the supplied Mumbai and Hyderabad city catalogues have no matching dessert record.
- The original two JSON catalogues, two CSV catalogues, intent file and dataset README are included; each matches the uploaded source dataset byte-for-byte.
- Python compilation and JavaScript syntax checks passed.

## Included

FastAPI commerce API, authenticated Streamable HTTP MCP server, Genie chat UI, commerce/order simulator, structured guardrails, evaluation runner and results, tests, Docker/Render configuration, CI workflow, README, architecture and evaluator walkthrough.

## Release gates still owned by the project submitter

1. Install `requirements.txt` in a network-enabled environment and run `python -m pytest -q` so the three MCP-SDK contract checks execute rather than skip.
2. Start the server and run `python scripts/mcp_smoke.py --base-url http://localhost:8000`; then independently connect MCP Inspector, Claude Desktop or Cursor.
3. Create the required public GitHub repository, push the project, and verify the CI run. Do not fabricate commit dates or history.
4. Deploy with a unique `TOKEN_PEPPER` and persistent `DATABASE_PATH`; update allowed Host/Origin values to the actual Render URL.
5. Verify signup, ordering, confirmation, tracking, MCP tools and the site in an incognito browser. Keep the deployment available through 31 January as the brief requires.

This archive is a locally verified release candidate, not a claim of a deployed service or a completed independent MCP-client test.
