from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _load(name: str) -> list[dict[str, Any]]:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))

RESTAURANTS = _load("restaurants.json")
DISHES = _load("dishes.json")
INTENTS = _load("intents.json")
RESTAURANT_BY_ID = {r["id"]: r for r in RESTAURANTS}
DISH_BY_ID = {d["id"]: d for d in DISHES}
DISHES_BY_RESTAURANT: dict[str, list[dict[str, Any]]] = {}
for dish in DISHES:
    DISHES_BY_RESTAURANT.setdefault(dish["restaurant_id"], []).append(dish)

CITY_CENTERS: dict[str, tuple[float, float]] = {}
for city in sorted({r["city"] for r in RESTAURANTS}):
    rows = [r for r in RESTAURANTS if r["city"] == city]
    CITY_CENTERS[city] = (
        sum(float(r["lat"]) for r in rows) / len(rows),
        sum(float(r["lng"]) for r in rows) / len(rows),
    )


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def travel_minutes(restaurant: dict[str, Any], profile: dict[str, Any]) -> int:
    lat = profile.get("lat")
    lng = profile.get("lng")
    if lat is None or lng is None:
        lat, lng = CITY_CENTERS.get(profile.get("city", restaurant["city"]), (restaurant["lat"], restaurant["lng"]))
    km = distance_km(float(lat), float(lng), float(restaurant["lat"]), float(restaurant["lng"]))
    # A conservative 25 km/h city-average model, rounded up to whole minutes.
    return max(1, math.ceil(km / 25.0 * 60.0))


def delivery_eta(dish: dict[str, Any], restaurant: dict[str, Any], profile: dict[str, Any]) -> int:
    return int(dish["prep_minutes"]) + travel_minutes(restaurant, profile)
