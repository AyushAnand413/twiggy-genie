"""A turn permits a single draft edit or one answer to a bound question."""

import re
from datetime import UTC

from starlette.concurrency import run_in_threadpool

from app.commerce.contracts import Constraints, Review
from app.genie.context import conversation, remember_cart, remember_request
from app.genie.dialogue import (
    clarification,
    compare_dishes,
    next_action,
    retain_selection,
)
from app.genie.history import favourites, metadata, order_ids
from app.genie.intent import CUISINES, JAIN, Intent, interpret, rank
from app.genie.mcp_client import ToolError
from app.genie.provider import ProviderConnectionError
from app.genie.quantity import describe_change
from app.genie.semantic import (
    QUANTITY_QUESTION,
    comparison_size,
    dish_catalogue,
    displayed_selection,
    named_food,
    opening_question,
)


def public(result):
    return result.model_dump(mode="json", exclude={"confirmation_id"})


def cart_summary(cart):
    if not cart.lines:
        return "Your cart is empty."
    items = ", ".join(f"{line.quantity} × {line.name}" for line in cart.lines)
    return f"{items}. Total ₹{cart.total}."


def limits(filters):
    return {k: v for k, v in filters.items() if k in Constraints.model_fields}


async def side_options(ctx, category, profile, call, cart):
    """Search only the current outlet. An accompaniment never authorizes a switch."""
    menu = await call("get_menu", restaurant_id=cart.restaurant_id)
    constraints = cart.constraints.narrow(Constraints(**limits(ctx.get("filters", {}))))
    filters = constraints.model_dump(exclude_defaults=True)
    remaining = (
        min(profile["budget"], constraints.max_price or profile["budget"]) - cart.total
    )
    remember_cart(ctx, cart)
    for field in ("selected", "compared", "outlets", "choices"):
        ctx.pop(field, None)
    ctx["filters"] = filters
    if remaining <= 0:
        return "There is no room left in your budget. Your cart is unchanged."
    query = dict(
        filters, restaurant_name=menu.name, cuisine=category, max_price=remaining
    )
    result = await call("search_restaurants", **query)
    choices = [
        public(c) for c in result.choices if c.restaurant_id == cart.restaurant_id
    ]
    if not choices:
        return (
            f"I couldn't find {category.lower()} at {menu.name} within the ₹{remaining} left. "
            "One order can only include dishes from one restaurant. "
            "I kept your cart unchanged. Say review to check out or ask for another side."
        )
    ctx["choices"] = choices
    return {
        "message": f"These fit the ₹{remaining} left at {menu.name}. Which would you like to add?",
        "choices": choices,
    }


async def other_restaurants(ctx, filters, call):
    """Read eligible alternatives without changing the draft or the MCP contract."""
    previous = ctx.get("choices", [])
    if not previous:
        return "Which dish would you like to find at another restaurant?"
    excluded = set(ctx.get("excluded_outlets", []))
    excluded.update(item["restaurant_id"] for item in previous)
    filters.pop("restaurant_name", None)
    options = []
    cursor = None
    # The search tool returns details for up to three dishes per page. Taking
    # three at a time avoids losing eligible matches behind the old outlet.
    for _ in range(8):
        page = await call("search_restaurants", **filters, page_size=3, cursor=cursor)
        options.extend(
            public(c) for c in page.choices if c.restaurant_id not in excluded
        )
        cursor = page.next_cursor
        if len(options) >= 3 or not cursor or page.reason:
            break
    if not options:
        if cursor:
            return "I couldn't find another restaurant in the results I checked. Can you narrow the search?"
        return "I found no other restaurant matching those filters. Your cart is unchanged."
    ctx.update(choices=options[:3], filters=filters, excluded_outlets=sorted(excluded))
    names = list(dict.fromkeys(item["restaurant_name"] for item in ctx["choices"]))
    return {
        "message": f"Here are options from {', '.join(names)}. Which would you like?",
        "choices": ctx["choices"],
    }


async def run(engine, actor, t, state, call, attempts, vault, emit):
    ctx = state.context
    s = t.text.casefold().strip()
    action = next_action(state, s, t.reply_revision)
    key = (actor.user_id, t.thread, state.revision - 1, state.pending)
    reference = await run_in_threadpool(vault.take, key)
    state.pending = ""
    offered = ctx.pop("offered", None)
    replacement = ctx.pop("replace", None)
    profile = await run_in_threadpool(metadata, engine, actor)
    if ctx.get("profile") != profile["revision"]:
        ctx.clear()
        replacement = None
        if action in {"cancel", "spelling", "add_selected", "other_food"}:
            return "Your profile changed. Please repeat the request."
        if action in {"approve", "high", "switch"}:
            action = "review"
    ctx["profile"] = profile["revision"]
    # Button commands bind to the visible turn and cart, never to a client price.
    button_cart = None
    if t.outlet or t.browse or t.selection or t.line:
        if t.reply_revision != state.revision - 1:
            return "Please refresh the conversation."
        action = "interpret"
        if t.line or t.selection:
            button_cart = await call("view_cart")
            if button_cart.version != t.cart_version:
                emit("cart_updated", public(button_cart))
                return "Your cart changed. Please select again."
    if re.search(
        r"\b((?:change|update|edit|new|different).*address|deliver to|delivery location|change location)\b",
        s,
    ):
        ctx["address_pending"] = True
    if ctx.get("address_pending") and action not in {
        "cart",
        "track",
        "decline",
        "reconcile",
    }:
        return "Save the new address in your profile, then request a fresh review."
    if action == "decline":
        ctx.pop("address_pending", None)
        return "Stopped. Your cart is unchanged."
    if action == "clarify":
        return "Which item or action do you mean? Ask for review to confirm your cart."

    def review(q):
        state.pending = "high" if q.stage == 2 else "approve"
        vault.save(
            (actor.user_id, t.thread, state.revision, state.pending),
            q.confirmation_id,
            q.expires_at,
        )
        remember_cart(ctx, q)
        emit("review_ready", public(q))
        return (
            cart_summary(q)
            + " "
            + (
                "Confirm again for this high total?"
                if q.stage == 2
                else "Place this order?"
            )
        )

    async def preview(version):
        return review(await call("preview_order", expected_version=version))

    async def edit(args):
        try:
            cart = await call("add_to_cart", **args)
        except ToolError as e:
            if not e.proposal:
                raise
            old, new, pid = e.proposal
            state.pending = "switch"
            ctx["switch"] = {
                "dish_id": args["dish_id"],
                "quantity": args.get("quantity", 1),
                "constraints": args.get("constraints", {}),
                "preferences": args.get("preferences"),
                "operation": "switch",
                "switch_restaurant": True,
                "expected_version": old.version,
            }
            from datetime import datetime, timedelta

            vault.save(
                (actor.user_id, t.thread, state.revision, "switch"),
                pid,
                (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            )
            return {
                "message": "Replace the entire cart and switch restaurants?",
                "current": public(old),
                "replacement": public(new),
            }
        ctx["line"] = args["dish_id"] if args.get("operation") != "remove" else None
        remember_cart(ctx, cart)
        ctx.pop("choices", None)
        emit("cart_updated", public(cart))
        if not cart.lines:
            return "Your cart is empty."
        return await preview(cart.version)

    if action in {"approve", "high", "switch"}:
        if not reference:
            return "STALE_REVIEW. That approval expired or the cart changed. Please request a fresh review."
        if action == "switch":
            return await edit(ctx.pop("switch") | {"proposal_id": reference})
        receipt = await call("place_order", confirmation_id=reference)
        if isinstance(receipt, Review):
            return review(receipt)
        ctx.clear()
        ctx.update(order=receipt.order_id, profile=profile["revision"])
        emit("order_status", public(receipt))
        return f"Order placed for ₹{receipt.total}."
    if action == "cancel":
        order = await call("cancel_order", order_id=ctx["order"])
        emit("order_status", public(order))
        return "Order cancelled."

    if t.line:
        if t.portions is None or not any(
            item.dish_id == t.line for item in button_cart.lines
        ):
            return "Please select a current cart item."
        return await edit(
            {
                "dish_id": t.line,
                "quantity": t.portions or 1,
                "operation": "set" if t.portions else "remove",
                "expected_version": button_cart.version,
                "constraints": limits(ctx.get("filters", {})) if t.portions else {},
            }
        )

    opening_cart = None
    i = None
    filters = ctx.get("filters", {}).copy()
    if action == "other_food":
        # Consent here permits only another search, never an add or a purchase.
        filters = limits(filters)
        ctx["filters"] = filters
        action = "browse"
    if action == "interpret":
        # Only the saved Jain profile enforces jain_friendly through checkout.
        if re.search(JAIN, s) and profile["diet"] != "jain":
            return "Please set your profile diet to Jain so I can verify every dish through checkout."
        # A version is only a hint to read the authenticated cart, never a source of lines.
        if t.cart_version is not None and t.cart_version != ctx.get("version", 0):
            opening_cart = button_cart or await call("view_cart")
            if opening_cart.version != t.cart_version:
                emit("cart_updated", public(opening_cart))
                return "Your cart changed. Check it before continuing."
            ctx.pop("line", None)
            replacement = None
            remember_cart(ctx, opening_cart)
        # Only handle a plain accompaniment here. Extra constraints need interpretation.
        side = re.fullmatch(
            r"(?:no[, ]+)?(?:i want to |please )?(?:recomm?en?d|suggest|show|add|find) "
            r"(?:me )?(?:a |some )?([a-z ]+?) (?:along with|with|to go with|to) "
            r"(?:this|that|it|my cart|my order)(?: please)?[.!?]?",
            s,
        )
        if (
            side
            and not (t.outlet or t.browse or t.selection)
            and (category := CUISINES.get(side[1]))
        ):
            cart = opening_cart or await call("view_cart")
            if cart.lines:
                return await side_options(ctx, category, profile, call, cart)
        hints = conversation(ctx, key[-1], s)

        if not (t.outlet or t.browse or t.selection) and not any(
            ctx.get(k) for k in ("choices", "selected", "cart", "history", "outlets")
        ):
            question = opening_question(s)
            if question == QUANTITY_QUESTION:
                # A new chat can inherit an existing cart from another client.
                opening_cart = await call("view_cart")
                if len(opening_cart.lines) != 1:
                    remember_cart(ctx, opening_cart)
                    return question
            elif question:
                return question

        attempts.dish_words, labels = await run_in_threadpool(dish_catalogue, engine)
        try:
            if t.selection:
                i = Intent(goal="add", ordinal=t.selection)
            elif t.outlet:
                i = Intent(goal="browse", restaurant_name=t.outlet)
            elif t.browse:
                i = Intent(goal="browse", query=t.browse)
            elif selection := displayed_selection(s, ctx.get("choices", [])):
                i = selection
            elif name := named_food(s, labels):
                i = Intent(goal="browse", query=name)
            else:
                i = await interpret(t.text, hints, attempts)
        except ProviderConnectionError:
            # Interpretation failed before any draft edit. Preserve the request for a user retry.
            return {
                "message": "I couldn’t connect to the language service. Your cart is unchanged.",
                "retryable": True,
            }
        except ValueError:
            return clarification(ctx, s)
        action = i.goal
        if action == "clarify" or "clarify" in i.steps:
            return clarification(ctx, s)
        remember_request(ctx, i)
        ctx.pop("compared", None)
        if replacement:
            ctx["replace"] = replacement
        retain_selection(ctx, i)
        fresh = i.filters()
        if action in {"quote", "edit"}:
            fresh.pop("quantity", None)
            filters.pop("quantity", None)
        if (i.query or i.restaurant_name) and action not in {
            "edit",
            "other_restaurant",
        }:
            filters = limits(filters)
        if i.spice:
            for k in ("min_spice", "max_spice"):
                filters.pop(k, None)
        hard = Constraints(**limits(filters)).narrow(Constraints(**limits(fresh)))
        filters.update(fresh)
        filters.update(hard.model_dump(exclude_defaults=True))
        if action == "other_restaurant":
            return await other_restaurants(ctx, filters, call)
        if i.query and action == "edit" and i.operation != "replace":
            filters.pop("query", None)
        if action != "quote":
            ctx["filters"] = filters

    if action in {"cart", "reconcile"}:
        cart = opening_cart or await call("view_cart")
        remember_cart(ctx, cart)
        emit("cart_updated", public(cart))
        summary = cart_summary(cart)
        if action == "reconcile":
            return (
                summary + " Check order status before retrying an interrupted purchase."
            )
        return summary

    if action == "review":
        cart = await call("view_cart")
        if cart.constraints.narrow(Constraints(**limits(filters))) != cart.constraints:
            return "Please apply the latest restrictions to the draft before reviewing."
        if not cart.lines:
            return "Your cart is empty. What would you like?"
        return await preview(cart.version)
    if action in {"track", "cancel"}:
        ids = await run_in_threadpool(order_ids, engine, actor, action == "cancel")
        if not ids:
            return "I couldn't find a matching order."
        if action == "cancel" and len(ids) > 1 and not i.ordinal:
            return {
                "message": "Which order should I cancel, newest first?",
                "orders": list(map(str, ids)),
            }
        n = (i.ordinal if i else None) or 1
        if n > len(ids):
            return "Which order do you mean?"
        target = str(ids[n - 1])
        order = await call("track_order", order_id=target)
        emit("order_status", public(order))
        if action == "cancel" and order.can_cancel:
            ctx["order"] = target
            state.pending = "cancel"
            return f"Cancel order {target} for ₹{order.total}?"
        return f"Order status is {order.status}." + (
            " Cancellation is closed." if action == "cancel" else ""
        )

    choices = ctx.get("choices", [])
    choice = None
    cart = button_cart
    replacing = False

    async def offer(item, quantity=None):
        # A reply authorizes only this option at this cart revision.
        current = await call("view_cart")
        remember_cart(ctx, current)
        count = quantity or item["quantity"]
        ctx["offered"] = {"item": item, "version": current.version, "quantity": count}
        state.pending = "add_selected"
        verb = "Replace with" if ctx.get("replace") else "Add"
        return {
            "message": f"{verb} {count} × {item['dish_name']} for ₹{count * item['unit_price']}?",
            "choices": [item],
        }

    if action == "add_selected":
        if not offered:
            return "Which dish should I add?"
        cart = await call("view_cart")
        if cart.version != offered["version"]:
            remember_cart(ctx, cart)
            emit("cart_updated", public(cart))
            return "Your cart changed. Please select the dish again."
        choice = offered["item"]
        if replacement:
            ctx["replace"] = replacement
        action = "add"
    if action in {"edit", "quote"}:
        cart = opening_cart or await call("view_cart")
        if ctx.get("version", cart.version) != cart.version:
            emit("cart_updated", public(cart))
            remember_cart(ctx, cart)
            return "Your cart changed. Which line should I edit?"
        remember_cart(ctx, cart)
        lines = cart.lines
        if i.query:
            lines = [l for l in lines if i.query.casefold() in l.name.casefold()]
        elif len(lines) > 1:
            lines = [l for l in lines if i.focus and l.dish_id == ctx.get("line")]
        if len(lines) != 1:
            emit("cart_updated", public(cart))
            return QUANTITY_QUESTION
        line = lines[0]
        if i.operation != "replace":
            change = describe_change(
                cart,
                line,
                i,
                min(profile["budget"], filters.get("max_price") or profile["budget"]),
            )
            if isinstance(change, str):
                return change
            ctx["selected"] = {"total": line.unit_price * change["quantity"]}
            return await edit(
                {
                    "dish_id": line.dish_id,
                    **change,
                    "expected_version": cart.version,
                    "constraints": limits(filters),
                }
            )
        filters.pop("query", None)
        replacing = True
        filters["quantity"] = line.quantity
        if i.spice == "milder":
            if not line.spice_level:
                return "This is already at the lowest spice level."
            filters.pop("min_spice", None)
            filters["max_spice"] = line.spice_level - 1
        ctx["replace"] = {"old_dish_id": line.dish_id, "version": cart.version}
        ctx["filters"] = filters
        action = "browse"
    if action in {"history", "reorder"}:
        rows = await run_in_threadpool(favourites, engine, actor, profile["city"])
        if "last" in s:
            rows.sort(key=lambda r: r["latest"], reverse=True)
        else:
            rows = [r for r in rows if r["orders"] >= 2]
        if not rows:
            return "No eligible saved usual. What would you like to try?"
        row = rows[0]
        match = None
        menu = await call(
            "get_menu",
            restaurant_id=row["restaurant_id"],
            exclusions=filters.get("exclusions", []),
            veg_only=filters.get("veg_only", False),
            max_price=filters.get("max_price"),
        )
        dish = next(
            (d for d in menu.dishes if d.id == row["dish_id"] and d.eligible), None
        )
        if not dish or not menu.is_open:
            return "That past meal is unavailable under your current restrictions. What else would you like?"
        if dish:
            result = await call(
                "search_restaurants",
                query=dish.name,
                restaurant_name=menu.name,
                **limits(filters),
            )
            match = next((c for c in result.choices if c.dish_id == dish.id), None)
        if not match or profile != await run_in_threadpool(metadata, engine, actor):
            return "I couldn't verify that past meal. What would you like instead?"
        choice = public(match)
        ctx["choices"] = [choice]
        if action == "history":
            return await offer(choice)
        action = "add"

    if action == "compare" and choices and not i.filters() and not i.ordinal:
        if count := comparison_size(s):
            ctx["compared"] = count
            choices = choices[:count]
        return {"message": compare_dishes(choices), "choices": choices}
    if action == "compare":
        action = "browse"
    if action == "spelling":
        filters["restaurant_name"] = ctx.pop("correction")
    if action == "alternatives" or ("cheaper" in s and not (i and i.ordinal)):
        anchor = ctx.get("selected") or (choices[0] if len(choices) == 1 else None)
        if not anchor:
            return "Cheaper than which dish?"
        filters["max_price"] = min(
            filters.get("max_price", anchor["total"]), anchor["total"] - 1
        )
        filters["sort"] = "cheapest"
        ctx["filters"] = filters
        action = "browse"
    outlets = ctx.pop("outlets", [])
    if i and i.ordinal and outlets:
        if i.ordinal > len(outlets):
            return "Which listed restaurant do you mean?"
        filters["restaurant_name"] = outlets[i.ordinal - 1]["name"]
        ctx["filters"] = filters
        action = "browse"
    elif i and i.ordinal and not replacing:
        if i.ordinal > len(choices):
            return "Which displayed dish do you mean?"
        choice = choices[i.ordinal - 1]
        ctx["selected"] = choice
        if action != "add":
            return await offer(choice, i.quantity)
    if (
        action == "add"
        and not choice
        and not i.query
        and not i.restaurant_name
        and not re.search(r"\b(pick|any|choose)\b", s)
    ):
        choice = ctx.get("selected") or (choices[0] if len(choices) == 1 else None)
        if not choice or "dish_id" not in choice:
            return "Which displayed dish should I add?"
    if not choice and action in {"browse", "add", "spelling", "select"}:
        query = filters.copy()
        if action == "add":
            cart = await call("view_cart")
        if cart:
            remaining = (
                min(
                    profile["budget"],
                    cart.constraints.max_price or profile["budget"],
                    filters.get("max_price", profile["budget"]),
                )
                - cart.total
                + (line.subtotal if replacing else 0)
            )
            query["max_price"] = max(remaining, 0)
        result = await call("search_restaurants", **query)
        ctx.pop("excluded_outlets", None)
        ctx.pop("selected", None)
        ctx.pop("compared", None)
        ctx["choices"] = []
        if result.reason:
            ctx["outlets"] = [
                {"name": r.name, "restaurant_id": r.restaurant_id}
                for r in result.restaurants
            ]
            if result.reason == "SPELLING_CORRECTION" and len(result.restaurants) == 1:
                state.pending = "spelling"
                ctx["correction"] = result.restaurants[0].name
            return {
                "message": "Which restaurant did you mean?",
                "restaurants": [r.name for r in result.restaurants],
            }
        choices = [public(c) for c in result.choices]
        if not choices:
            labels = (await run_in_threadpool(dish_catalogue, engine))[1]
            common = labels.get((query.get("query") or "").casefold(), set())
            blocked = sorted(common.intersection(profile["allergens"]))
            place = profile["city"]
            if blocked:
                conflict = ", ".join(x.replace("_", " ") for x in blocked)
                state.pending = "other_food"
                return (
                    f"No verified match. I can't add {query['query']} because it lists {conflict}, "
                    "which conflicts with your saved allergy. Would you like other options that respect your exclusions?"
                )
            if query.get("query") and "NAME_NOT_FOUND" in result.reasons:
                return f"No verified match in {place} for {query['query']}. What else would you like me to look for?"
            reason = result.explanation or "No dishes meet these requirements."
            category = query.get("cuisine")
            label = f" for {category}" if category else ""
            return f"No verified match{label} in {place}. {reason} Please tell me what else you would like to search for."
        if replacing:
            choices.sort(key=lambda c: c["restaurant_id"] != cart.restaurant_id)
        if filters.get("sort", "default") == "default" and re.search(
            "suggest|recommend", s
        ):
            choices = await rank(choices, attempts, s)
        ctx["choices"] = choices
        if action != "add" or (
            result.total_matches != 1 and not re.search(r"\b(pick|any|choose)\b", s)
        ):
            message = "Which would you like to add?"
            if replacing:
                message = (
                    f"Which dish should replace {line.name}? Your cart is unchanged."
                )
            if query.get("quantity", 1) > 1 and not replacing:
                message = f"Each option shows the total for {query['quantity']} portions. {message}"
            if query.get("sort") == "fastest" and not replacing:
                best = min(choices, key=lambda item: item["eta_minutes"])
                message = (
                    f"{best['dish_name']} from {best['restaurant_name']} is the quickest "
                    f"at about {best['eta_minutes']} minutes. {message}"
                )
            return {"message": message, "choices": choices}
        choice = choices[0]
    if not choice or action != "add":
        return "Which dish or cart change do you mean?"
    cart = cart or await call("view_cart")
    menu = await call(
        "get_menu",
        restaurant_id=choice["restaurant_id"],
        exclusions=filters.get("exclusions", []),
        veg_only=filters.get("veg_only", False),
    )
    dish = next((d for d in menu.dishes if d.id == choice["dish_id"]), None)
    if (
        not menu.is_open
        or not dish
        or not dish.eligible
        or dish.price != choice["unit_price"]
    ):
        return "Price or eligibility changed. Please select again."
    args = {
        "dish_id": dish.id,
        "quantity": (i.quantity or choice["quantity"]) if i else offered["quantity"],
        "expected_version": cart.version,
        "constraints": limits(filters),
        "preferences": {
            k: filters[k] for k in ("min_spice", "max_spice") if k in filters
        },
    }
    replace = ctx.pop("replace", None)
    if replace:
        if replace["version"] != cart.version:
            return "Your cart changed. Please select again."
        if cart.restaurant_id == dish.restaurant_id:
            args.update(operation="replace", old_dish_id=replace["old_dish_id"])
    ctx["selected"] = choice
    return await edit(args)
