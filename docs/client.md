# Setup and client guide

[Project overview](../README.md) · [System architecture](../ARCHITECTURE.md) · [Local setup](#run-locally) · [Evaluation instructions](#run-the-evaluation-locally)

## Connect an MCP client

Use the same test account for the examples below. Connect using **Streamable HTTP** at `https://twiggy-genie-navy-five.vercel.app/mcp`. Each successful `POST /api/eval/token` creates a fresh profile, empty cart and two-hour bearer. Keep the same token throughout a task.

```powershell
$base = "https://twiggy-genie-navy-five.vercel.app"
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$identity = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $profile
$headers = @{Authorization = "Bearer $($identity.token)"}
Invoke-RestMethod -Uri "$base/api/restaurants/R001/menu" -Headers $headers
```

In a separate terminal, run `npx @modelcontextprotocol/inspector`, select Streamable HTTP through the Inspector proxy, enter the MCP URL and set the `Authorization` header to `Bearer <token>` using the value in `$identity.token`. Connect and list tools. Keep the token out of screenshots and logs.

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

## Search for a meal

For the Bengaluru test profile, call `search_restaurants` with the following arguments. The customer wants a spicy vegetarian dish under INR 300 within 30 minutes. The profile already excludes peanuts.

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

Delivery uses the saved coordinates. When only a city is supplied, Twiggy uses a fixed location in that city. Haversine distance assumes a 6,371 km Earth radius. Round travel time up to whole minutes at 20 km/h and add the longest preparation time once for a single kitchen.

## Find a restaurant by name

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

## Menu filters

Both interfaces accept the same four optional filters. For example, ask for `get_menu` with `{"restaurant_id":"R085","max_price":272,"min_spice":4,"veg_only":true,"exclusions":["dairy"]}`. The matching REST request is `GET /api/restaurants/R085/menu?max_price=272&min_spice=4&veg_only=true&exclusions=dairy`. Repeat only `exclusions` for additional labels.

Price and spice bounds include the specified values. Extra exclusions flag conflicting items alongside the saved profile rules. Read `eligible` and `reasons` before making a suggestion. An empty menu after filtering is a successful lookup. A closed restaurant remains browsable. A missing restaurant returns `NOT_FOUND`.

Use `structuredContent` for application logic. For text-only clients the first content block summarizes availability and the second contains the same menu as JSON. If `isError` is true, the first block holds a code and the next explains how to recover.

## Chat protocol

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

Replace the connection values before running. Check `GET /ready` after seeding. Use HTTPS for secure browser cookies. Direct MCP tools work without a model key. For natural language and voice, supply `SARVAM_API_KEY` securely and set `GENIE_LIVE=true` in the server environment before startup. Live requests incur provider charges. Usage is recorded without an application spending cap.

### Test voice in the browser

Use HTTPS or a loopback address such as `http://127.0.0.1:8000`. Open **Ask Genie**, tap the microphone and grant browser permission. After you pause, check that an editable transcript appears before you send anything. Try **Listen** on a reply. The speaker toggle also enables automatic playback for dictated requests.

Speech uses the same Sarvam key as chat. Each transcription and spoken reply uses credits. Check `model_usage` for estimates by model. The text evaluation below does not measure speech quality, latency or cost.

## Run the evaluation locally

Download the [organiser dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) and extract `intents.json`. In an activated shell, set `SARVAM_API_KEY` privately and replace the database and file paths below. This reproduces the cases locally. Hosted timings can differ. The runner starts its own local server, migrates and seeds a random schema, then drops that schema. The test database name must end in `_test`.

```powershell
$env:TEST_DATABASE_URL = "postgresql://USER:PASSWORD@localhost:5432/twiggy_test"
$env:INTENTS_PATH = "C:\data\twiggy_genie_v1\intents.json"
$env:GENIE_SUITE = "journeys"
$env:GENIE_CASES = "25"
python -m pytest evals/journeys.py -qs
```

This paid run uses cases O01–O25 in file order. Set `GENIE_CASES` to `40` for the entire set. The runner prints the aggregate metrics and saves private case records under `.local/evaluations/`. Report interrupted runs as incomplete.

For the regression suite run `python -m pytest -q` with the isolated test database configured. The [SDK integration test](../tests/test_remote_mcp.py) also passed against the hosted endpoint with two fresh users.
