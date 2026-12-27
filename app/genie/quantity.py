"""Resolve relative changes against one verified cart snapshot."""

from app.commerce.policy import MAX_QUANTITY


def resolve_quantity(line, intent):
    if intent.operation == "remove":
        return 0
    amount = intent.quantity
    if intent.operation == "increase":
        return line.quantity + amount
    if intent.operation == "decrease":
        return line.quantity - amount
    return amount


def describe_change(cart, line, intent, budget):
    """Return a read-only answer or validated arguments for the single edit."""
    count = resolve_quantity(line, intent)
    if not 0 <= count <= MAX_QUANTITY:
        return (
            f"There are {line.quantity} portions. What final quantity would you like?"
        )
    if intent.goal == "quote":
        total = cart.total - line.subtotal + line.unit_price * count
        gap = total - min(budget, cart.constraints.max_price or budget)
        extra = f" That is ₹{gap} over budget." if gap > 0 else ""
        return f"With {count} × {line.name}, the cart would total ₹{total}.{extra} Your cart is unchanged."
    return {"operation": "set" if count else "remove", "quantity": count or 1}
