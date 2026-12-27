# Twiggy Genie architecture

## 1. System overview

```mermaid
flowchart TB
    Browser["Browser · storefront and chat"]
    Model["Sarvam 105B"]
    Web["REST routes"]
    Chat["Genie · POST /api/chat"]
    SDK["Python MCP client"]
    MCP["Streamable HTTP · /mcp"]
    Core["Catalogue and commerce services"]
    Sync["Account sync"]
    DB[("Neon PostgreSQL")]
    Browser -->|Manual orders| Web
    Browser <-->|Chat and SSE| Chat
    Chat <-->|Intent and ranking| Model
    Chat --> SDK
    SDK -->|Delegated bearer via ASGI| MCP
    External["External MCP assistant"] -->|HTTPS with bearer| MCP
    Web --> Core
    MCP --> Core
    Core --> DB
    Chat -->|Threads and usage| DB
    Sync -->|Read account versions| DB
    Browser <-->|Version events| Sync
```

Vercel serves the [browser assets](public/) at the edge. [The Python entry point](index.py) creates [one FastAPI app](app/main.py). Its modules share a single deployment. Manual cart and checkout requests go through [REST](app/transport/rest.py). Genie and external assistants use the same eight MCP tools. Both routes reach the same Python commerce functions.

**Identity.** Browser writes use a session cookie and CSRF protection. Each successful `POST /api/eval/token` creates a fresh account, profile, empty cart and two-hour bearer. [Authentication](app/core/security.py) resolves the owner on every request. Client arguments cannot select another owner.

**Live updates.** [Browser sync](app/web/events.py) checks account versions and recent order stages about every two seconds. On change, the browser requests a snapshot. That endpoint uses the MCP client to read the cart and track orders. The [simulator](app/commerce/orders.py) derives status from database time since placement. It reaches ACCEPTED at 20 seconds, PREPARING at 40, OUT_FOR_DELIVERY at 70 and DELIVERED at 100. Cancellation closes at 40 seconds.

## 2. UML class diagram

```mermaid
classDiagram
    direction TB
    class Cart {
        +int version
        +RestaurantID restaurant_id
        +int total
        +int eta_minutes
    }
    class Line {
        +DishID dish_id
        +int quantity
        +int unit_price
        +int subtotal
    }
    class Constraints {
        +int max_price
        +int max_eta_minutes
        +bool veg_only
        +Allergen[] exclusions
    }
    class Preferences {
        +int min_spice
        +int max_spice
    }
    class Review {
        +str confirmation_id
        +int stage
        +str expires_at
        +str destination
    }
    class Order {
        +str order_id
        +str placed_at
        +str status
    }
    class OrderStatus {
        +UUID order_id
        +str status
        +bool can_cancel
    }
    Cart "1" *-- "0..*" Line : lines
    Cart "1" *-- "1" Constraints : constraints
    Line "1" *-- "1" Preferences : preferences
    Cart <|-- Review
    Cart <|-- Order
    Cart <|-- OrderStatus
```

These are the [Pydantic response classes](app/commerce/contracts.py). The diagram shows selected fields and omits optionality. Diamonds mean containment. Triangles point to the base class. A review, receipt and tracking response each carry the same priced basket fields. A line has its own spice preferences, while budget and exclusions apply across all lines.

PostgreSQL stores the live cart separately from reviews and purchased order lines. Placement clears the live cart and increments its version. The receipt retains the reviewed prices and quantities even after the customer starts another basket.

## 3. Genie architecture

```mermaid
flowchart TD
    Claim["Authenticate and claim the turn"]
    Action{"Next action?"}
    Interpret["Interpret intent with Sarvam"]
    Validate["Validate fields and displayed references"]
    Ask["Ask one focused question"]
    Execute["Call MCP tools"]
    Save["Save state and reply"]
    Claim -->|New turn| Action
    Claim -->|Completed retry| Replay["Replay saved response"]
    Action -->|Natural language| Interpret
    Interpret --> Validate
    Validate -->|Ambiguous| Ask
    Validate -->|Resolved| Execute
    Action -->|Control or valid approval| Execute
    Action -->|Missing context| Ask
    Execute -->|Verified result| Save
    Ask --> Save
```

[Chat](app/genie/chat.py) claims a turn against the [stored thread revision](app/genie/state.py). A stale revision returns HTTP 409. [Dialogue routing](app/genie/dialogue.py) resolves pending questions before [turn orchestration](app/genie/turn.py) interprets new requests. “Yes” to an offer of alternatives authorises a search. Only a reply to the current checkout review can authorise placement.

Sarvam proposes structured intent and can rank eligible choices. Python validates the proposal and resolves dish IDs against displayed results. Exact controls and some safety decisions need no inference. [Opt-in memory](app/genie/history.py) reads recent delivered orders in the same city and checks current menu eligibility before recommending a favourite.

The browser receives tool events as calls happen, followed by verified reply text and cards. Raw model output never becomes an approval. [Usage accounting](app/genie/usage.py) records provider status, token counts and estimated cost.

## 4. MCP architecture

```mermaid
flowchart TD
    A["External client · HTTPS"] --> Gate
    B["Genie or browser snapshot · in-process ASGI"] --> Gate
    Gate["/mcp · bearer, host, origin and protocol checks"]
    Gate --> SDK["Official Python SDK · stateless Streamable HTTP"]
    SDK --> Discovery["tools/list · schemas"]
    SDK --> Call["tools/call · validate arguments"]
    Call --> Read["Catalogue · search and menu"]
    Call --> Basket["Cart · view and edit"]
    Call --> Buy["Checkout · preview and place"]
    Call --> Orders["Orders · track and cancel"]
    Read --> Result["Validate output against the tool schema"]
    Basket --> Result
    Buy --> Result
    Orders --> Result
    Result --> Client["Structured result and readable text"]
```

The hosted [MCP client](app/genie/mcp_client.py) creates a short-lived delegation tied to the original credential. Its in-process transport still passes through the [authenticated MCP route](app/transport/mcp/server.py). Direct calls work without Sarvam. The [tool registry](app/transport/mcp/tools.py) checks strict inputs, dispatches to shared functions and validates successful results.

| Tools | Server responsibility |
| --- | --- |
| `search_restaurants`, `get_menu` | Apply filters to each dish and return eligibility, prices and ETA. Omit untrusted restaurant descriptions. |
| `view_cart`, `add_to_cart` | Read a versioned basket or validate an edit against the entire proposed basket. Destructive edits require the current version. |
| `preview_order`, `place_order` | Issue a review, recheck its owner, contents and expiry, then return a second review or a receipt. |
| `track_order`, `cancel_order` | Scope reads and cancellation to the owner. Restore any tracked inventory once. |

**Failure handling.** Missing authentication returns HTTP 401. Unknown tools return JSON-RPC error `-32602`. Known tools report business failures such as `OVER_BUDGET` with `isError`. Genie uses the same request ID when retrying an identical write after a transport failure.

**Checkout integrity.** [Write operations](app/commerce/operations.py) lock the owner row. [Checkout](app/commerce/checkout.py) binds the review to the exact cart, profile revision, restrictions and destination. A same-price swap invalidates it. A review expires after five minutes. Totals above ₹2,000 require a second distinct confirmation under the original deadline. External assistants must ask their users for consent. The server verifies the confirmation and reviewed state.

## 5. One production order from search to receipt

The first [evaluation case](README.md#evaluation-results) used a vegetarian Bengaluru profile with a peanut allergy. The customer wanted spicy food **under ₹300 within 30 minutes**.

| Customer turn | MCP calls in observed order | Verified result |
| --- | --- | --- |
| “Order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian” | `search_restaurants` | Genie showed three choices. The first was Mysore Masala Dosa (Regular), D2114, from Sweet Corner 85. |
| “Add the first one” | `view_cart` → `get_menu` → `add_to_cart` → `preview_order` | One portion at ₹272. The review matched the cart. No order existed yet. |
| “yes” | `place_order` | Exactly one receipt matched the reviewed dish, quantity and price. The live cart was empty. |

The ₹299 integer ceiling implements “under ₹300”. The [ETA calculation](app/catalog/eta.py) adds 12 minutes of preparation to 8 minutes of travel. This order needed one approval and six tool calls across three turns.
