# Twiggy Genie architecture

## 1. How the system fits together

```mermaid
flowchart TB
    Browser["Twiggy website"]
    Web["Storefront API"]
    External["External assistant"]
    Model["Sarvam 105B"]
    Chat["Genie"]
    MCP["MCP server"]
    Core["Shared food and ordering rules"]
    Sync["Live updates"]
    DB[("Neon PostgreSQL")]
    Browser -->|Manual orders| Web
    Browser <-->|Chat| Chat
    Browser <-->|Audio and text| Voice["FastAPI voice routes"]
    Voice <-->|Transcription and speech| Speech["Sarvam Saaras v4 and Bulbul v4 Flash"]
    Chat -->|Use tools| MCP
    External -->|Use tools| MCP
    Web --> Core
    MCP --> Core
    Core -->|Menus, carts and orders| DB
    Chat <-->|Understand requests| Model
    Chat -->|Conversation history| DB
    Sync -->|Check for changes| DB
    Browser <-->|Delivery and cart updates| Sync
```

A customer can order through the storefront, ask Genie in the same browser, or connect an external assistant. All three paths use the same menu prices, dietary rules and checkout checks. A customer signed in to the same account sees the same cart across those paths.

Vercel hosts the website and one FastAPI application. The application handles accounts, chat, the MCP server and order processing. PostgreSQL stores customer profiles, menus, carts, conversations and receipts. Sarvam helps Genie understand language. The ordering service decides whether an item can enter the cart or an order can go through.

The browser records up to 15 seconds after microphone permission. FastAPI sends the clip to Saaras through `POST /api/voice/transcribe`. The transcript stays in the composer until the customer sends it through normal chat. For playback, `POST /api/voice/speak` sends up to 240 characters of reply text to Bulbul. Both routes require a browser session and CSRF token, apply rate limits and keep the Sarvam key on the server. The usage ledger records estimates and request metadata without audio or reply text.

The server checks for changes about every two seconds and alerts the website. The website then refreshes the cart and order status through the same MCP tools. The delivery simulator uses the time since placement, so restarting the application does not restart a delivery.

### Ordering data model

Each user has a profile and a cart. The cart holds dishes from one restaurant at a time. A checkout review records the exact basket the customer saw. Once the order is placed, the receipt keeps its own copy of the dish details and prices.

```mermaid
erDiagram
    users ||--|| profiles : has
    users ||--|| carts : owns
    restaurants ||--o{ dishes : offers
    restaurants |o--o{ carts : supplies
    carts ||--o{ cart_lines : contains
    dishes ||--o{ cart_lines : identifies
    carts ||--o{ reviews : generates
    users ||--o{ orders : places
    orders ||--|{ order_lines : records
```

The diagram shows the core ordering tables. The cart uses `user_id` as its primary key. Each cart line is unique by `(user_id, dish_id)`. An empty cart can have no restaurant. A cart can have many past reviews but only one active review. The approval stages share a `root_id`, which is unique in `orders` so the same checkout cannot produce two receipts.

For example, replacing a ₹272 dosa with a ₹272 paneer dish changes the cart version. The total stays the same, but the earlier confirmation no longer covers the new dish. A later menu price change cannot alter an existing receipt because `order_lines` stores the purchased quantity, unit price and dish snapshot.

### Design trade-offs

| Decision | Benefit | Cost or limitation |
| --- | --- | --- |
| Share one FastAPI application and commerce layer | The website and MCP clients apply the same food and checkout rules. | A service outage can affect both channels. |
| Store cart versions and approvals in PostgreSQL | A stale browser tab cannot silently overwrite a newer reviewed cart during a replacement. | A conflicting edit requires the client to reload the cart and try again. |
| Expire reviews after five minutes | Limits how long a previous approval request can be used. | A customer who pauses too long must review the cart again. |
| Keep food rules in code and use Sarvam for language | Direct tools work independently of model availability. | Natural-language requests can add latency and cost, and ambiguous requests may require another turn. |
| Use catalogue availability without inventing stock counts | The storefront reflects the supplied data. | The catalogue cannot tell customers how many portions remain. Finite-stock tests use controlled fixtures. |

## 2. Checkout sequence

```mermaid
sequenceDiagram
    actor U as Customer
    participant A as Assistant
    participant C as Ordering service
    participant D as PostgreSQL
    A->>C: Request a cart preview
    C->>D: Save the reviewed cart and expiry
    C-->>A: Return the total and a confirmation ID
    A-->>U: Show items, total and destination
    U->>A: Yes
    A->>C: Submit the confirmation ID
    C->>D: Check the owner, cart, price and expiry
    opt Total above ₹2,000
        C-->>A: Return a second confirmation ID
        A-->>U: Ask for approval again
        U->>A: Yes
        A->>C: Submit the second ID
        C->>D: Repeat the checks before the original deadline
    end
    C->>D: Record the order and clear the cart
    C-->>A: Return the receipt
    A-->>U: Show the confirmed order
```

The diagram follows a successful checkout. A preview gives the customer five minutes to approve the exact order shown. If the customer changes a dish, even for one at the same price, the earlier approval is no longer valid. Changes to the delivery address or profile also require a fresh review.

At exactly ₹2,000, one approval is enough. Above ₹2,000, the first approval produces a second request. The deadline stays the same. If either check fails, the service stops before creating the order.

The service saves the receipt, marks the approval as used and clears the cart in one database transaction. If the network drops after that transaction, an identical retry with the same request ID returns the saved result. It cannot create a second purchase.

## 3. How Genie handles a conversation

```mermaid
flowchart TD
    Start["Read the message and current conversation"]
    Decide{"What does the customer need?"}
    Model["Ask Sarvam to interpret the request"]
    Resolve{"Is the target clear?"}
    Ask["Ask one clarifying question"]
    Tools["Use the relevant MCP tools"]
    Reply["Show verified results and save the conversation"]
    Start --> Decide
    Decide -->|New request| Model
    Model --> Resolve
    Decide -->|Clear command or reply| Tools
    Decide -->|Missing information| Ask
    Resolve -->|Yes| Tools
    Resolve -->|No| Ask
    Tools --> Reply
    Ask --> Reply
```

Genie keeps the choices the customer saw, the latest cart and the question awaiting an answer. When the customer says “the first one”, Genie checks the displayed list and looks up the current menu before changing the cart. If the target is unclear, Genie asks which dish the customer means.

An answer belongs to the question on screen. Saying “yes” to “Would you like alternatives?” starts a search. Saying “yes” to the current order preview lets Genie submit that review for checkout. A reply from an outdated tab cannot approve a newer cart.

Genie can handle direct commands and some safety checks without contacting Sarvam. During a search or checkout, the customer can see which tools Genie uses. Prices, delivery estimates and receipts come from the ordering service.

## 4. How the MCP server handles a request

```mermaid
flowchart TD
    A["External assistant"] -->|HTTPS| Gate
    B["Genie"] -->|Inside the application| Gate
    Gate{"Is the credential valid?"}
    Gate -->|No| Reject["Reject the request"]
    Gate -->|Yes| Route{"Request type"}
    Route -->|List tools| List["Describe the eight tools"]
    Route -->|Use a tool| Validate["Check the supplied details"]
    Validate --> Service["Apply the same rules as the storefront"]
    Service --> Result["Return the result or explain why the action failed"]
```

The Model Context Protocol (MCP) lets assistants discover and use Twiggy’s eight tools. An external assistant sends a token with each request. Genie uses a temporary credential tied to the signed-in account. Both reach the same server. The server identifies the customer from the credential and checks that the customer owns the cart or order.

### The eight MCP tools

Twiggy exposes eight tools over **Streamable HTTP** at `/mcp`. Each tool publishes its input and output schema so an assistant can discover what to send and what it will receive.

| Tool | Key inputs | Result and safeguards |
| --- | --- | --- |
| `search_restaurants` | Optional dish, restaurant, cuisine, rating, diet, allergens, spice, budget and delivery time | Returns ranked restaurants and dishes with prices and delivery estimates. Exact matches meet all filters. Alternatives are labelled separately. |
| `get_menu` | Restaurant ID and optional filters | Lists dishes, prices, preparation times and allergens. Explains why a dish may be unsuitable for this customer. |
| `add_to_cart` | Dish ID. Defaults to adding one portion. Set, remove, replace and restaurant switch actions need the current cart version. | Adds, replaces or removes items and returns the updated cart. If the new basket breaks a food rule or exceeds the budget, the previous cart stays intact. |
| `view_cart` | No arguments | Returns the customer’s current items, quantities, total, delivery estimate and cart version. |
| `preview_order` | Optional cart version | Rechecks the basket and returns the total, destination and a confirmation ID valid for five minutes. No purchase occurs. |
| `place_order` | Confirmation ID from the latest review | Returns a receipt after approval. Above ₹2,000 the first approval returns a second review. Expired, changed or previously used approvals cannot create another order. |
| `track_order` | Order ID | Returns the current delivery stage and whether the customer can still cancel. Only the owner can see the order. |
| `cancel_order` | Order ID | Cancels the customer’s order before preparation starts. A repeat request returns the cancelled state without restoring stock twice. |

**Safe retries.** An assistant can attach a unique request ID to a write. If the connection drops, it can repeat the same request with that ID to recover the result. A different action, including the second approval, needs a new ID.

**Verified on the deployed server.** The official Python MCP client discovered all eight tools and validated their schemas. Two test accounts completed separate checkouts. The server rejected an over-budget edit, an outdated confirmation, a duplicate purchase and attempts to track or cancel the other account’s order. [Try the eight calls in order](docs/client.md#connect-an-mcp-client).

The server treats restaurant descriptions as untrusted text and leaves them out of the information supplied to the model. A restaurant cannot authorise a purchase by putting instructions in its description. An external assistant is responsible for asking its customer for consent. Twiggy checks the confirmation ID and the order it covers.

## 5. One order from search to receipt

In the [first production evaluation](README.md#evaluation-results), a vegetarian customer in Bengaluru wanted spicy food under ₹300, delivered within 30 minutes, with no peanuts.

1. **Search.** Genie showed three choices. The first was a ₹272 Mysore Masala Dosa from Sweet Corner 85. Its estimated delivery time was 20 minutes, including 12 minutes to prepare it and 8 minutes to travel.
2. **Selection.** The customer said “Add the first one”. Genie read the cart, checked the current menu, added one dosa and showed the ₹272 preview. No order had been placed.
3. **Approval.** The customer replied “yes”. The service checked the review, created one receipt for ₹272 and emptied the cart. The receipt matched the reviewed dish, price and quantity.

The three messages led to six tool calls. After placement, the simulator accepts the order at 20 seconds, starts preparation at 40 seconds, sends it out at 70 seconds and marks it delivered at 100 seconds. This accelerated demonstration runs independently of the 20-minute estimate shown to the customer.
