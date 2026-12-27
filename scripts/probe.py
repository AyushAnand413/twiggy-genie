"""Exercise the deployed path using a fresh identity and the official MCP client."""

import argparse
import asyncio
import json
from time import monotonic

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class ProgressArrivals:
    """Measure distinct network reads, independent of SDK callback scheduling."""

    def __init__(self):
        self.times = []
        self.tail = b""

    def observe(self, chunk: bytes, now: float):
        marker = b'"notifications/progress"'
        data = self.tail + chunk
        self.times.extend([now] * data.count(marker))
        self.tail = data[-(len(marker) - 1) :]

    @property
    def separate(self):
        return len(self.times) == 2 and self.times[0] < self.times[1]


class ObservedStream(httpx.AsyncByteStream):
    def __init__(self, source, arrivals):
        self.source = source
        self.arrivals = arrivals

    async def __aiter__(self):
        async for chunk in self.source:
            self.arrivals.observe(chunk, monotonic())
            yield chunk

    async def aclose(self):
        await self.source.aclose()


async def probe(
    base_url: str, *, check_stream: bool = False, checkout: bool = False
) -> int:
    if not __debug__:
        raise RuntimeError("Probe requires Python assertions enabled")
    arrivals = ProgressArrivals()

    async def observe_sse(response):
        if response.headers.get("content-type", "").startswith("text/event-stream"):
            response.stream = ObservedStream(response.stream, arrivals)

    base_url = base_url.rstrip("/")
    profile = {
        "city": "Bengaluru",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 500,
    }
    url = base_url + "/mcp"
    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=30,
        headers={"Accept-Encoding": "identity"},
        event_hooks={"response": [observe_sse]},
    ) as http:
        assert (await http.get(base_url + "/health")).status_code == 200
        assert (await http.get(base_url + "/ready")).status_code == 200
        assert (await http.post(url)).status_code == 401
        response = await http.post(base_url + "/api/eval/token", json=profile)
        response.raise_for_status()
        http.headers["Authorization"] = "Bearer " + response.json()["token"]
        assert (
            await http.post(url, headers={"Origin": "https://bad.invalid"})
        ).status_code == 403
        rest = await http.get(base_url + "/api/restaurants/R001/menu")
        rest.raise_for_status()
        progress = []

        async def record(value, total, message):
            progress.append(value)

        async with (
            streamable_http_client(url, http_client=http) as (reader, writer, _),
            ClientSession(reader, writer) as client,
        ):
            await client.initialize()
            listing = await client.list_tools()
            menu = next(tool for tool in listing.tools if tool.name == "get_menu")
            assert (
                menu.inputSchema["required"] == ["restaurant_id"] and menu.outputSchema
            )
            params = {"restaurant_id": "R001"}
            result = await client.call_tool(
                "get_menu", params, progress_callback=record
            )
            assert not result.isError and result.structuredContent == rest.json()
            assert menu.annotations and menu.annotations.readOnlyHint is True
            assert "eligible" in result.content[0].text
            assert json.loads(result.content[1].text) == result.structuredContent
            assert progress == [1, 2]
            if check_stream:
                if not arrivals.separate:
                    raise RuntimeError(
                        "Could not verify separate progress arrivals. Check proxy buffering."
                    )
                gap = 1000 * (arrivals.times[1] - arrivals.times[0])
                print(f"Progress received in distinct reads, {gap:.2f} ms apart.")
            rows = result.structuredContent["dishes"]
            assert [d["id"] for d in rows] == [f"D{i:04}" for i in range(1, 26)]
            assert all(d["restaurant_id"] == "R001" for d in rows)
            assert rows[0]["eligible"] and not rows[1]["eligible"]
            filters = {"veg_only": True, "max_price": 272, "min_spice": 4}
            filtered = await client.call_tool(
                "get_menu", {"restaurant_id": "R085", **filters}
            )
            rest_filtered = await http.get(
                base_url + "/api/restaurants/R085/menu", params=filters
            )
            rest_filtered.raise_for_status()
            assert (
                not filtered.isError
                and filtered.structuredContent == rest_filtered.json()
            )
            assert any(
                d["id"] == "D2114" and d["eligible"]
                for d in filtered.structuredContent["dishes"]
            )
            for change in (
                {"owner": "x"},
                {"price": 1},
                {"skip_confirmation": True},
                {"restaurant_id": "R999"},
                {"restaurant_id": 1},
            ):
                assert (await client.call_tool("get_menu", params | change)).isError
            search = next(t for t in listing.tools if t.name == "search_restaurants")
            assert search.outputSchema and not search.inputSchema.get("required")
            request = {"min_spice": 4, "max_price": 299, "max_eta_minutes": 30}
            matches = await client.call_tool("search_restaurants", request)
            rest_matches = await http.get(base_url + "/api/restaurants", params=request)
            rest_matches.raise_for_status()
            assert (
                not matches.isError and matches.structuredContent == rest_matches.json()
            )
            assert matches.structuredContent["choices"][0]["dish_id"] == "D2114"
            page_request = request | {"page_size": 3}
            first = await client.call_tool("search_restaurants", page_request)
            assert not first.isError and first.structuredContent["total_matches"] == 4
            cursor = first.structuredContent["next_cursor"]
            assert cursor
            second = await client.call_tool(
                "search_restaurants", page_request | {"cursor": cursor}
            )
            assert not second.isError and second.structuredContent["matches"] == [
                {"restaurant_id": "R073", "dish_id": "D1815"}
            ]
            assert second.structuredContent["next_cursor"] is None
            branch_query = {"restaurant_name": "Dosa Junction"}
            branches = await client.call_tool("search_restaurants", branch_query)
            response = await http.get(
                base_url + "/api/restaurants", params=branch_query
            )
            response.raise_for_status()
            assert (
                not branches.isError and branches.structuredContent == response.json()
            )
            data = branches.structuredContent
            assert data["status"] == "NEEDS_CLARIFICATION" and not data["matches"]
            ids = [r["restaurant_id"] for r in data["restaurants"]]
            assert ids == ["R007", "R097"]
            selected = await client.call_tool("get_menu", {"restaurant_id": ids[1]})
            assert (
                not selected.isError
                and selected.structuredContent["restaurant_id"] == ids[1]
            )
            if checkout:
                draft = await client.call_tool("add_to_cart", {"dish_id": "D2114"})
                assert not draft.isError and draft.structuredContent["total"] == 272
                assert (
                    await client.call_tool("view_cart", {})
                ).structuredContent == draft.structuredContent
                quote = await client.call_tool("preview_order", {})
                assert not quote.isError
                params = {
                    "confirmation_id": quote.structuredContent["confirmation_id"],
                    "request_id": "sdk",
                }
                order = await client.call_tool("place_order", params)
                assert (
                    not order.isError and order.structuredContent["status"] == "PLACED"
                )
                retry = await http.post(base_url + "/api/orders", json=params)
                assert retry.json() == order.structuredContent | {"replayed": True}
            return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url")
    count = asyncio.run(probe(parser.parse_args().base_url, check_stream=True))
    print(f"R001: {count} dishes. REST and MCP agree. Two progress events received.")
