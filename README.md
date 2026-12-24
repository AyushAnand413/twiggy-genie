# Twiggy Genie

A food-ordering simulator built with FastAPI and PostgreSQL. This first release supports customer accounts, isolated evaluator identities and one read-only MCP tool, `get_menu`. Search, cart edits, purchases, chat and scored evaluations are future work. No model key is needed.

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
python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

The seed command imports only the two supplied catalogue JSON files. Run it again to update the same IDs. Each run should report 120 restaurants and 3,000 dishes. `GET /health` checks that the process is running. `GET /ready` also checks database connectivity. Use the menu probe below to verify migrations and catalogue contents.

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

For a manual test, launch `npx @modelcontextprotocol/inspector`, select Streamable HTTP, enter the exact URL ending in `/mcp` and configure the Authorization header with the bearer value. Use the Inspector proxy so the server receives a server-to-server request. List tools and call `get_menu` with `{"restaurant_id":"R001"}`. Expect 25 dishes, D0001 through D0025. Keep tokens out of logs and screenshots. The first implementation exposes only the menu tool.

The Python probe uses the official SDK. It creates its own test identity, checks missing credentials, invalid origins, the handshake, tool schemas, two progress messages, invalid arguments and agreement with REST. The CLI also checks that progress messages arrive in distinct network reads. A coalesced read is inconclusive and needs a proxy check.

### Menu filters

Both interfaces accept the same four optional filters. For example, ask for `get_menu` with `{"restaurant_id":"R085","max_price":272,"min_spice":4,"veg_only":true,"exclusions":["dairy"]}`. The matching REST request is `GET /api/restaurants/R085/menu?max_price=272&min_spice=4&veg_only=true&exclusions=dairy`. Repeat only `exclusions` for additional labels.

Price and spice bounds include the specified values. Extra exclusions flag conflicting items alongside the saved profile rules. Read `eligible` and `reasons` before making a suggestion. An empty menu after filtering is a successful lookup. A closed restaurant remains browsable. A missing restaurant returns `NOT_FOUND`.

Use `structuredContent` for application logic. For text-only clients the first content block summarizes availability and the second contains the same menu as JSON. If `isError` is true, the first block holds a code and the next explains how to recover.

## Backend layout

`app/main.py` wires one FastAPI application to PostgreSQL and the MCP server. The startup, migration and seed commands above work from the repository root.

| Package | Responsibility |
| --- | --- |
| `app/core/` | Settings, database sessions, credential checks, CSRF and rate limits |
| `app/accounts/` | HTTP routes and cookies in `routes.py`, validation in `schemas.py`, account transactions in `service.py` |
| `app/catalog/` | Source models, seeding, city fallback coordinates and the shared menu query |
| `app/commerce/policy.py` | Eligibility checks for a single portion |
| `app/transport/` | Shared menu contracts and the REST adapter |
| `app/transport/mcp/` | Streamable HTTP and bearer authentication in `server.py`, tool registration and progress in `tools.py`, client errors in `errors.py` |

To trace a menu request, follow `rest.py` or `mcp/tools.py` into `catalog/menu.py`. Both pass the authenticated account to `get_menu`, which loads the saved profile and checks each dish against the same policy.

## Tests

Export `TEST_DATABASE_URL` in your shell. The database name must end in `_test`. The suite uses a random schema and drops only that schema. No existing application database is required.

```powershell
python -m pytest tests/test_foundation.py -q
python -m pytest -q
```

## Deployment checks

Run migrations and seed explicitly against the deployment database before serving requests. Set `PUBLIC_ORIGIN` to the public HTTPS origin. Start Uvicorn with `python -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000`, substituting the host's assigned port. Preserve Host and Authorization, forward only trusted proxy headers and disable response buffering on `/mcp`. Use a managed PostgreSQL connection with TLS.

Repeat the probe against the public base URL from another network after the host has been idle. Verify the first request, browser sign-in over HTTPS and Inspector separately. No live deployment or measured evaluation score is claimed here.

## Request flow

FastAPI serves REST and the authenticated MCP endpoint. Both call the same menu function. The server resolves the account from its credentials, loads the profile from PostgreSQL and checks each dish against the saved diet, exclusions, budget, restaurant availability and city. A menu lookup never changes a cart or places an order.
