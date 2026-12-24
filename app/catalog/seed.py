"""Validate the complete source before writing either collection."""

import argparse
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from pydantic import TypeAdapter
from sqlalchemy import MetaData, Table
from sqlalchemy.dialects.postgresql import insert

from app.catalog.models import Dish, Restaurant
from app.core.database import make_engine
from app.core.settings import Settings


class SeedReport(NamedTuple):
    restaurants: int
    dishes: int


def read_catalog(source: Path) -> tuple[list[Restaurant], list[Dish]]:
    restaurants = TypeAdapter(list[Restaurant]).validate_json(
        (source / "restaurants.json").read_bytes()
    )
    dishes = TypeAdapter(list[Dish]).validate_json(
        (source / "dishes.json").read_bytes()
    )
    ids = {r.id for r in restaurants}
    if len(ids) != len(restaurants) or ids != {f"R{i:03}" for i in range(1, 121)}:
        raise ValueError("Expected 120 unique restaurants")
    dish_ids = {d.id for d in dishes}
    if len(dish_ids) != len(dishes) or dish_ids != {f"D{i:04}" for i in range(1, 3001)}:
        raise ValueError("Expected the original 3,000 unique dish IDs")
    if Counter(d.restaurant_id for d in dishes) != {key: 25 for key in ids}:
        raise ValueError("Expected 25 dishes per restaurant and no orphaned dishes")
    return restaurants, dishes


def seed_catalog(source: Path) -> SeedReport:
    restaurants, dishes = read_catalog(source)
    engine = make_engine(Settings())
    try:
        with engine.begin() as conn:
            for name, records in (("restaurants", restaurants), ("dishes", dishes)):
                table = Table(name, MetaData(), autoload_with=conn)
                stmt = insert(table)
                upsert = stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={
                        c.name: stmt.excluded[c.name] for c in table.c if c.name != "id"
                    },
                )
                conn.execute(upsert, [row.model_dump() for row in records])
    finally:
        engine.dispose()
    return SeedReport(len(restaurants), len(dishes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, nargs="?", default=Path("data"))
    print(seed_catalog(parser.parse_args().source))
