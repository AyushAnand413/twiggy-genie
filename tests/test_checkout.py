from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from wire import rpc

from app.accounts.schemas import EvalProfile
from app.accounts.service import issue_eval_token
from app.core.settings import Settings
from app.main import create_app


def buyer(db, city="Bengaluru", budget=3000, diet="veg"):
    with Session(db) as session:
        token = issue_eval_token(
            EvalProfile(city=city, diet=diet, allergens=[], budget=budget), session
        ).token
    return {"Authorization": "Bearer " + token}


def add(client, h, dish="D2114", **args):
    return client.post("/api/cart", headers=h, json={"dish_id": dish, **args}).json()


def preview(client, h, **args):
    return client.post("/api/orders/preview", headers=h, json=args).json()


def place(client, h, token, **args):
    return client.post(
        "/api/orders", headers=h, json={"confirmation_id": token, **args}
    ).json()


def tool(client, h, name, **args):
    return rpc(client, h, "tools/call", {"name": name, "arguments": args})["result"]


def scalar(db, sql, **args):
    with db.begin() as conn:
        return conn.scalar(text(sql), args)


@contextmanager
def application():
    origin = "https://localhost:8000"
    with TestClient(
        create_app(Settings(public_origin=origin)), base_url=origin
    ) as client:
        yield client


def test_preview_restart_and_supersession(seeded):
    h = buyer(seeded)
    count = scalar(seeded, "SELECT count(*) FROM orders")
    with application() as c:
        assert preview(c, h)["code"] == "EMPTY_CART"
        add(c, h)
        assert preview(c, h, expected_version=0)["code"] == "CART_CHANGED"
        first = preview(c, h, request_id="preview")
        assert first["total"] == 272 and first["stage"] == 1
        assert tool(c, h, "preview_order", request_id="preview")[
            "structuredContent"
        ] == first | {"replayed": True}
        assert (
            preview(c, h, request_id="preview", expected_version=1)["code"]
            == "REQUEST_CONFLICT"
        )
        second = preview(c, h)
        assert first["confirmation_id"] != second["confirmation_id"]
        assert preview(c, h, request_id="preview")["code"] == "STALE_REVIEW"
        assert scalar(seeded, "SELECT count(*) FROM orders") == count
    with application() as c:
        assert place(c, h, first["confirmation_id"])["code"] == "STALE_REVIEW"
        token = second["confirmation_id"]
        assert (
            place(c, buyer(seeded), token)["code"]
            == place(c, h, "invented")["code"]
            == "INVALID_CONFIRMATION"
        )
        result = place(c, h, token, request_id="pay")
        assert result["status"] == "PLACED"
        assert place(c, h, token, request_id="pay") == result | {"replayed": True}
        assert place(c, h, "invented", request_id="pay")["code"] == "REQUEST_CONFLICT"
        assert place(c, h, token)["code"] == "ALREADY_USED"
        assert c.get("/api/cart", headers=h).json()["lines"] == []


def test_review_same_price_swap(client, seeded):
    h = buyer(seeded)
    add(client, h)
    old = preview(client, h)["confirmation_id"]
    assert (
        tool(
            client,
            h,
            "add_to_cart",
            dish_id="D2101",
            operation="replace",
            old_dish_id="D2114",
            expected_version=1,
        )["structuredContent"]["total"]
        == 272
    )
    assert place(client, h, old)["code"] == "STALE_REVIEW"


@pytest.mark.parametrize("qty,total", [(5, 2000), (6, 2114)])
def test_approval_stages(client, seeded, qty, total):
    h = buyer(seeded, "Pune")
    add(client, h, "D0101", quantity=10)
    add(client, h, "D0106", quantity=qty)
    review = preview(client, h)
    assert review["total"] == total
    token = review["confirmation_id"]
    count = scalar(seeded, "SELECT count(*) FROM orders")
    result = place(client, h, token, request_id="one")
    if total > 2000:
        assert result["status"] == "SECOND_CONFIRMATION_REQUIRED"
        assert result["stage"] == 2 and result["expires_at"] == review["expires_at"]
        assert result["confirmation_id"] != token
        assert place(client, h, token, request_id="one") == result | {"replayed": True}
        assert place(client, h, token, request_id="different")["code"] == "ALREADY_USED"
        assert scalar(seeded, "SELECT count(*) FROM orders") == count
        result = place(client, h, result["confirmation_id"], request_id="two")
    assert result["status"] == "PLACED" and result["total"] == total
    assert scalar(seeded, "SELECT count(*) FROM orders") == count + 1


def test_expired_and_profile_change(client, seeded):
    from test_hardening import signup

    h = signup(client)
    add(client, h)
    review = preview(client, h)
    assert (
        client.patch(
            "/api/profile", headers=h, json={"revision": 1, "budget": 420}
        ).status_code
        == 200
    )
    assert place(client, h, review["confirmation_id"])["code"] == "STALE_REVIEW"
    token = preview(client, h)["confirmation_id"]
    from app.core.security import digest

    with seeded.begin() as db:
        db.execute(
            text("UPDATE reviews SET expires_at=now() WHERE digest=:d"),
            {"d": digest(token)},
        )
    assert place(client, h, token)["code"] == "EXPIRED"
    assert place(client, h, token)["code"] == "STALE_REVIEW"


@pytest.mark.parametrize(
    "table,field,value",
    [
        ("dishes", "price", 273),
        ("restaurants", "is_open", False),
        ("dishes", "veg_type", "nonveg"),
        ("dishes", "veg_type", "egg"),
        ("dishes", "jain_friendly", True),
        ("dishes", "prep_minutes", 50),
        ("dishes", "allergens", ["soy"]),
        ("profiles", "address", "Other"),
        ("profiles", "lat", 12.0),
        ("profiles", "budget", 271),
        ("carts", "constraints", '{"max_price":271}'),
    ],
)
def test_recheck(client, seeded, table, field, value):
    from app.core.security import digest

    # Both classifications remain eligible for this customer.
    h = buyer(
        seeded,
        diet="nonveg"
        if field == "jain_friendly" or (field == "veg_type" and value == "nonveg")
        else "veg",
    )
    add(client, h, constraints={"max_eta_minutes": 30, "exclusions": ["soy"]})
    token = preview(client, h)["confirmation_id"]
    condition = {"dishes": "id='D2114'", "restaurants": "id='R085'"}.get(
        table, "user_id=(SELECT user_id FROM reviews WHERE digest=:d)"
    )
    params = {"d": digest(token)}
    old = scalar(seeded, f"SELECT {field} FROM {table} WHERE {condition}", **params)

    def change(v):
        import json

        with seeded.begin() as db:
            db.execute(
                text(f"UPDATE {table} SET {field}=:v WHERE {condition}"),
                params | {"v": json.dumps(v) if isinstance(v, dict) else v},
            )

    try:
        change(value)
        assert place(client, h, token)["code"] == "STALE_REVIEW"
    finally:
        change(old)
    assert place(client, h, token)["code"] == "STALE_REVIEW"
    assert client.get("/api/cart", headers=h).json()["total"] == 272


def test_exact_threshold():
    from app.commerce.checkout import needs_second

    assert not needs_second(2000) and needs_second(2001)


def test_immutable_receipt(client, seeded):
    from sqlalchemy.exc import DBAPIError

    h = buyer(seeded)
    add(client, h)
    receipt = place(client, h, preview(client, h)["confirmation_id"])
    oid = receipt["order_id"]
    for sql in (
        "UPDATE orders SET total=1 WHERE id=:id",
        "UPDATE order_lines SET snapshot='{}' WHERE order_id=:id",
        "DELETE FROM order_lines WHERE order_id=:id",
    ):
        with pytest.raises(DBAPIError, match="Receipt snapshots"), seeded.begin() as db:
            db.execute(text(sql), {"id": oid})
    with seeded.connect() as db:
        db.execute(text("UPDATE dishes SET price=777 WHERE id='D2114'"))
        line = db.scalar(
            text("SELECT snapshot FROM order_lines WHERE order_id=:id"), {"id": oid}
        )
        order = db.scalar(text("SELECT snapshot FROM orders WHERE id=:id"), {"id": oid})
        assert line == receipt["lines"][0] == order["cart"]["lines"][0]
        assert line["unit_price"] == order["cart"]["total"] == 272


def test_cart_limits_and_cross_account(client, seeded):
    a, b = buyer(seeded, budget=50000), buyer(seeded)
    assert add(client, a, quantity=99, request_id="shared")["total"] == 99 * 272
    assert add(client, a)["code"] == "QUANTITY_LIMIT"
    assert add(client, b, request_id="shared")["total"] == 272
    assert client.get("/api/cart", headers=a).json()["total"] == 99 * 272
    assert client.post("/api/orders", json={"confirmation_id": "x"}).status_code == 401
    assert (
        client.post(
            "/api/cart",
            headers=a | {"Origin": "https://invalid.example"},
            json={"dish_id": "D2114"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/cart", headers=a, json={"operation": "set", "quantity": 2}
        ).status_code
        == 422
    )


def test_cart_constraints_survive_switch(client, seeded):
    h = buyer(seeded)
    first = add(client, h, constraints={"exclusions": ["gluten"], "max_price": 300})
    assert (
        add(client, h, "D2421", switch_restaurant=True, expected_version=1)["code"]
        == "ALLERGEN_CONFLICT"
    )
    assert client.get("/api/cart", headers=h).json() == first
    assert add(client, h, "D0618")["code"] == "SWITCH_REQUIRED"
    assert (
        add(client, h, "D0618", switch_restaurant=True, expected_version=1)[
            "constraints"
        ]
        == first["constraints"]
    )
    assert (
        add(client, h, "D0618", quantity=2, operation="set", expected_version=2)["code"]
        == "OVER_BUDGET"
    )


def test_no_raw_challenge_in_history(client, seeded):
    from app.core.security import digest

    h = buyer(seeded)
    add(client, h)
    token = preview(client, h, request_id="key")["confirmation_id"]
    row = scalar(
        seeded, "SELECT row_to_json(r) FROM reviews r WHERE digest=:d", d=digest(token)
    )
    assert token not in str(row)
    assert token not in str(
        scalar(
            seeded,
            "SELECT outcome FROM requests WHERE user_id=:u AND request_id='key'",
            u=row["user_id"],
        )
    )
    assert scalar(
        seeded,
        "SELECT expires_at BETWEEN now()+interval '290 seconds' AND now()+interval '301 seconds' FROM reviews WHERE digest=:d",
        d=digest(token),
    )


def test_remove_from_blocked_cart(client):
    from test_hardening import signup

    h = signup(client)
    assert (
        client.patch(
            "/api/profile", headers=h, json={"revision": 1, "budget": 1000}
        ).status_code
        == 200
    )
    add(client, h, constraints={"max_price": 600})
    assert add(client, h, "D2101")["total"] == 544
    assert (
        client.patch(
            "/api/profile", headers=h, json={"revision": 2, "budget": 1}
        ).status_code
        == 200
    )
    remaining = add(client, h, operation="remove", expected_version=2)
    assert remaining.get("conflicts") == ["OVER_BUDGET"]
    assert preview(client, h)["code"] == "OVER_BUDGET"
    empty = add(client, h, "D2101", operation="remove", expected_version=3)
    assert empty["lines"] == [] and empty["constraints"]["max_price"] is None


def test_noop_profile_save(client):
    from test_hardening import signup

    h = signup(client)
    add(client, h)
    token = preview(client, h)["confirmation_id"]
    assert (
        client.patch(
            "/api/profile", headers=h, json={"revision": 1, "budget": 500}
        ).json()["revision"]
        == 1
    )
    assert place(client, h, token).get("status") == "PLACED"


def test_switch_after_reconnect(client, seeded):
    h = buyer(seeded)
    add(client, h)
    two = add(client, h, "D2101")
    proposal = add(client, h, "D2421")
    assert proposal["code"] == "SWITCH_REQUIRED" and proposal["cart"] == two
    for version, qty in [(2, 2), (3, 3), (4, 2)]:
        assert (
            add(client, h, operation="set", quantity=qty, expected_version=version)[
                "version"
            ]
            == version + 1
        )
    current = tool(client, h, "view_cart")["structuredContent"]
    assert current["version"] == 5 and len(current["lines"]) == 2
    assert (
        add(client, h, "D2421", switch_restaurant=True, expected_version=2)["cart"]
        == current
    )
    assert add(client, h, "D2421")["cart"] == current
    new = add(client, h, "D2421", switch_restaurant=True, expected_version=5)
    assert new["version"] == 6 and [line["dish_id"] for line in new["lines"]] == [
        "D2421"
    ]


def test_second_challenge_expires_without_renewal(client, seeded):
    from app.core.security import digest

    h = buyer(seeded, "Pune")
    add(client, h, "D0101", quantity=15)
    first = preview(client, h)["confirmation_id"]
    second = place(client, h, first, request_id="one")["confirmation_id"]
    with seeded.begin() as db:
        db.execute(
            text("UPDATE reviews SET expires_at=clock_timestamp() WHERE digest=:d"),
            {"d": digest(second)},
        )
    assert place(client, h, first, request_id="one")["code"] == "STALE_REVIEW"
    assert place(client, h, first)["code"] == "ALREADY_USED"
    assert place(client, h, second)["code"] == "EXPIRED"
    assert client.get("/api/cart", headers=h).json()["total"] == 2145


def test_reassigned_dish_removal(client, seeded):
    h = buyer(seeded)
    add(client, h)
    original = add(client, h, "D2101")
    token = preview(client, h)["confirmation_id"]

    def move(rid):
        with seeded.begin() as db:
            db.execute(
                text("UPDATE dishes SET restaurant_id=:rid WHERE id='D2114'"),
                {"rid": rid},
            )

    try:
        move("R007")
        draft = client.get("/api/cart", headers=h).json()
        assert draft.get("conflicts") == ["RESTAURANT_CHANGED"]
        assert place(client, h, token)["code"] == "STALE_REVIEW"
        assert preview(client, h)["code"] == "RESTAURANT_CHANGED"
        assert (
            add(client, h, operation="remove", expected_version=1)["code"]
            == "CART_CHANGED"
        )
        remaining = add(
            client, h, operation="remove", expected_version=original["version"]
        )
        assert remaining["restaurant_id"] == "R085" and remaining["version"] == 3
        assert [line["dish_id"] for line in remaining["lines"]] == ["D2101"]
        assert preview(client, h)["total"] == 272
    finally:
        move("R085")


def test_changed_switch_price(client, seeded):
    h = buyer(seeded)
    add(client, h)
    old = add(client, h, "D2101")
    proposal = add(client, h, "D2421")
    assert proposal["code"] == "SWITCH_REQUIRED"

    def price(value):
        with seeded.begin() as db:
            db.execute(
                text("UPDATE dishes SET price=:price WHERE id='D2421'"),
                {"price": value},
            )

    original = scalar(seeded, "SELECT price FROM dishes WHERE id='D2421'")
    try:
        price(475)
        args = {"switch_restaurant": True, "expected_version": 2}
        changed = add(client, h, "D2421", **args)
        assert changed.get("code") == "SWITCH_CHANGED"
        assert (
            changed["cart"] == old
            and proposal["proposal"]["replacement"]["total"] == 286
        )
        assert changed["proposal"]["replacement"]["total"] == 475
        assert add(client, h, "D2421", **args).get("code") == "SWITCH_REQUIRED"
        assert client.get("/api/cart", headers=h).json() == old
        accepted = add(
            client, h, "D2421", proposal_id=changed["proposal"]["proposal_id"], **args
        )
        assert accepted["total"] == 475 and accepted["version"] == 3
    finally:
        price(original)


@pytest.mark.parametrize("via_mcp", [True, False])
def test_switch_contract(client, seeded, via_mcp):
    h = buyer(seeded)
    add(client, h)
    old = add(client, h, "D2101")
    proposal = add(client, h, "D2421")
    args = {
        "operation": "switch",
        "switch_restaurant": True,
        "expected_version": 2,
        "quantity": 1,
    }
    if via_mcp:
        reply = tool(client, h, "add_to_cart", dish_id="D2421", **args)
        assert not reply["isError"]
        result = reply["structuredContent"]
    else:
        result = add(client, h, "D2421", **args)
    assert result.get("total") == 286
    assert (
        proposal["cart"] == old
        and proposal["proposal"]["replacement"]["lines"] == result["lines"]
    )
    assert result["version"] == 3


def test_stale_edit_replay(client, seeded):
    import json

    h = buyer(seeded)
    add(client, h)
    two = add(client, h, "D2101")
    args = {"expected_version": 1, "operation": "remove", "request_id": "remove"}
    first = add(client, h, **args)
    assert first["code"] == "CART_CHANGED" and first["cart"] == two
    latest = add(client, h)
    retry = add(client, h, **args)
    assert retry["cart"] == latest | {"replayed": True}
    assert retry["code"] == "CART_CHANGED" and retry["replayed"]
    mcp = tool(client, h, "add_to_cart", dish_id="D2114", **args)
    assert mcp["content"][0]["text"] == "CART_CHANGED"
    assert json.loads(mcp["content"][1]["text"]) == retry["cart"]
    assert client.get("/api/cart", headers=h).json() == latest


def test_switch_proposal_scope_and_replay(client, seeded):
    import json

    a, b = buyer(seeded), buyer(seeded)
    original = add(client, a)
    add(client, b)
    args = {"dish_id": "D2421", "operation": "switch", "expected_version": 1}
    offered = tool(client, a, "add_to_cart", **args)
    assert offered["isError"] and offered["content"][0]["text"] == "SWITCH_REQUIRED"
    proposal = json.loads(offered["content"][1]["text"])
    assert (
        proposal["cart"] == original and proposal["proposal"]["expected_version"] == 1
    )
    consent = args | {
        "switch_restaurant": True,
        "proposal_id": proposal["proposal"]["proposal_id"],
    }
    foreign = tool(client, b, "add_to_cart", **consent)
    assert foreign["content"][0]["text"] == "SWITCH_CHANGED"
    changed = tool(client, a, "add_to_cart", **consent, quantity=2)
    assert changed["content"][0]["text"] == "SWITCH_CHANGED"
    assert client.get("/api/cart", headers=a).json() == original
    assert client.get("/api/cart", headers=b).json() == original
    updated = json.loads(changed["content"][1]["text"])["proposal"]
    assert updated["replacement"]["total"] == 572
    latest = consent | {
        "quantity": 2,
        "proposal_id": updated["proposal_id"],
        "request_id": "switch",
    }
    accepted = tool(client, a, "add_to_cart", **latest)["structuredContent"]
    assert accepted["total"] == 572
    assert client.post("/api/cart", headers=a, json=latest).json() == accepted | {
        "replayed": True
    }


def test_no_unquoted_switch(client, seeded):
    h = buyer(seeded)
    first = add(client, h)
    args = {"expected_version": 1, "switch_restaurant": True}
    proposal = add(client, h, "D2421", **args)
    assert proposal["code"] == "SWITCH_REQUIRED" and proposal["cart"] == first
    assert add(client, h, "D2421", **args)["code"] == "SWITCH_REQUIRED"
    assert (
        add(
            client, h, "D2421", proposal_id=proposal["proposal"]["proposal_id"], **args
        )["total"]
        == 286
    )
