import re


def next_action(state, message, reply_revision):
    """Only the raw authenticated reply can authorize a pending question."""
    s = message.strip().casefold()
    if state.pending == "interrupted":
        return "reconcile"
    if re.fullmatch(r"(?:yes|haan|han|ha|हाँ|confirm|yes please)[.!]?", s):
        if reply_revision == state.revision - 1 and state.pending in {
            "approve",
            "add_selected",
            "high",
            "cancel",
            "switch",
            "alternatives",
            "other_food",
            "spelling",
        }:
            return state.pending
        return "clarify"
    if s in {"no", "nahi", "nahin", "stop", "cancel checkout"}:
        return "decline"
    if s in {"cart", "view cart", "show cart", "my cart"}:
        return "cart"
    if s in {"review", "checkout", "preview", "review cart"}:
        return "review"
    if s in {"track", "track order", "track my order"}:
        return "track"
    return "interpret"


def clarification(ctx, message=""):
    from app.genie.intent import NEGATION

    if ctx.get("choices") and re.search(NEGATION, message):
        return "Which food should I look for instead, and is there any ingredient to avoid?"
    """Ask about the last verified context without granting a pending approval."""
    if ctx.get("choices"):
        options = " · ".join(
            f"{n}. {item['dish_name']} from {item['restaurant_name']} (₹{item['total']})"
            for n, item in enumerate(ctx["choices"], 1)
        )
        return f"Which option did you mean? {options}"
    cart = ctx.get("cart", [])
    if len(cart) == 1:
        line = cart[0]
        return (
            f"Your last cart showed {line['quantity']} × {line['name']}. "
            "Would you like to change the quantity or see other dishes?"
        )
    if cart:
        return "Which cart item and final quantity did you have in mind?"
    return "Could you clarify the dish or dietary restrictions you want?"


def compare_dishes(choices):
    """Compute price and delivery differences from the saved search, including ties."""
    summary = " · ".join(
        f"{c['dish_name']} at {c['restaurant_name']} (₹{c['total']}, {c['eta_minutes']} min)"
        for c in choices
    )
    if len(choices) != 2:
        return summary
    first, second = choices
    savings = second["total"] - first["total"]
    minutes = second["eta_minutes"] - first["eta_minutes"]
    price = (
        f"The {'first' if savings > 0 else 'second'} costs ₹{abs(savings)} less."
        if savings
        else "Both cost the same."
    )
    eta = (
        f"The {'first' if minutes > 0 else 'second'} should arrive {abs(minutes)} min sooner."
        if minutes
        else "Both have the same delivery estimate."
    )
    return f"{price} {eta} {summary}"


def retain_selection(ctx, intent):
    """Comparing the current choices leaves a proposed replacement intact."""
    if intent.goal == "compare" and not intent.filters() and not intent.ordinal:
        return
    if intent.goal not in {"select", "add"} or intent.query or intent.restaurant_name:
        ctx.pop("replace", None)
        ctx.pop("selected", None)


class Vault:
    """Single-process, single-use references. Loss always requires a new review."""

    def __init__(self):
        from threading import Lock

        self.lock = Lock()
        self.entries = {}

    def save(self, key, reference, expiry):
        from datetime import datetime
        from time import time

        with self.lock:
            now = time()
            self.entries = {
                k: v for k, v in self.entries.items() if v[0] > now and k[0] != key[0]
            }
            if len(self.entries) >= 4096:
                self.entries.pop(next(iter(self.entries)))
            self.entries[key] = (
                min(datetime.fromisoformat(expiry).timestamp(), now + 300),
                reference,
            )

    def available(self, owner, thread, revision):
        """Disable a lost review without consuming it."""
        from time import time

        with self.lock:
            return any(
                self.entries.get((owner, thread, revision, kind), (0, None))[0] > time()
                for kind in ("approve", "high", "switch")
            )

    def take(self, key):
        from time import time

        with self.lock:
            expiry, value = self.entries.pop(key, (0, None))
            return value if expiry > time() else None
