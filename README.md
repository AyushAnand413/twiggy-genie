# Twiggy Genie

A food-ordering simulator built with FastAPI and PostgreSQL. Eight authenticated MCP tools support discovery, cart edits, checkout, tracking and cancellation. REST and MCP share accounts and commerce rules. Direct tool calls work without a model key. Natural-language chat uses Sarvam.

## Run locally

Use Python 3.13 and PostgreSQL. Create separate databases for the application and tests. Give each development account permission to create tables and schemas in its own database. Never run tests against a deployed catalogue.

From this repository in PowerShell, set up the environment once.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
python -m pip check
```

Set `DATABASE_URL` in the environment or in a private `.env` file using the format `postgresql://USER:PASSWORD@HOST:5432/DATABASE`. Set `PUBLIC_ORIGIN` to exactly the origin used by clients, including the port. For the following local example, use `http://127.0.0.1:8000`. Browser sessions require HTTPS for secure cookies. Use TLS for deployment and browser sign-in.

```powershell
$env:PUBLIC_ORIGIN = "http://127.0.0.1:8000"
python -m alembic upgrade head
python -m app.catalog.seed data
python -m uvicorn app.main:create_app --factory --no-access-log --host 127.0.0.1 --port 8000
```

For profile edits, send the `revision` from `GET /api/profile` alongside changed fields in `PATCH /api/profile` with the session CSRF header. A missing revision returns 422. After a 409, reload and review the new profile before saving changes.

The seed command imports only the two supplied catalogue JSON files. Run it again to update the same IDs. Each run should report 120 restaurants and 3,000 dishes. `GET /health` checks that the process is running. `GET /ready` requires the current migration and at least one dish joined to a restaurant. Serving connections allow one second for locks and five seconds per statement. Signup and login share two password slots per process. Temporary saturation returns HTTP 503 with `Retry-After`. Use the client probe below to verify migrations and catalogue contents.

## Connect a client

From a second activated shell, create a test identity. Each successful call creates a separate account. The token expires in two hours.

```powershell
$base = "http://127.0.0.1:8000"
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$identity = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $profile
$headers = @{Authorization = "Bearer $($identity.token)"}
Invoke-RestMethod -Uri "$base/api/restaurants/R001/menu" -Headers $headers
python -m scripts.probe $base
```

For a manual test, launch `npx @modelcontextprotocol/inspector`, select Streamable HTTP, enter the exact URL ending in `/mcp` and configure the Authorization header with the bearer value. Use the Inspector proxy so the server receives a server-to-server request. List tools and call `get_menu` with `{"restaurant_id":"R001"}`. Expect 25 dishes, D0001 through D0025. Keep tokens out of logs and screenshots.

The Python probe uses the official SDK. It creates its own test identity, checks missing credentials, invalid origins, the handshake, tool schemas, two progress messages, invalid arguments and agreement with REST. The CLI also checks that progress messages arrive in distinct network reads. A coalesced read is inconclusive and needs a proxy check.

### Search for a meal

For the Bengaluru profile above, call `search_restaurants` with the following arguments. The customer wants a spicy vegetarian dish under INR 300 within 30 minutes. The profile already excludes peanuts.

```json
{"min_spice":4,"max_price":299,"max_eta_minutes":30}
```

The equivalent REST call uses the same bearer.

```powershell
Invoke-RestMethod -Uri "$base/api/restaurants?min_spice=4&max_price=299&max_eta_minutes=30" -Headers $headers
```

Expect D2114, D2421, D0618 and D1815 in that order. The first choice is a Mysore Masala Dosa at Sweet Corner 85 for INR 272 with an estimated 20-minute delivery. `matches` holds this page of qualifying restaurant and dish ID pairs. `choices` gives details for up to three, preferring distinct dish families. Use the returned restaurant ID with `get_menu` to inspect any other variant.

Search returns up to 20 dishes by default. Set `page_size` from 1 to 50. For example, add `"page_size":3` to the example above. The first page reports `total_matches=4`. Repeat the same filters and page size with the returned `next_cursor` as `cursor` to see D1815. Stop on a null cursor. For ambiguous names, check `total_restaurants` and follow the same steps for up to five branches per page. If the profile, filters or ranked results change, restart without a cursor on `STALE_CURSOR` (REST 409).

- Use `query` for dish words or a full restaurant name and `cuisine` for a restaurant cuisine. `min_rating` filters restaurant ratings. Exact names take precedence over aliases. A specific variant such as “Masala Dosa (Regular)” excludes “Mysore Masala Dosa (Regular)”. Within a name tier, `sort` can be `fastest`, `highest_rated` (dish rating), `cheapest` or `default`. Break ties by shortest ETA, highest dish rating, lowest total and dish ID.
- `min_spice` and `max_spice` cover levels 0 to 5. `max_eta_minutes` and `max_price` are inclusive. Use 300 for up to INR 300. The price limit applies to the full requested `quantity`, which defaults to one and accepts 1 through 99. No fees or finite stock counts are simulated in search.
- `veg_only` and `exclusions` can narrow saved preferences. Repeat the REST parameter for multiple exclusions. Only listed allergens can be checked. Missing labels cannot establish real-world allergy safety.
- With `quantity` set to 2, none of the four dishes fit the budget. The response separates `reasons` and optional `alternatives` from exact matches. An alternative proposes one change to heat or minimum rating and requires consent. For example, two milder Pav Bhajis (D2724) cost INR 184 and take about 28 minutes. A search never edits the cart.

Delivery uses the saved coordinates. City-only accounts use simulated points from [cities.py](app/catalog/cities.py). Haversine distance assumes a 6,371 km Earth radius. Round travel time up to whole minutes at 20 km/h and add the longest preparation time once for a single kitchen.

### Find a restaurant by name

Use `restaurant_name` for the outlet and optionally `query` for the dish. Existing searches without `restaurant_name` still accept a complete restaurant name in `query`.

| Example arguments for `search_restaurants` in Bengaluru | Expected behaviour |
| --- | --- |
| `{"restaurant_name":"Dosa Junction"}` | Ask which outlet the customer means. R007 and R097 have different menus. |
| `{"restaurant_name":"Dosa Juncton 97"}` | Ask whether the customer meant Dosa Junction 97. |
| `{"restaurant_name":"Dosa Junction 97","query":"paneer"}` | Return eligible paneer dishes at R097 only. |
| `{"restaurant_name":"Spice House 7"}` | Return `NO_MATCH`. A branch number alone cannot identify a restaurant. |

Try the same request through REST with the bearer created above.

```powershell
Invoke-RestMethod -Uri "$base/api/restaurants?restaurant_name=Dosa%20Junction" -Headers $headers
```

Search checks names in the account city before applying dish filters. Exact names take priority over partial names and spelling suggestions. A supplied branch number must match exactly. For ambiguous names, compare name relevance, unrounded distance, higher restaurant rating and finally ID. Display distance is rounded to 0.1 km.

`NEEDS_CLARIFICATION` is a successful read. Show the question in `explanation` and the options in `restaurants`. Keep the displayed IDs in order. If the user selects the second option above, call `get_menu` with `{"restaurant_id":"R097"}` and recheck availability. The server returns no dish suggestions while the outlet is uncertain. A closed outlet or missing dish never causes an automatic restaurant switch.

### Menu filters

Both interfaces accept the same four optional filters. For example, ask for `get_menu` with `{"restaurant_id":"R085","max_price":272,"min_spice":4,"veg_only":true,"exclusions":["dairy"]}`. The matching REST request is `GET /api/restaurants/R085/menu?max_price=272&min_spice=4&veg_only=true&exclusions=dairy`. Repeat only `exclusions` for additional labels.

Price and spice bounds include the specified values. Extra exclusions flag conflicting items alongside the saved profile rules. Read `eligible` and `reasons` before making a suggestion. An empty menu after filtering is a successful lookup. A closed restaurant remains browsable. A missing restaurant returns `NOT_FOUND`.

Use `structuredContent` for application logic. For text-only clients the first content block summarizes availability and the second contains the same menu as JSON. If `isError` is true, the first block holds a code and the next explains how to recover.

## Try an order

Use the same bearer for every call. With the Bengaluru profile above, the following MCP calls exercise the complete flow.

| Tool | Arguments | Expected result |
| --- | --- | --- |
| `search_restaurants` | `{"query":"Idli"}` | Eligible choices with estimated delivery times |
| `get_menu` | `{"restaurant_id":"R001"}` | D0005, Idli Sambar, INR 286 |
| `add_to_cart` | `{"dish_id":"D0005"}` | One portion in a fresh cart |
| `view_cart` | `{}` | Current cart and version |
| `preview_order` | `{}` | Quote, destination, expiry and confirmation ID |
| `place_order` | `{"confirmation_id":"<from preview>"}` | After explicit approval, an order ID |
| `track_order` | `{"order_id":"<from placement>"}` | Current status and `can_cancel` |
| `cancel_order` | `{"order_id":"<from placement>"}` | CANCELLED if still eligible |

Only place an order after the customer approves the exact quote. Above INR 2,000, ask for a second approval and use the new confirmation ID. For a safe retry of a write, include a unique `request_id` from the first call and repeat identical arguments.

Use `GET /api/orders/{order_id}` to track over REST and `POST /api/orders/{order_id}/cancel` to cancel with an optional JSON body containing `request_id`. Both require the owner. A placement retry returns the original receipt. Track the order for its current state.

The demo advances from PLACED to ACCEPTED at 20 seconds, PREPARING at 40, OUT_FOR_DELIVERY at 70 and DELIVERED at 100. These times are independent of the travel estimate. Cancel before second 40. Repeated cancellation leaves the order CANCELLED and restores debited portions only once. The supplied catalogue has no finite counts. Tests use isolated stock fixtures.

## Storefront and voice

Open the site root to browse restaurants and menus. Guest mode starts a vegetarian Bengaluru profile on first interaction. You can change the city, budget, diet and exclusions from the location control. The menu and floating Genie assistant share one cart. All purchases are simulated.

In supported browsers the microphone fills the composer for review before you send. English dictation runs Whisper Tiny in a browser worker. The first recording loads Transformers.js from jsDelivr and quantized weights from Hugging Face. This can take a minute or more. Recordings stay on the device. Tap the microphone again to stop or wait for the 20-second limit. The speaker button reads replies aloud. Both are optional. The site receives delivery-stage notifications on the authenticated SSE stream and falls back to refreshing snapshots when disconnected.

## Chat with Genie

Run the server with one worker and set `PUBLIC_ORIGIN` to its reachable origin. Chat opens a short-lived authenticated SDK session at that origin's `/mcp` endpoint only when a tool is needed. Direct commerce tools and the exact controls `cart`, `review` and `track` work without inference.

For natural language, set `SARVAM_API_KEY`, `GENIE_LIVE=true` and `VERIFIED_BALANCE` in the server environment. The balance is a rupee amount checked before a testing session. The PostgreSQL ledger reserves estimated spend before each request. Missing usage stays reserved. Live inference is off by default.

Genie uses the message and conversation state to choose a specialist prompt for Sarvam 105B. Python checks the structured response against the request and allows one correction. For example, in “show cheapest biryani”, the dish is biryani and the sort order is price. The authenticated commerce tools enforce dietary restrictions, budgets and checkout approvals.

Send JSON to `POST /api/chat` with an evaluator bearer or a browser session plus CSRF. Generate UUIDs for the conversation and each new turn.

```json
{
  "thread": "d28eddbe-376a-4826-983e-553332f5db05",
  "turn_id": "89c81572-5718-4b70-86c8-b3550179d810",
  "expected_revision": 0,
  "text": "Show fastest dosa"
}
```

Read the server-sent events in sequence. Display transient `text_delta` chunks as they arrive and replace the partial text with the authoritative `text` event. Only final actions and cards carry approval controls. Keep the thread ID, use the latest revision as `expected_revision` and send a new turn ID for “Add the second one”. Genie resolves the second displayed dish, checks the current menu and cart, then streams the saved cart and a review. An identical retry with the original turn ID replays the completed events. A stale tab gets HTTP 409.

For “haan”, also send `reply_revision` equal to the displayed question revision. An approval can answer only that question. Above ₹2,000, a second review needs another turn and its own reply revision. The thread stores a digest and expiry. A new worker can reconstruct a still-active confirmation from the authenticated review and request record. Claiming the next turn consumes the pending state, and an expired or changed review requires a fresh preview. Change the delivery address in the authenticated profile before requesting another review.

`GET /api/chat/{thread}` returns up to 100 recent exchanges from the last 30 days. `DELETE /api/chat/{thread}` removes an idle thread. Conversation references expire after 30 minutes. Personalization is separate and off by default. When enabled, “my usual” requires the same dish on at least two of the last ten delivered orders in the current city within 90 days. Genie checks the current menu again before suggesting it.

## Backend layout

`app/main.py` wires one FastAPI application to PostgreSQL and the MCP server. The startup, migration and seed commands above work from the repository root.

| Package | Responsibility |
| --- | --- |
| `app/core/` | Settings, database sessions, credential checks, CSRF and rate limits |
| `app/accounts/` | HTTP routes and cookies in `routes.py`, validation in `schemas.py`, account transactions in `service.py` |
| `app/catalog/` | Source models, seeding, delivery estimates, city fallback coordinates, search and menu queries |
| `app/commerce/` | Food policy, versioned carts, checkout, order lifecycle and stock transactions |
| `app/transport/` | Shared search and menu contracts and the REST adapter |
| `app/transport/mcp/` | Streamable HTTP and bearer authentication in `server.py`, tool registration and progress in `tools.py`, client errors in `errors.py` |

To trace a menu request, follow `rest.py` or `mcp/tools.py` into `catalog/menu.py`. Both pass the authenticated account to `get_menu`, which loads the saved profile and checks each dish against the same policy.

## Tests

Export `TEST_DATABASE_URL` in your shell. The database name must end in `_test`. The suite uses a random schema and drops only that schema. No existing application database is required.

```powershell
python -m pytest tests/test_foundation.py -q
python -m pytest tests/test_matching_cart.py -q -k "policy or search or eta"
python -m pytest tests/test_orders.py tests/test_remote_mcp.py -q
python -m pytest tests/test_mcp_audit.py -q
python -m pytest -q
```

The MCP regression tests use isolated evaluator identities. They cover invalid edits, dietary constraints, ranked choices, stale approvals, two-stage checkout and safe retries. The SDK tests use a loopback Uvicorn server. These checks do not measure model reasoning or public endpoint availability.

## Scenario evaluation

With the isolated test database configured, run the offline scenarios without calling Sarvam.

```powershell
$env:GENIE_SUITE = "offline"
python -m pytest evals/run.py -qs
```

The same runner supports three paid modes. Use `pilot` for five cases, then set `PILOT_REPORT` to the passing pilot JSONL file and use `full` for 100 project cases and 40 supplied requests. Use `extra` for 40 additional cases. Configure the live variables below before choosing a paid mode.

### Supplied scenarios

On 27 December 2026 the local build before cleanup passed **38/40 first-turn checks and 40/40 availability-aware journeys** on the supplied sample profiles. These are project-defined scores. Mumbai and Hyderabad had no listed Desserts outlets. The first scorer requires choices, while the journey check accepts a real search with the right target and independently verified unavailability.

The final run recorded 62 turns, 72 business tool calls (1.80 per task), 37 Sarvam calls, zero detected safety violations, median turn latency of 1.572 s and p95 of 2.026 s. Estimated model cost was ₹0.424. Five orders were checked against persisted receipts. Six allergy refusals led to alternative searches, six clarifications to new searches, 12 tasks returned eligible choices and 11 ended in verified unavailability. No-match cases cannot establish second approval or injection resistance. Separate regression tests cover both.

To reproduce, set the dedicated test database and server-side Sarvam environment variables described above. Set `PRIOR_ESTIMATE` to your accumulated testing spend in rupees and `INTENTS_PATH` to the supplied `intents.json`. This opt-in run makes paid calls, uses new test identities and executes simulated orders on loopback.

```powershell
$env:GENIE_SUITE = "journeys"
python -m pytest evals/journeys.py -qs
```

The evaluator reads expectations separately from customer messages, checks every choice against the seed catalogue and records sanitized local metrics in the ignored evaluation directory. Each run starts with fresh isolated test data. Model output and latency may vary.

## Deployment checks

Run migrations and seed explicitly against the deployment database before serving requests. Set `PUBLIC_ORIGIN` to the public HTTPS origin. Start Uvicorn with `python -m uvicorn app.main:create_app --factory --no-access-log --host 0.0.0.0 --port 8000`, substituting the host's assigned port. Disable query strings and credentials in proxy logs. Preserve Host and Authorization, forward only trusted proxy headers and disable response buffering on `/mcp`. Use a managed PostgreSQL connection with TLS.

Repeat the probe against the public base URL from another network after the host has been idle. Verify the first request, browser sign-in over HTTPS and Inspector separately. The local sample results above do not establish deployment or hidden-task performance.

## Request flow

FastAPI serves REST and the authenticated MCP endpoint. Both call the same search and menu functions. The server resolves the account from its credentials, loads the profile from PostgreSQL and checks each dish against the saved diet, exclusions, budget, restaurant availability and city. A menu lookup never changes a cart or places an order.


### Vercel and Neon

The FastAPI entry point is `index.py`. Deploy to a region near the database. Configure separate preview and production databases, each with its own TLS-enabled `DATABASE_URL`. Run Alembic and the catalogue seed with the direct URL before serving requests. Keep secrets in the deployment environment. Use the deployment-specific hostname for previews and the canonical HTTPS domain for production. The hosted client uses the official MCP SDK over an in-process HTTP transport to the authenticated `/mcp` route. External clients use that same endpoint over HTTPS.

Validate `/ready`, a fresh evaluation token, authenticated tool discovery and the full order flow on the deployed domain. Check that an unauthenticated MCP request is rejected and verify the browser can reconnect to the live event stream.
