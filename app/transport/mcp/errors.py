from mcp import McpError, types
from pydantic import BaseModel, ValidationError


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
    field = location[0] if location else None
    if field not in model.model_fields:
        return failure(
            "INVALID_ARGUMENT",
            f"Check the {name} input schema and filter ranges. Remove unexpected fields.",
        )
    hint = model.model_fields[field].description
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
