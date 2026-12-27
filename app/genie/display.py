"""Supplement the verified ETA with catalogue preparation time for display."""

from sqlalchemy import text


def enrich(engine, events):
    targets = []
    for event in events:
        data = event["data"]
        if event["event"] == "review_ready":
            targets.append((data, [line["dish_id"] for line in data["lines"]]))
        elif event["event"] == "text" and isinstance(data, dict):
            targets.extend(
                (item, [item["dish_id"]])
                for item in data.get("choices", [])
                if "dish_id" in item
            )
    if not targets:
        return
    with engine.connect() as db:
        rows = db.execute(
            text("SELECT id,prep_minutes FROM dishes WHERE id=ANY(:ids)"),
            {"ids": [key for _, keys in targets for key in keys]},
        )
        prep = dict(rows.all())
    for item, keys in targets:
        if keys and all(key in prep for key in keys):
            item["prep_minutes"] = max(prep[k] for k in keys)
