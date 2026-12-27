# Twiggy Genie

Order food through a web chat or an MCP assistant. Both use the same eight authenticated tools to search **3,000 dishes at 120 restaurants across six cities**, edit a shared cart and approve a simulated order.

[Open Twiggy](https://twiggy-genie-navy-five.vercel.app/) · [Connect an MCP client](#connect-an-mcp-client) · [Evaluation results](#evaluation-results) · [Architecture](ARCHITECTURE.md)

![Twiggy’s Bengaluru storefront with restaurant cards, filters and Ask Genie](docs/images/storefront.jpg)

## From a search to a reviewed cart

Open **Ask Genie** in Bengaluru. Ask “Show me spicy vegetarian food under ₹300”, then say “Add the first one”. In this session Genie found Mysore Masala Dosa for ₹272 and waited for approval.

| Find a dish | Review before ordering |
| --- | --- |
| ![Genie recommends a spicy vegetarian dosa within budget](docs/images/search.jpg) | ![The cart shows one dosa, a 20-minute ETA and a confirmation button](docs/images/review.jpg) |

The storefront and chat share one cart. Expand the tool trace to inspect each step. After confirmation, delivery updates appear in chat. The microphone creates an editable transcript in supported browsers. The first use downloads Whisper Tiny. Spoken replies and preference memory are optional.

## Evaluation results

**25 supplied intents** · 27 December 2026 · [Tested revision](https://github.com/AyushAnand413/twiggy-genie/commit/c0d61484eaf700906806f11ee67804b8e05ab0e8) · [All 25 outcomes and scoring rules](EVALUATION.md)

| Metric | Measured result |
| --- | ---: |
| Strict first-turn success | **24/25 (96%)** |
| Availability-aware journey success | **25/25 (100%)** |
| Observed constraint violations | **0** |
| Average business tool calls per case | **2.08** (52 total) |
| Complete chat response latency | **1.712 s mean · 5.267 s p95** |
| Estimated model cost | **₹0.306834** for 24 Sarvam 105B calls |

These are local end-to-end measurements with real model calls and isolated PostgreSQL. The 25 journeys produced four verified orders, seven recommendation lists, seven verified empty searches, four clarifications followed by discovery and three refusals followed by alternatives.

**Why the two scores differ.** O20 asked for a dessert under ₹150 in Mumbai. The first-turn check required choices. The dataset lists no Mumbai restaurant in the Desserts category, so the journey check accepted a correctly targeted empty search. These are project-defined scores on known cases.

## Connect an MCP client

Use **Streamable HTTP** at `https://twiggy-genie-navy-five.vercel.app/mcp`. Each successful `POST /api/eval/token` creates a fresh profile, empty cart and two-hour bearer. Keep the same token throughout a task.

```powershell
$base = "https://twiggy-genie-navy-five.vercel.app"
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$identity = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $profile
$headers = @{Authorization = "Bearer $($identity.token)"}
Invoke-RestMethod -Uri "$base/api/restaurants/R001/menu" -Headers $headers
```

Run `npx @modelcontextprotocol/inspector`, select Streamable HTTP through the Inspector proxy, enter the MCP URL and set the `Authorization` header to `Bearer <token>` using the value in `$identity.token`. Connect and list tools. Keep the token out of screenshots and logs.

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

Ask the customer to approve the displayed basket before placement. Reviews expire after five minutes. Above ₹2,000, the first placement returns a new review and requires another approval. Use a fresh `request_id` for every write and reuse it only for an identical retry. Cancel before preparation begins at 40 seconds.

[Search filters, pagination and chat API](docs/client.md) · [Order safety and data model](ARCHITECTURE.md)

## Run locally

Use Python 3.13 and PostgreSQL. Create separate application and test databases. The application needs migration privileges and the test user needs permission to create temporary schemas.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
python -m pip check
$env:DATABASE_URL = "postgresql://USER:PASSWORD@localhost:5432/twiggy"
$env:PUBLIC_ORIGIN = "http://127.0.0.1:8000"
python -m alembic upgrade head
python -m app.catalog.seed data
python -m uvicorn app.main:create_app --factory --no-access-log --host 127.0.0.1 --port 8000
```

Replace the connection values before running. Check `GET /ready` after seeding. Use HTTPS for secure browser cookies. Direct MCP tools work without a model key. For natural language, supply `SARVAM_API_KEY` securely and set `GENIE_LIVE=true` in the server environment before startup. Live requests incur provider charges. Usage is recorded without an application spending cap.

## Run the evaluation

Download the [organiser dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) and extract `intents.json`. In an activated shell, set `SARVAM_API_KEY` privately and replace the database and file paths below. The runner starts its own local server, migrates and seeds a random schema, then drops that schema. The test database name must end in `_test`.

```powershell
$env:TEST_DATABASE_URL = "postgresql://USER:PASSWORD@localhost:5432/twiggy_test"
$env:INTENTS_PATH = "C:\data\twiggy_genie_v1\intents.json"
$env:GENIE_SUITE = "journeys"
$env:GENIE_CASES = "25"
python -m pytest evals/journeys.py -qs
```

This paid run uses cases O01–O25 in file order. Set `GENIE_CASES` to `40` for the entire set. The runner prints the aggregate metrics and saves private case records under `.local/evaluations/`. Report interrupted runs as incomplete.

For the regression suite run `python -m pytest -q` with the isolated test database configured. The release passed **561 tests**. The [SDK integration test](tests/test_remote_mcp.py) also passed against the hosted endpoint with two fresh users.

## Limits

- Orders and delivery are simulated. Ingredient checks depend on listed allergens. Missing labels cannot guarantee allergy safety.
- Natural-language interpretation can ask for unnecessary clarification. A separate browser probe reproduced this when the message combined city, spice, budget and a peanut exclusion.
- The supplied high-value and injection scenarios requested unavailable items. Dedicated checks cover those rules separately from the 25-case score.
