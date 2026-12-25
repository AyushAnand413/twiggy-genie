import json
import logging
from uuid import uuid4

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.catalog.menu import MenuNotFound, get_menu
from app.catalog.paging import StaleCursor
from app.catalog.search import search
from app.commerce.cart import edit_cart, view_cart
from app.commerce.checkout import place_order, preview_order
from app.commerce.contracts import Cart, CartEdit, Input, Order, Place, Preview, Review
from app.commerce.operations import Rejected
from app.core.security import Principal
from app.transport.contracts import MenuQuery, MenuResult, SearchQuery, SearchResult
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


SEARCH_TOOL = types.Tool(
    name="search_restaurants",
    description=(
        "Find eligible dishes in the account city. Use restaurant_name for an "
        "outlet and query for a dish. If status is NEEDS_CLARIFICATION, ask "
        "the user before choosing an outlet. Pass any extra exclusions. "
        "To continue, repeat the filters with next_cursor as cursor. "
        "Listed allergens cannot guarantee allergy safety. Read only."
    ),
    inputSchema=SearchQuery.model_json_schema(),
    outputSchema=SearchResult.model_json_schema(),
    annotations=types.ToolAnnotations(
        title="Search restaurants", readOnlyHint=True, openWorldHint=False
    ),
)
TOOLS = {
    MENU_TOOL.name: (MENU_TOOL, MenuQuery),
    SEARCH_TOOL.name: (SEARCH_TOOL, SearchQuery),
}


COMMERCE = {
    "preview_order": (
        Preview,
        Review,
        preview_order,
        "Review the cart and destination. Replaces the prior review. No stock held and no order placed.",
    ),
    "place_order": (
        Place,
        Order | Review,
        place_order,
        "Place only after explicit approval. SECOND_CONFIRMATION_REQUIRED needs a new yes and the new ID. Retry only with identical request_id and input.",
    ),
    "view_cart": (
        Input,
        Cart,
        view_cart,
        "Read the current cart, restrictions, conflicts and version.",
    ),
    "add_to_cart": (
        CartEdit,
        Cart,
        edit_cart,
        "Edit a draft only. Use set for absolute quantities. For a new restaurant first add without consent. Show removed cart and proposed replacement. After consent use switch, switch_restaurant=true, expected_version and proposal_id. Retry writes only with the same request_id.",
    ),
}
for name, (args, output, _, description) in COMMERCE.items():
    TOOLS[name] = (
        types.Tool(
            name=name,
            description=description,
            inputSchema=args.model_json_schema(),
            outputSchema=TypeAdapter(output).json_schema() | {"type": "object"},
            annotations=types.ToolAnnotations(
                readOnlyHint=name == "view_cart",
                destructiveHint=name != "view_cart",
                openWorldHint=False,
            ),
        ),
        args,
    )


def search_content(result: SearchResult) -> list[types.TextContent]:
    summary = (
        result.explanation
        or f"{result.total_matches} matching dishes. "
        + " ".join(
            f"{c.dish_id} {c.dish_name} at {c.restaurant_name}, INR {c.total}, about {c.eta_minutes} min."
            for c in result.choices
        )
    )
    if result.next_cursor:
        summary += " More results available. Continue with next_cursor."
    return [
        types.TextContent(type="text", text=summary),
        types.TextContent(type="text", text=result.model_dump_json()),
    ]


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
    validators = {}
    for name, (tool, _) in TOOLS.items():
        Draft202012Validator.check_schema(tool.outputSchema)
        validators[name] = Draft202012Validator(tool.outputSchema)

    def read(
        name: str, actor: Principal, query: MenuQuery | SearchQuery | Input
    ) -> types.CallToolResult:
        with Session(engine) as db:
            if name in COMMERCE:
                result = COMMERCE[name][2](db, actor, query)
            elif isinstance(query, SearchQuery):
                result = search(db, actor, query)
            else:
                result = get_menu(db, actor, query)
        # Release the DB connection before serialization. An explicit result
        # bypasses the SDK's synchronous schema compilation on the event loop.
        data = result.model_dump(mode="json", warnings="error")
        validators[name].validate(data)
        if name in COMMERCE:
            summary = f"Cart v{result.version}, INR {result.total}. No order placed."
            if isinstance(result, Review):
                summary = f"{result.status}. INR {result.total} to {result.destination}. Availability checked again at checkout. Ask for explicit approval."
            elif isinstance(result, Order):
                summary = f"Order {result.order_id} placed for INR {result.total}."
            if result.replayed:
                summary = "Recorded result. " + summary
            return types.CallToolResult(
                content=[
                    types.TextContent(type="text", text=summary),
                    types.TextContent(type="text", text=result.model_dump_json()),
                ],
                structuredContent=data,
            )
        content = (
            search_content(result)
            if isinstance(result, SearchResult)
            else menu_content(result)
        )
        return types.CallToolResult(content=content, structuredContent=data)

    @server.list_tools()
    async def tools():
        return [tool for tool, _ in TOOLS.values()]

    # Strict Pydantic validation avoids echoing arbitrary input in SDK errors.
    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict):
        try:
            return await execute(name, arguments)
        except Exception as exc:  # noqa: BLE001 - last boundary before SDK stringification
            # Never hand SDK exception text, query values or credentials.
            ref = uuid4().hex
            logging.getLogger(__name__).error(
                "Tool failure %s (%s) ref=%s", name, type(exc).__name__, ref
            )
            return errors.failure("INTERNAL_ERROR", f"Tool failed. Reference {ref}.")

    async def execute(name: str, arguments: dict):
        _, model = TOOLS[name]
        try:
            query = model.model_validate(arguments)
        except ValidationError as exc:
            return errors.invalid_argument(name, model, exc)
        ctx = server.request_context
        progress = ctx.meta.progressToken if ctx.meta else None

        async def notify(step, message):
            if progress is not None:
                await ctx.session.send_progress_notification(
                    progress, step, 2, message, related_request_id=ctx.request_id
                )

        searching = isinstance(query, SearchQuery)
        await notify(
            1,
            name
            if name in COMMERCE
            else "Searching restaurants"
            if searching
            else "Reading menu",
        )
        try:
            result = await run_in_threadpool(read, name, ctx.request.state.actor, query)
        except Rejected as exc:
            return errors.failure(
                exc.code,
                json.dumps(exc.data())
                if exc.proposal
                else exc.cart.model_dump_json()
                if exc.cart
                else "Check the cart and restrictions before trying again.",
            )
        except StaleCursor:
            return errors.failure("STALE_CURSOR", "Restart the search without cursor.")
        except MenuNotFound:
            return errors.menu_not_found()
        except (SQLAlchemyError, ValidationError):
            if name in COMMERCE:
                return errors.failure(
                    "COMMERCE_UNAVAILABLE",
                    "Check the cart. Retry writes only with the original request ID.",
                )
            if searching:
                return errors.failure(
                    "SEARCH_UNAVAILABLE",
                    "Could not search restaurants. Retry this read later.",
                )
            return errors.menu_unavailable()
        await notify(
            2,
            "Done"
            if name in COMMERCE
            else "Search ready"
            if searching
            else "Menu ready",
        )
        return result

    # SDK 1.27 catches exceptions inside @call_tool as tool failures. Reject
    # unknown names one level earlier so the client gets JSON-RPC -32602.
    sdk_call = server.request_handlers[types.CallToolRequest]

    async def dispatch(request: types.CallToolRequest):
        if request.params.name not in TOOLS:
            raise errors.unknown_tool()
        return await sdk_call(request)

    server.request_handlers[types.CallToolRequest] = dispatch
