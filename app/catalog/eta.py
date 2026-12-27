"""Simulated delivery with one trip and parallel preparation."""

from collections.abc import Callable, Iterable
from functools import cache
from math import asin, ceil, cos, radians, sin, sqrt

type Point = tuple[float, float]
EARTH_RADIUS_KM = 6371
SPEED_KMH = 20


def distance_km(restaurant: Point, destination: Point) -> float:
    lat1, lng1 = map(radians, restaurant)
    lat2, lng2 = map(radians, destination)
    a = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, a)))


def travel_minutes(km: float) -> int:
    return ceil(km * 60 / SPEED_KMH)


type TripLookup = Callable[[Point], tuple[float, int]]


def trips_to(destination: Point) -> TripLookup:
    """One request, one destination. Share exact distance and rounded travel."""

    @cache
    def trip(origin: Point) -> tuple[float, int]:
        km = distance_km(origin, destination)
        return km, travel_minutes(km)

    return trip


def eta_minutes(
    restaurant: Point, destination: Point, prep_minutes: Iterable[int]
) -> int:
    return max(prep_minutes) + travel_minutes(distance_km(restaurant, destination))
