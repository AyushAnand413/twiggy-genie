from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from mcp import McpError, types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.catalog.menu import MenuNotFound, get_menu
from app.security import Principal, authenticate, bearer
from app.transport.contracts import MenuQuery, MenuResult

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


def failure(code: str, guidance: str) -> types.CallToolResult:
    # Preserve the first block for clients that already match the stable error code.
    return types.CallToolResult(
        isError=True,
        content=[
            types.TextContent(type="text", text=value) for value in (code, guidance)
        ],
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


class MCP:
    """ASGI endpoint for one stateless SDK transport, with per-request identity."""

    def __init__(self, engine: Engine, origin: str):
        self.engine = engine
        server = Server("twiggy-genie")
        self.manager = StreamableHTTPSessionManager(
            app=server,
            stateless=True,
            json_response=False,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[urlsplit(origin).netloc], allowed_origins=[origin]
            ),
        )

        @server.list_tools()
        async def tools():
            return [MENU_TOOL]

        # Strict Pydantic validation avoids echoing arbitrary input in SDK errors.
        @server.call_tool(validate_input=False)
        async def call(name: str, arguments: dict):
            try:
                query = MenuQuery.model_validate(arguments)
            except ValidationError as exc:
                field = exc.errors(include_input=False)[0]["loc"][0]
                if field not in MenuQuery.model_fields:
                    return failure(
                        "INVALID_ARGUMENT",
                        "Remove unexpected fields. Use the get_menu input schema.",
                    )
                hint = MenuQuery.model_fields[field].description
                return failure("INVALID_ARGUMENT", f"Check {field}. {hint}")
            ctx = server.request_context
            progress = ctx.meta.progressToken if ctx.meta else None

            async def notify(step, message):
                if progress is not None:
                    await ctx.session.send_progress_notification(
                        progress, step, 2, message, related_request_id=ctx.request_id
                    )

            await notify(1, "Reading menu")
            try:
                result = await run_in_threadpool(
                    self.read_menu, ctx.request.state.actor, query
                )
            except MenuNotFound:
                return failure(
                    "NOT_FOUND",
                    "Restaurant not found. Check the restaurant ID before trying again.",
                )
            except (SQLAlchemyError, ValidationError):
                return failure(
                    "MENU_UNAVAILABLE",
                    "Could not read the menu. Retry this read later.",
                )
            await notify(2, "Menu ready")
            return menu_content(result), result.model_dump(mode="json")

        # SDK 1.27 catches exceptions inside @call_tool as tool failures. Reject
        # unknown names one level earlier so the client gets JSON-RPC -32602.
        sdk_call = server.request_handlers[types.CallToolRequest]

        async def dispatch(request: types.CallToolRequest):
            if request.params.name != MENU_TOOL.name:
                raise McpError(
                    types.ErrorData(
                        code=types.INVALID_PARAMS,
                        message="Unknown tool. Use tools/list.",
                    )
                )
            return await sdk_call(request)

        server.request_handlers[types.CallToolRequest] = dispatch

    def read_menu(self, actor: Principal, query: MenuQuery) -> MenuResult:
        with Session(self.engine) as db:
            return get_menu(db, actor, query)

    def resolve(self, token: str) -> Principal:
        with Session(self.engine) as db:
            return authenticate(db, token)

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        try:
            request.state.actor = await run_in_threadpool(self.resolve, bearer(request))
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail}, exc.status_code, headers=exc.headers
            )
            return await response(scope, receive, send)
        await self.manager.handle_request(scope, receive, send)
