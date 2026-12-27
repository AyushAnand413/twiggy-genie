from uuid import uuid4


def signup(client):
    response = client.post(
        "/api/signup",
        json={
            "login": uuid4().hex,
            "password": uuid4().hex,
            "profile": {
                "city": "Bengaluru",
                "address": "Test gate",
                "lat": 12.9716,
                "lng": 77.5946,
                "diet": "veg",
                "allergens": [],
                "budget": 3000,
            },
        },
    )
    assert response.status_code == 201
    return {"x-csrf-token": response.json()["csrf_token"]}


def test_private_versions(client):
    assert client.get("/api/web/version").status_code == 401
    h = signup(client)
    assert client.get("/api/web/version").json()["version"] == 0
    assert client.post("/api/web/snapshot").status_code == 403
    assert (
        client.post("/api/cart", json={"dish_id": "D2114"}, headers=h).status_code
        == 200
    )
    data = client.get("/api/web/version").json()
    assert data["version"] == 1 and "D2114" not in str(data)
    signup(client)
    assert client.get("/api/web/version").json()["version"] == 0


def test_reconnect_and_isolation(client, live_server):
    import asyncio
    import json

    import httpx

    headers = signup(client)

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=headers, trust_env=False) as a,
        ):
            for cookie in client.cookies.jar:
                a.cookies.set(cookie.name, cookie.value)

            async def edit(n, q):
                return await a.post(
                    "/api/cart",
                    json={
                        "dish_id": "D2114",
                        "operation": "set" if n else "add",
                        "quantity": q,
                        "expected_version": n,
                    },
                )

            assert (await edit(0, 1)).is_success
            results = await asyncio.gather(edit(1, 2), edit(1, 3))
            assert sorted(r.status_code for r in results) == [200, 409]
            assert (await edit(2, 4)).is_success
            assert (await edit(3, 5)).is_success
            async with a.stream("GET", "/api/web/events?after=1") as stream:
                async for line in stream.aiter_lines():
                    if line.startswith("data:"):
                        assert (
                            json.loads(line[5:])["version"] == 4 and "D2114" not in line
                        )
                        break
                else:
                    raise AssertionError("missing snapshot hint")
            assert (await a.post("/api/web/snapshot")).json()["cart"]["version"] == 4
            async with httpx.AsyncClient(base_url=url, trust_env=False) as b:
                profile = {"city": "Bengaluru", "diet": "veg", "allergens": []}
                tokens = [
                    (await b.post("/api/eval/token", json=profile)).json()["token"]
                    for _ in range(2)
                ]
                assert tokens[0] != tokens[1]
                for token in tokens:
                    b.headers["Authorization"] = "Bearer " + token
                    assert (await b.get("/api/cart")).json()["lines"] == []
                    assert (await b.get("/api/web/events")).status_code == 401

    asyncio.run(run())
