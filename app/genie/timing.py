"""Production deadlines. Only the isolated evaluation process overrides them."""

MODEL_SECONDS = (12, 5, 5)
TURN_SECONDS = 20


def lease_seconds():
    """Allow completion to persist the final events after the turn deadline."""
    return TURN_SECONDS + 2
