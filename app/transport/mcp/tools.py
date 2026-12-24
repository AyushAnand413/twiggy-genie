from mcp import types
from mcp.server.lowlevel import Server
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.catalog.menu import MenuNotFound, get_menu
from app.core.security import Principal
from app.transport.contracts import MenuQuery, MenuResult
from app.transport.mcp import errors

MENU_TOOL = types.Tool(
    name="get_menu",
    description=(
        "Browse one restaurant by ID. Check is_open, eligible and reasons before "
        "suggesting a single portion. Listed allergens cannot guarantee allergy safety. "
        "This read does not change a cart, reserve stock or place an order."
    ),
    inputSchema=MenuQuery.model_json_schema(),
    outputSchema=MenuResult.model_json_schema(),
    annotations=types.ToolAnnotations(
        title="Browse a restaurant menu", readOnlyHint=True, openWorldHint=False
    ),
)


def menu_content(menu: MenuResult) -> list[types.TextContent]:
    status = "open" if menu.is_open else "closed"
    total = len(menu.dishes)
    eligible = sum(dish.eligible for dish in menu.dishes)
    summary = f"{menu.restaurant_id} · {menu.name} · {status}. {eligible} of {total} dishes eligible."
    if not total:
        summary += " No dishes match these filters."
    elif not eligible:
        summary += " Check each dish's reasons before choosing another restaurant."
    # The MCP specification recommends a JSON text copy for older clients.
    return [
        types.TextContent(type="text", text=summary),
        types.TextContent(type="text", text=menu.model_dump_json()),
    ]


def register_tools(server: Server, engine: Engine) -> None:
    def read_menu(actor: Principal, query: MenuQuery) -> MenuResult:
        with Session(engine) as db:
            return get_menu(db, actor, query)

    @server.list_tools()
    async def tools():
        return [MENU_TOOL]

    # Strict Pydantic validation avoids echoing arbitrary input in SDK errors.
    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict):
        try:
            query = MenuQuery.model_validate(arguments)
        except ValidationError as exc:
            return errors.invalid_argument(exc)
        ctx = server.request_context
        progress = ctx.meta.progressToken if ctx.meta else None

        async def notify(step, message):
            if progress is not None:
                await ctx.session.send_progress_notification(
                    progress, step, 2, message, related_request_id=ctx.request_id
                )

        await notify(1, "Reading menu")
        try:
            result = await run_in_threadpool(read_menu, ctx.request.state.actor, query)
        except MenuNotFound:
            return errors.menu_not_found()
        except (SQLAlchemyError, ValidationError):
            return errors.menu_unavailable()
        await notify(2, "Menu ready")
        return menu_content(result), result.model_dump(mode="json")

    # SDK 1.27 catches exceptions inside @call_tool as tool failures. Reject
    # unknown names one level earlier so the client gets JSON-RPC -32602.
    sdk_call = server.request_handlers[types.CallToolRequest]

    async def dispatch(request: types.CallToolRequest):
        if request.params.name != MENU_TOOL.name:
            raise errors.unknown_tool()
        return await sdk_call(request)

    server.request_handlers[types.CallToolRequest] = dispatch
