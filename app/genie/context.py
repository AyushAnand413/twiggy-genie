"""Project server state into bounded, non-authoritative conversation hints."""


def remember_cart(ctx, cart):
    ctx["cart"] = [
        {
            "name": line.name,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "focused": line.dish_id == ctx.get("line"),
        }
        for line in cart.lines[:8]
    ]
    ctx["version"] = cart.version


def conversation(ctx, pending):
    def option(item):
        return {
            key: item[key]
            for key in (
                "dish_name",
                "restaurant_name",
                "unit_price",
                "total",
                "eta_minutes",
                "spice_level",
                "quantity",
                "name",
            )
            if key in item
        }

    return {
        "pending": pending,
        "recent": ctx.get("recent", [])[-6:],
        "filters": ctx.get("filters", {}),
        "focus": bool(ctx.get("line")),
        "display": [
            option(row) for row in (ctx.get("outlets") or ctx.get("choices", []))[:5]
        ],
        "selected": option(ctx.get("selected", {})),
        "cart": ctx.get("cart", []),
        "history": ctx.get("history", [])[-4:],
    }


def remember_request(ctx, intent):
    """Store semantic summaries instead of forwarding free text from earlier turns."""
    fields = {
        "goal",
        "operation",
        "ordinal",
        "quantity",
        "sort",
        "spice",
        "veg_only",
        "exclusions",
        "limit",
        "comparator",
    }
    request = intent.model_dump(include=fields, exclude_defaults=True)
    ctx["history"] = (ctx.get("history", []) + [request])[-4:]
    ctx["recent"] = (ctx.get("recent", []) + [intent.goal])[-6:]
