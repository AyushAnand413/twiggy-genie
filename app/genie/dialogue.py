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


def clarification(ctx):
    """Ask about the last verified context without granting a pending approval."""
    if ctx.get("choices"):
        return "Which of the displayed dishes do you mean?"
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


def retain_selection(ctx, intent):
    """Only direct follow-ups may reuse a proposed replacement."""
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

    def take(self, key):
        from time import time

        with self.lock:
            expiry, value = self.entries.pop(key, (0, None))
            return value if expiry > time() else None
