from mcp import McpError, types
from pydantic import BaseModel, ValidationError

from app.commerce.contracts import CartEdit, Constraints, Preferences


def commerce_hint(code: str) -> str:
    """Explain safe recovery without treating uncertain purchases as failed."""
    if code in {"EXPIRED", "STALE_REVIEW", "INVALID_CONFIRMATION"}:
        return "Check view_cart, call preview_order again and obtain fresh approval before placing."
    if code in {
        "CLOSED",
        "OUT_OF_CITY",
        "DIET_CONFLICT",
        "ALLERGEN_CONFLICT",
        "OVER_BUDGET",
        "SPICE_MISMATCH",
        "ETA_EXCEEDED",
        "OUT_OF_STOCK",
    }:
        return "Keep the customer's restrictions. Use search_restaurants to find eligible alternatives."
    return {
        "ALREADY_USED": "This approval was consumed. Do not place again. Recover a lost response only with the original request_id and identical arguments.",
        "REQUEST_CONFLICT": "This request_id belongs to a different action. Check the prior result before taking any new action.",
        "EMPTY_CART": "Choose an eligible dish with the customer and use add_to_cart before preview_order.",
        "LINE_NOT_FOUND": "Use view_cart to identify the current line and version.",
        "NOT_FOUND": "Check the dish ID against get_menu before editing.",
        "QUANTITY_LIMIT": "Check view_cart. The resulting quantity must be between 1 and 99.",
        "INVALID_SWITCH": "To change restaurants, first use add_to_cart with operation add to review the proposed switch.",
        "DUPLICATE_LINE": "The target dish is already in the cart. Check view_cart and clarify the intended quantities.",
        "PREFERENCE_CONFLICT": "Check the existing line in view_cart and clarify the desired spice range.",
    }.get(code, "Check the cart and restrictions before trying again.")


def unknown_tool() -> McpError:
    return McpError(
        types.ErrorData(
            code=types.INVALID_PARAMS, message="Unknown tool. Use tools/list."
        )
    )


def failure(code: str, guidance: str) -> types.CallToolResult:
    # Preserve the first block for clients that already match the stable error code.
    return types.CallToolResult(
        isError=True,
        content=[
            types.TextContent(type="text", text=value) for value in (code, guidance)
        ],
    )


def invalid_argument(
    name: str, model: type[BaseModel], exc: ValidationError
) -> types.CallToolResult:
    location = exc.errors(include_input=False)[0]["loc"]
    if not location and model is CartEdit:
        return failure(
            "INVALID_ARGUMENT",
            "Check add_to_cart. Use old_dish_id only for replace with a different dish. For remove, omit quantity and preferences. Use proposal_id only with switch_restaurant=true.",
        )
    field = location[0] if location else None
    if field not in model.model_fields:
        return failure(
            "INVALID_ARGUMENT",
            f"Check the {name} input schema and filter ranges. Remove unexpected fields.",
        )
    # Only expose field names from our contracts, never caller-provided keys.
    nested = {"constraints": Constraints, "preferences": Preferences}.get(field)
    if nested and len(location) > 1 and location[1] in nested.model_fields:
        key = location[1]
        return failure(
            "INVALID_ARGUMENT",
            f"Check {field}.{key}. {nested.model_fields[key].description}",
        )
    hint = model.model_fields[field].description or "See the tool input schema."
    return failure("INVALID_ARGUMENT", f"Check {field}. {hint}")


def menu_not_found() -> types.CallToolResult:
    return failure(
        "NOT_FOUND",
        "Restaurant not found. Check the restaurant ID before trying again.",
    )


def menu_unavailable() -> types.CallToolResult:
    return failure(
        "MENU_UNAVAILABLE",
        "Could not read the menu. Retry this read later.",
    )
