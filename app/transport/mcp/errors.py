from mcp import McpError, types
from pydantic import ValidationError

from app.transport.contracts import MenuQuery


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


def invalid_argument(exc: ValidationError) -> types.CallToolResult:
    field = exc.errors(include_input=False)[0]["loc"][0]
    if field not in MenuQuery.model_fields:
        return failure(
            "INVALID_ARGUMENT",
            "Remove unexpected fields. Use the get_menu input schema.",
        )
    hint = MenuQuery.model_fields[field].description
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
