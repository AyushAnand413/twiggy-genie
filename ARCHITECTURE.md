# Twiggy Genie architecture

One FastAPI application serves three entry points. PostgreSQL holds the cart, approvals and receipts. A direct MCP order needs no language model.

```mermaid
flowchart TD
    Web[Browser] -->|Chat| Genie[Genie turn controller]
    Web -->|Storefront and account requests| REST[HTTP routes]
    Genie <-->|Structured intent| S[Sarvam 105B]
    Genie -->|Delegated bearer via Python SDK| MCP["/mcp"]
    Client[External assistant] -->|Bearer over Streamable HTTP| MCP
    MCP --> Core[Catalogue and commerce services]
    REST --> Core
    Core --> DB[(PostgreSQL)]
    Genie -->|Thread state and usage| DB
    DB --> Events[Order and cart snapshots]
    Events -->|SSE| Web
```

Start at [app/main.py](app/main.py). The hosted [Genie client](app/genie/mcp_client.py) uses the official SDK with an in-process ASGI transport. This avoids a second public network trip while retaining the authenticated route and tool schemas. External assistants reach that route over HTTPS. A short-lived delegation links Genie to the signed-in account.

## From a request to a receipt

Consider a vegetarian Bengaluru customer with a peanut allergy and a ₹500 budget. They ask for spicy food under ₹300 within 30 minutes.

1. [Genie](app/genie/turn.py) interprets the message in the current thread. Sarvam proposes structured intent. Python validates it and resolves references against displayed choices. A bare "make it two" without a clear target needs a question. With one selected line it means set the quantity to two.
2. [Search](app/catalog/search.py) applies the conditions to each dish. One dish must satisfy them together. "Under ₹300" caps integer prices at ₹299. The saved diet and allergy still apply when omitted from the message.
3. "Add the first one" selects a displayed ID. Genie checks the menu and cart. The [cart service](app/commerce/cart.py) prices the proposed basket from catalogue rows. Two ₹272 portions would cost ₹544, so that edit fails and leaves the previous basket intact.
4. [Checkout](app/commerce/checkout.py) returns a review. Genie displays it and waits for an affirmative answer to that revision. A yes to an offer of alternatives authorizes a search only.
5. A successful placement creates a receipt and clears the cart. Read the order by its returned ID. The browser receives status updates independently of the conversation.

## Tool boundary

[Registration](app/transport/mcp/tools.py) and [input and result models](app/commerce/contracts.py) define the wire contract. Use discovery for complete schemas. Owners come from authentication. The server determines prices and approval stage.

| Tool | Responsibility |
| --- | --- |
| `search_restaurants` | Rank matching restaurants and qualifying dishes with prices and ETAs. |
| `get_menu` | Return variants and eligibility reasons for one restaurant. |
| `view_cart` | Read the current basket and version before an edit. |
| `add_to_cart` | Add, set, replace or remove. Destructive edits need the current version. Switching restaurants requires a separate acknowledgement. |
| `preview_order` | Reprice and validate the basket, then issue a timed confirmation ID. |
| `place_order` | Consume a valid review and return either a second review or the receipt. |
| `track_order` | Return the owner's current stage and cancellation eligibility. |
| `cancel_order` | Cancel before preparation and restore tracked stock once. |

HTTP rejects invalid authentication before dispatch. A known tool can return `isError` with a business code such as `OVER_BUDGET`. A successful empty search means the filters yielded no matches. Clients should read structured content once and avoid feeding duplicate text representations to a model.

## Identity

`app/accounts/routes.py` handles HTTP, cookies and error status codes. `schemas.py` validates inputs and `service.py` owns account transactions. `app/core/security.py` supplies credential and CSRF checks. `app/core/database.py` creates sessions from `app/core/settings.py` configuration.

- A regular customer sends a login, password and profile to `POST /api/signup`. The profile needs a city, address, latitude, longitude, diet and allergen list. Login names are case-insensitive. Passwords use Argon2id.
- `POST /api/login` returns a CSRF token and sets a 12-hour Secure, HttpOnly browser cookie. Use `GET /api/profile` to recover the CSRF token. Include it in `X-CSRF-Token` for profile edits, assistant-token issuance, revocation and logout.
- `PATCH /api/profile` increments the revision for a material change. Submit the address and both coordinates together when moving. This keeps future travel estimates tied to the displayed destination.
- `POST /api/me/tokens` creates a one-hour assistant token for the current account. `DELETE /api/me/tokens/{id}` revokes it. Logout revokes the browser session. A separate assistant token has its own lifetime.
- `POST /api/eval/token` always creates a fresh user, profile, empty cart and two-hour bearer token in one transaction. Missing budgets default to ₹1,000. City-only test users receive simulated points defined in `app/catalog/cities.py`. Supported diets are veg, Jain, eggetarian and nonveg, all lowercase on the wire.
- Only credential digests are stored. The server checks purpose, expiry and revocation for each request. An MCP session ID cannot select an owner. Browser cookies cannot authenticate MCP. The database counts login, signup and token requests separately by source IP and minute.

## Data ownership and concurrency

| State | Invariant |
| --- | --- |
| Users, profiles, credentials and delegations | A credential resolves one owner. A profile revision identifies the delivery details and food rules reviewed. |
| Restaurants and dishes | The importer preserves 120 restaurant IDs and 3,000 dish IDs. Descriptions are untrusted and excluded from model-facing results. |
| Carts and lines | One basket per user and one restaurant per basket. The cart version changes on edits. |
| Reviews and requests | A review binds an owner to a snapshot. A request record supports retries using the original inputs. |
| Orders and order lines | A receipt preserves the purchased basket and destination independently of later edits. |
| Threads and turns | Revisions protect pending questions from stale tabs. Retrying a completed turn ID replays its events. |

[Write operations](app/commerce/operations.py) lock the owner row so concurrent edits and checkout for one customer serialize. The version check rejects a stale replacement after another tab changes the basket. [Food rules](app/commerce/policy.py) enforce diet, Jain eligibility, listed allergens, open status, city and whole-cart budget. The dataset supplies no stock counts. [Inventory](app/commerce/inventory.py) only debits explicitly tracked rows, which allows isolated last-serving tests.

## Why confirmation lives in code

A model can misunderstand a reply. An external assistant can bypass Genie entirely. Both must present a valid confirmation ID to commerce. A direct client is responsible for asking its human for approval. The server can verify the credential and reviewed state, but cannot observe that conversation.

```mermaid
sequenceDiagram
    participant C as Client
    participant T as Commerce
    participant D as PostgreSQL
    C->>T: preview_order
    T->>D: Save owner, snapshot, stage and deadline
    T-->>C: Review and first ID
    C->>T: place_order after approval
    T->>D: Check owner, state, deadline and fresh quote
    opt Total above ₹2,000
        T-->>C: Second review and distinct ID
        C->>T: place_order after another approval
        T->>D: Repeat checks against original deadline
    end
    T->>D: Record order, consume review and clear cart atomically
    T-->>C: Receipt
```

A review expires after five minutes. The snapshot includes line items, prices, cart version, destination, profile revision and restrictions. A same-price swap still changes it. A new preview supersedes the previous one. Checkout checks database time after lock waits and checks the placement timestamp before committing. Failed placement rolls back stock allocation. At exactly ₹2,000 one approval suffices. Eight ₹272 portions total ₹2,176 and require two.

[Genie approval recovery](app/genie/approvals.py) uses a digest in thread state and an active owner-scoped database record. A different worker can resolve a still-valid review. An expired or changed review requires a fresh preview.

## Time, streaming and memory

- [Delivery ETA](app/catalog/eta.py) assumes parallel cooking. Add the longest preparation time to the great-circle travel time at 20 km/h rounded up to whole minutes. City-only profiles use simulated coordinates. The catalogue open flag controls availability.
- [Order status](app/commerce/orders.py) uses elapsed database time since placement. The simulator changes from PLACED to ACCEPTED at 20 seconds, PREPARING at 40, OUT_FOR_DELIVERY at 70 and DELIVERED at 100. Cancellation must finish before 40 seconds. No background job is needed after a restart.
- [Chat SSE](app/genie/chat.py) streams tool events and chunks of verified reply text. Sarvam produces structured intent, so the first text chunk follows validation. [Browser events](app/web/events.py) carry cart and delivery updates. Snapshot refresh provides a fallback.
- [Opt-in memory](app/genie/history.py) looks at up to ten delivered, uncancelled orders in the same city within 90 days. Suggestions must still pass current menu checks. Voice input fills an editable draft. It cannot place an order by itself.

See the [setup and client guide](README.md) and [evaluation evidence](EVALUATION.md). The [remote SDK test](tests/test_remote_mcp.py) exercises both successful orders and invalid requests across two accounts.
