# How Twiggy Genie processes an order

[Try the app](https://twiggy-genie-navy-five.vercel.app/) · [Client setup](README.md#connect-an-mcp-client) · [Evaluation](EVALUATION.md)

One FastAPI application serves the storefront, Genie and external assistants. PostgreSQL owns the basket, review and receipt. Only the natural-language path requires Sarvam.

```mermaid
flowchart LR
    User[Browser] -->|Chat| G[Genie controller]
    G <-->|Structured intent| S[Sarvam 105B]
    G -->|Python SDK| M["Bearer auth · /mcp"]
    Ext[External assistant] -->|Streamable HTTP| M
    User -->|Manual edits| R[REST]
    M --> C[Catalogue and commerce]
    R --> C
    C --> DB[(PostgreSQL)]
    G -->|Threads and usage| DB
    DB --> E[Event stream]
    E -->|SSE| User
```

[Genie’s MCP client](app/genie/mcp_client.py) uses a short-lived delegated credential. In [Vercel](index.py) the SDK calls the same authenticated route through an in-process ASGI transport, avoiding a public network round trip. External clients connect over HTTPS. [REST](app/transport/rest.py) and [MCP](app/transport/mcp/tools.py) use the same commerce functions.

## From “make it two” to a safe edit

1. **Resolve the request.** [Genie](app/genie/turn.py) validates structured intent against the current thread, displayed choices and basket. With one clear target, “make it two” sets the quantity to two. An ambiguous target prompts one question. A stale tab must refresh its conversation revision.
2. **Find eligible food.** [Search](app/catalog/search.py) checks every condition on the same dish. Restaurant descriptions are untrusted and omitted from model-facing results. The [ETA](app/catalog/eta.py) is the longest preparation time plus great-circle travel at 20 km/h, rounded up to whole travel minutes. City-only profiles use simulated coordinates.
3. **Validate the whole basket.** [Food rules](app/commerce/policy.py) recheck city, open status, diet, Jain eligibility, listed allergens and total price. Two ₹272 dosas exceed a ₹500 budget. The failed edit leaves one dosa in the cart.
4. **Serialize writes.** [Commerce operations](app/commerce/operations.py) lock the owner row. Destructive edits require the current cart version. Switching restaurants needs separate acknowledgement. The source data has no stock counts. [Inventory](app/commerce/inventory.py) only debits explicitly tracked rows.

## Checkout and approval

```mermaid
sequenceDiagram
    actor U as Customer
    participant A as Assistant
    participant C as Commerce
    participant P as PostgreSQL
    A->>C: preview_order
    C->>P: Save snapshot, owner, stage and deadline
    C-->>A: Review and first confirmation ID
    A-->>U: Show basket, total and destination
    U->>A: Yes
    A->>C: place_order with first ID
    C->>P: Lock, reprice and verify active review
    opt Total above ₹2,000
        C-->>A: Second review with distinct ID
        A-->>U: Ask again
        U->>A: Yes
        A->>C: place_order with second ID
        C->>P: Revalidate against original deadline
    end
    C->>P: Consume review, create receipt and clear cart atomically
    C-->>A: Order ID and status
```

[Checkout](app/commerce/checkout.py) binds each review to its owner, cart contents, prices, profile revision, restrictions and destination. A same-price swap invalidates the review. A new preview supersedes the previous one. The five-minute expiry is checked again after lock waits. A failed placement rolls back inventory changes.

At ₹2,000 one approval suffices. Eight ₹272 portions cost ₹2,176 and require two separate approvals. [Genie](app/genie/approvals.py) matches each affirmative reply to the pending question. External clients must ask their users for consent. Commerce can verify the review and its stage, but cannot observe the client’s conversation.

## Persistent state

| Records | Ownership and lifecycle |
| --- | --- |
| Users, profiles and credentials | [Authentication](app/core/security.py) resolves the owner on every request. Passwords use Argon2id. Browser sessions use secure HttpOnly cookies and CSRF checks. Assistant tokens last one hour and evaluation tokens last two. |
| Restaurants and dishes | [Seeding](app/catalog/seed.py) preserves the original 120 restaurant and 3,000 dish IDs. Each dish belongs to one restaurant. |
| Carts, cart lines and reviews | One versioned cart per owner, one restaurant per cart. Reviews store confirmation digests. Request IDs support safe identical retries. |
| Orders and order lines | Each purchase preserves its reviewed snapshot. [Tracking](app/commerce/orders.py) derives status from database time, so restarts preserve progress. |
| Threads, turns and model usage | Completed turn IDs can be replayed. Usage records track provider status, token counts and estimated cost. [Opt-in memory](app/genie/history.py) considers up to ten delivered orders in the current city within 90 days. |

## What the browser receives

[Chat](app/genie/chat.py) streams tool events and verified reply chunks after intent validation. [Server-sent events](app/web/events.py) update cart and delivery state, with snapshot refresh as a fallback. Voice dictation fills an editable draft and requires the customer to send it.

The simulator advances from **PLACED** to **ACCEPTED** at 20 seconds, **PREPARING** at 40, **OUT_FOR_DELIVERY** at 70 and **DELIVERED** at 100. Cancellation must finish before preparation and restores tracked stock only once. This accelerated clock is independent of the delivery ETA.
