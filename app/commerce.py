from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

from fastapi import HTTPException

from .catalog import DISHES_BY_RESTAURANT, DISH_BY_ID, RESTAURANT_BY_ID, RESTAURANTS, delivery_eta
from .db import db, json_dump, json_load
from .security import normalize_allergens

ORDER_STATES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STEP_SECONDS = [0, 8, 20, 40, 75]
DELIVERY_FEE = 30.0
LARGE_ORDER_THRESHOLD = 2000.0
CONFIRMATION_TTL_SECONDS = 300
DIET_STRICTNESS = {"jain": 0, "veg": 1, "eggetarian": 2, "nonveg": 3}


_ALLERGEN_ALIASES = {
    "groundnut": "peanut", "peanuts": "peanut", "tree nuts": "tree_nut", "treenut": "tree_nut",
    "nuts": "tree_nut", "milk": "dairy", "lactose": "dairy", "cheese": "dairy",
    "butter": "dairy", "prawns": "shellfish", "shrimp": "shellfish", "prawn": "shellfish",
    "soya": "soy", "eggs": "egg", "wheat": "gluten", "maida": "gluten",
}


def normalized(value: str) -> str:
    return "".join(ch for ch in str(value).casefold() if ch.isalnum())


def _canonical_allergen(value: str) -> str:
    key = str(value).strip().casefold().replace("-", " ")
    return _ALLERGEN_ALIASES.get(key, _ALLERGEN_ALIASES.get(normalized(key), key.replace(" ", "_")))


def normalize_request_allergens(values: list[str] | None) -> list[str]:
    try:
        return normalize_allergens(values or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def allergen_conflict(dish: dict[str, Any], allergens: list[str]) -> str | None:
    dish_allergens = {_canonical_allergen(a) for a in dish.get("allergens", [])}
    for allergen in allergens:
        canonical = _canonical_allergen(allergen)
        if canonical in dish_allergens:
            return allergen
    return None


def diet_conflict(dish: dict[str, Any], diet: str) -> bool:
    """Return True when structured dish metadata violates the profile diet."""
    if diet not in {"veg", "jain", "eggetarian", "nonveg"}:
        return True
    kind = dish.get("veg_type", "nonveg")
    if diet == "veg":
        return kind != "veg"
    if diet == "jain":
        return kind != "veg" or not bool(dish.get("jain_friendly"))
    if diet == "eggetarian":
        return kind == "nonveg"
    return False


def restaurant_accepting_orders(restaurant: dict[str, Any]) -> bool:
    """Fail closed on closed restaurants and malformed schedule metadata."""
    if not bool(restaurant.get("is_open", False)):
        return False
    hours = str(restaurant.get("open_hours", "")).strip()
    try:
        start_s, end_s = hours.split("-", 1)
        start = datetime.strptime(start_s.strip(), "%H:%M").time()
        end = datetime.strptime(end_s.strip(), "%H:%M").time()
        now = datetime.now(ZoneInfo("Asia/Kolkata")).time()
        if start <= end:
            return start <= now < end
        return now >= start or now < end
    except (ValueError, TypeError):
        return False


def normalize_request_diet(profile: dict[str, Any], requested: str | None) -> str | None:
    """Accept only stricter one-turn diet requests; never let a request loosen the profile."""
    if requested is None:
        return None
    requested = str(requested).strip().casefold()
    if requested not in {"veg", "jain"}:
        raise HTTPException(422, "A request-level diet can only tighten to veg or jain")
    saved = str(profile.get("diet", "veg")).casefold()
    if saved not in DIET_STRICTNESS:
        raise HTTPException(422, "Saved diet profile is invalid")
    return requested if DIET_STRICTNESS[requested] < DIET_STRICTNESS[saved] else None


def _profile_with_cart_constraints(
    profile: dict[str, Any], constraints: list[str], requested_diet: str | None = None
) -> tuple[dict[str, Any], list[str], str | None]:
    """Resolve persisted request restrictions separately from allergen exclusions."""
    request_diet = normalize_request_diet(profile, requested_diet)
    effective_profile = dict(profile)
    if request_diet:
        effective_profile["diet"] = request_diet
    request_exclusions = sorted(set(constraints))
    return effective_profile, request_exclusions, request_diet


def _read_cart(con, user_id: str) -> tuple[list[dict[str, Any]], list[str], str | None]:
    row = con.execute(
        "SELECT items_json, constraints_json, diet_constraint FROM carts WHERE user_id=?", (user_id,)
    ).fetchone()
    if not row:
        return [], [], None
    return json_load(row["items_json"], []), json_load(row["constraints_json"], []), row["diet_constraint"]


def _cart(user_id: str) -> list[dict[str, Any]]:
    with db() as con:
        items, _, _ = _read_cart(con, user_id)
    return items


def _write_cart(
    con, user_id: str, items: list[dict[str, Any]], constraints: list[str], diet_constraint: str | None = None
) -> None:
    con.execute(
        "INSERT INTO carts(user_id,items_json,constraints_json,diet_constraint,updated_at) VALUES(?,?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET items_json=excluded.items_json, "
        "constraints_json=excluded.constraints_json,diet_constraint=excluded.diet_constraint,updated_at=excluded.updated_at",
        (user_id, json_dump(items), json_dump(sorted(set(constraints))), diet_constraint, time.time()),
    )


def _decorate_item(dish_id: str, quantity: int, profile: dict[str, Any]) -> dict[str, Any]:
    dish = DISH_BY_ID[dish_id]
    restaurant = RESTAURANT_BY_ID[dish["restaurant_id"]]
    return {
        "dish_id": dish_id,
        "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"],
        "dish_name": dish["name"],
        "quantity": int(quantity),
        "unit_price": float(dish["price"]),
        "line_total": round(float(dish["price"]) * int(quantity), 2),
        "eta_minutes": delivery_eta(dish, restaurant, profile),
    }


def _guard_dish(dish: dict[str, Any], profile: dict[str, Any], extra_allergens: list[str] | None = None) -> None:
    if diet_conflict(dish, profile.get("diet", "veg")):
        raise HTTPException(422, f"Diet guardrail blocked {dish['name']} for profile diet={profile.get('diet')}.")
    allergens = list(profile.get("allergens", [])) + list(extra_allergens or [])
    conflict = allergen_conflict(dish, allergens)
    if conflict:
        raise HTTPException(422, f"Allergen guardrail blocked {dish['name']}: contains {conflict}.")


def _cart_summary(
    user: dict[str, Any], raw_items: list[dict[str, Any]], constraints: list[str], diet_constraint: str | None = None
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    user_city = str(user.get("city", "")).casefold()
    effective_profile, request_exclusions, request_diet = _profile_with_cart_constraints(user, constraints, diet_constraint)
    for item in raw_items:
        dish = DISH_BY_ID.get(item.get("dish_id"))
        if not dish:
            raise HTTPException(409, "Cart contains an unknown catalogue item. Clear the cart and try again.")
        restaurant = RESTAURANT_BY_ID[dish["restaurant_id"]]
        if restaurant["city"].casefold() != user_city:
            raise HTTPException(409, "Cart contains an item outside your current delivery city. Clear the cart and order again.")
        _guard_dish(dish, effective_profile, request_exclusions)
        if not restaurant_accepting_orders(restaurant):
            raise HTTPException(409, f"{restaurant['name']} is no longer accepting orders")
        items.append(_decorate_item(item["dish_id"], int(item["quantity"]), effective_profile))
    subtotal = round(sum(x["line_total"] for x in items), 2)
    delivery_fee = DELIVERY_FEE if items else 0.0
    return {
        "items": items,
        "item_count": sum(x["quantity"] for x in items),
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "total": round(subtotal + delivery_fee, 2),
        "currency": "INR",
        "request_exclusions": request_exclusions,
        "request_diet": request_diet,
    }


def search_restaurants(user: dict[str, Any], cuisine: str | None = None, veg: bool | None = None,
                       max_price: float | None = None, min_rating: float = 0,
                       max_eta: int | None = None, query: str | None = None,
                       exclude_allergens: list[str] | None = None,
                       diet_constraint: str | None = None) -> list[dict[str, Any]]:
    request_exclusions = normalize_request_allergens(exclude_allergens)
    effective_profile = dict(user)
    stricter_diet = normalize_request_diet(user, diet_constraint)
    if stricter_diet:
        effective_profile["diet"] = stricter_diet
    out: list[dict[str, Any]] = []
    for restaurant in RESTAURANTS:
        if restaurant["city"].casefold() != str(user.get("city", "")).casefold():
            continue
        if cuisine and cuisine.casefold() not in restaurant["cuisine"].casefold():
            continue
        if query and query.casefold() not in f"{restaurant['name']} {restaurant['cuisine']}".casefold():
            continue
        if float(restaurant["rating"]) < float(min_rating or 0):
            continue
        eligible = []
        for dish in DISHES_BY_RESTAURANT[restaurant["id"]]:
            if veg is True and dish["veg_type"] != "veg":
                continue
            if veg is False and dish["veg_type"] == "veg":
                continue
            try:
                _guard_dish(dish, effective_profile, request_exclusions)
            except HTTPException:
                continue
            if max_price is not None and float(dish["price"]) > float(max_price):
                continue
            eta = delivery_eta(dish, restaurant, user)
            if max_eta is not None and eta > max_eta:
                continue
            eligible.append((dish, eta))
        if not eligible:
            continue
        out.append({
            "id": restaurant["id"], "name": restaurant["name"], "city": restaurant["city"],
            "cuisine": restaurant["cuisine"], "rating": restaurant["rating"],
            "is_open": restaurant["is_open"], "accepting_orders": restaurant_accepting_orders(restaurant),
            "eligible_dishes": len(eligible),
            "min_delivery_eta": min(eta for _, eta in eligible),
            "min_price": min(float(d["price"]) for d, _ in eligible),
        })
    return sorted(out, key=lambda r: (not r["accepting_orders"], r["min_delivery_eta"], -r["rating"]))


def get_menu(user: dict[str, Any], restaurant_id: str, include_unavailable: bool = False,
             extra_allergens: list[str] | None = None, diet_constraint: str | None = None) -> dict[str, Any]:
    restaurant = RESTAURANT_BY_ID.get(restaurant_id)
    if not restaurant:
        raise HTTPException(404, "Restaurant not found")
    if restaurant["city"].casefold() != str(user.get("city", "")).casefold():
        raise HTTPException(404, "Restaurant is not available in this user's city")
    request_exclusions = normalize_request_allergens(extra_allergens)
    effective_profile = dict(user)
    stricter_diet = normalize_request_diet(user, diet_constraint)
    if stricter_diet:
        effective_profile["diet"] = stricter_diet
    dishes = []
    for dish in DISHES_BY_RESTAURANT[restaurant_id]:
        try:
            _guard_dish(dish, effective_profile, request_exclusions)
            safe, reason = True, None
        except HTTPException as exc:
            safe, reason = False, str(exc.detail)
        if safe or include_unavailable:
            dishes.append({
                **dish,
                "delivery_eta_minutes": delivery_eta(dish, restaurant, effective_profile),
                "safe_for_profile": safe,
                "blocked_reason": reason,
            })
    return {
        "restaurant": {k: restaurant[k] for k in ("id", "name", "city", "cuisine", "rating", "is_open", "open_hours")},
        "accepting_orders": restaurant_accepting_orders(restaurant),
        "dishes": dishes,
    }


def _invalidate_budget_prompt(user_id: str) -> None:
    with db() as con:
        con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user_id,))


def add_to_cart(user: dict[str, Any], dish_id: str, quantity: int = 1,
                extra_allergens: list[str] | None = None, diet_constraint: str | None = None) -> dict[str, Any]:
    if quantity < 1 or quantity > 50:
        raise HTTPException(422, "Quantity must be between 1 and 50")
    dish = DISH_BY_ID.get(dish_id)
    if not dish:
        raise HTTPException(404, "Dish not found")
    restaurant = RESTAURANT_BY_ID[dish["restaurant_id"]]
    if restaurant["city"].casefold() != str(user.get("city", "")).casefold():
        raise HTTPException(422, "Dish is not available in the user's city")
    if not restaurant_accepting_orders(restaurant):
        raise HTTPException(409, f"{restaurant['name']} is closed and cannot take orders")
    request_exclusions = normalize_request_allergens(extra_allergens)
    stricter_diet = normalize_request_diet(user, diet_constraint)
    with db(immediate=True) as con:
        items, constraints, existing_diet = _read_cart(con, user["id"])
        combined_constraints = sorted(set(constraints) | set(request_exclusions))
        candidates = [x for x in (existing_diet, stricter_diet) if x]
        combined_diet = min(candidates, key=lambda x: DIET_STRICTNESS[x], default=None)
        effective_profile, combined_exclusions, _ = _profile_with_cart_constraints(user, combined_constraints, combined_diet)
        _guard_dish(dish, effective_profile, combined_exclusions)
        found = False
        for item in items:
            if item["dish_id"] == dish_id:
                item["quantity"] += quantity
                found = True
                break
        if not found:
            items.append({"dish_id": dish_id, "quantity": quantity})
        if sum(int(x["quantity"]) for x in items) > 50:
            raise HTTPException(422, "Cart item quantity limit is 50")
        # Revalidate the entire cart before committing this mutation.
        for item in items:
            existing = DISH_BY_ID.get(item["dish_id"])
            if existing is None:
                raise HTTPException(409, "Cart contains an unknown catalogue item")
            existing_restaurant = RESTAURANT_BY_ID[existing["restaurant_id"]]
            if existing_restaurant["city"].casefold() != str(user.get("city", "")).casefold():
                raise HTTPException(409, "Cart contains an item outside your current delivery city")
            _guard_dish(existing, effective_profile, combined_exclusions)
            if not restaurant_accepting_orders(existing_restaurant):
                raise HTTPException(409, f"{existing_restaurant['name']} is closed and cannot take orders")
        _write_cart(con, user["id"], items, combined_constraints, combined_diet)
        con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user["id"],))
        return _cart_summary(user, items, combined_constraints, combined_diet)


def cart_view(user: dict[str, Any]) -> dict[str, Any]:
    with db() as con:
        items, constraints, diet_constraint = _read_cart(con, user["id"])
    return _cart_summary(user, items, constraints, diet_constraint)


def clear_cart(user_id: str) -> None:
    with db(immediate=True) as con:
        _write_cart(con, user_id, [], [], None)
        con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user_id,))
        con.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0", (user_id,))


def replace_cart(
    user: dict[str, Any],
    items: list[dict[str, Any]],
    extra_allergens: list[str] | None = None,
    diet_constraint: str | None = None,
) -> dict[str, Any]:
    """Atomically replace cart lines after rechecking every safety and city rule.

    This is an internal agent operation for edits such as quantity changes and
    dish swaps. It is intentionally not exposed as an MCP tool: external clients
    continue to use the stable add_to_cart contract.
    """
    request_exclusions = normalize_request_allergens(extra_allergens)
    stricter_diet = normalize_request_diet(user, diet_constraint)
    normalized_items: dict[str, int] = {}
    for line in items:
        dish_id = str(line.get("dish_id", ""))
        quantity = int(line.get("quantity", 0))
        if not dish_id or quantity < 1 or quantity > 50:
            raise HTTPException(422, "Each cart line needs a dish_id and quantity between 1 and 50")
        normalized_items[dish_id] = normalized_items.get(dish_id, 0) + quantity
    if sum(normalized_items.values()) > 50:
        raise HTTPException(422, "Cart item quantity limit is 50")

    effective_profile, combined_exclusions, request_diet = _profile_with_cart_constraints(
        user, request_exclusions, stricter_diet
    )
    validated_items = [{"dish_id": dish_id, "quantity": quantity} for dish_id, quantity in normalized_items.items()]
    for line in validated_items:
        dish = DISH_BY_ID.get(line["dish_id"])
        if not dish:
            raise HTTPException(404, f"Dish not found: {line['dish_id']}")
        restaurant = RESTAURANT_BY_ID[dish["restaurant_id"]]
        if restaurant["city"].casefold() != str(user.get("city", "")).casefold():
            raise HTTPException(422, "Dish is not available in the user's city")
        if not restaurant_accepting_orders(restaurant):
            raise HTTPException(409, f"{restaurant['name']} is closed and cannot take orders")
        _guard_dish(dish, effective_profile, combined_exclusions)

    with db(immediate=True) as con:
        _write_cart(con, user["id"], validated_items, combined_exclusions, request_diet)
        con.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0", (user["id"],))
        con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user["id"],))
    return cart_view(user)


def _cart_hash(
    items: list[dict[str, Any]], constraints: list[str] | None = None, diet_constraint: str | None = None
) -> str:
    payload = json.dumps({
        "items": sorted(items, key=lambda x: x["dish_id"]),
        "constraints": sorted(set(constraints or [])),
        "diet_constraint": diet_constraint,
    }, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def preview_order(user: dict[str, Any], acknowledge_large_order: bool = False) -> dict[str, Any]:
    """Atomically snapshot the cart and issue a short-lived, user-bound confirmation."""
    now = time.time()
    with db(immediate=True) as con:
        raw_items, constraints, diet_constraint = _read_cart(con, user["id"])
        cart = _cart_summary(user, raw_items, constraints, diet_constraint)
        if not cart["items"]:
            raise HTTPException(409, "Cart is empty")
        cart_digest = _cart_hash(raw_items, constraints, diet_constraint)
        if cart["total"] > LARGE_ORDER_THRESHOLD:
            prompt = con.execute(
                "SELECT cart_hash,expires_at FROM budget_prompts WHERE user_id=?", (user["id"],)
            ).fetchone()
            prompted_for_this_cart = bool(
                prompt and prompt["cart_hash"] == cart_digest and float(prompt["expires_at"]) >= now
            )
            if not prompted_for_this_cart:
                con.execute(
                    "INSERT INTO budget_prompts(user_id,cart_hash,expires_at) VALUES(?,?,?) "
                    "ON CONFLICT(user_id) DO UPDATE SET cart_hash=excluded.cart_hash,expires_at=excluded.expires_at",
                    (user["id"], cart_digest, now + CONFIRMATION_TTL_SECONDS),
                )
            if not (acknowledge_large_order and prompted_for_this_cart):
                return {
                    "ok": False, "requires_budget_confirmation": True,
                    "message": f"Your order totals ₹{cart['total']:.2f}, above ₹2,000. Do you want to continue?",
                    "cart": cart,
                }
            con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user["id"],))
        else:
            con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user["id"],))

        confirmation_id = uuid.uuid4().hex + uuid.uuid4().hex[:8]
        con.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0", (user["id"],))
        con.execute(
            "INSERT INTO confirmations(id,user_id,cart_hash,total,expires_at,used) VALUES(?,?,?,?,?,0)",
            (confirmation_id, user["id"], cart_digest, cart["total"], now + CONFIRMATION_TTL_SECONDS),
        )
        return {
            "ok": True, "confirmation_id": confirmation_id,
            "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
            "requires_explicit_yes": True, "cart": cart,
            "message": "Review this cart and reply yes to place the order.",
        }


def _advance(order: dict[str, Any]) -> dict[str, Any]:
    if order["status"] == "CANCELLED":
        return order
    elapsed = time.time() - float(order["created_at"])
    index = max(i for i, second in enumerate(STEP_SECONDS) if elapsed >= second)
    status = ORDER_STATES[index]
    if status != order["status"]:
        with db(immediate=True) as con:
            con.execute(
                "UPDATE orders SET status=?,updated_at=? WHERE id=? AND status NOT IN ('CANCELLED','DELIVERED')",
                (status, time.time(), order["id"]),
            )
            row = con.execute("SELECT status,updated_at FROM orders WHERE id=?", (order["id"],)).fetchone()
            if row:
                order["status"], order["updated_at"] = row["status"], row["updated_at"]
    return order


def place_order(user: dict[str, Any], confirmation_id: str) -> dict[str, Any]:
    """Consume a confirmation and create an order in one serialized transaction."""
    now = time.time()
    with db(immediate=True) as con:
        confirmation = con.execute(
            "SELECT * FROM confirmations WHERE id=? AND user_id=?", (confirmation_id, user["id"])
        ).fetchone()
        if not confirmation or confirmation["used"] or float(confirmation["expires_at"]) < now:
            raise HTTPException(409, "A valid, unexpired confirmation id from preview_order is required")
        raw_items, constraints, diet_constraint = _read_cart(con, user["id"])
        cart = _cart_summary(user, raw_items, constraints, diet_constraint)
        if not raw_items or _cart_hash(raw_items, constraints, diet_constraint) != confirmation["cart_hash"] or abs(cart["total"] - float(confirmation["total"])) > 0.001:
            raise HTTPException(409, "Cart changed after preview. Preview the order again.")
        changed = con.execute(
            "UPDATE confirmations SET used=1 WHERE id=? AND user_id=? AND used=0 AND expires_at>=?",
            (confirmation_id, user["id"], now),
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "This confirmation has already been used or has expired")
        order_id = "TWG-" + uuid.uuid4().hex[:10].upper()
        order_items = cart["items"]
        con.execute(
            "INSERT INTO orders(id,user_id,items_json,subtotal,delivery_fee,total,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (order_id, user["id"], json_dump(order_items), cart["subtotal"], cart["delivery_fee"], cart["total"], "PLACED", now, now),
        )
        _write_cart(con, user["id"], [], [], None)
        con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user["id"],))
    return {
        "order_id": order_id, "status": "PLACED", "items": order_items,
        "total": cart["total"], "currency": "INR", "created_at": now,
    }


def track_order(user: dict[str, Any], order_id: str) -> dict[str, Any]:
    with db() as con:
        row = con.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not row:
        raise HTTPException(404, "Order not found for this user")
    order = dict(row)
    order["items"] = json_load(order.pop("items_json"), [])
    order = _advance(order)
    return {
        k: order[k] for k in (
            "id", "items", "subtotal", "delivery_fee", "total", "status", "created_at", "updated_at", "cancelled_reason"
        ) if k in order
    }


def cancel_order(user: dict[str, Any], order_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
    current = track_order(user, order_id)
    if current["status"] in {"DELIVERED", "CANCELLED"}:
        raise HTTPException(409, f"Cannot cancel an order in {current['status']} state")
    with db(immediate=True) as con:
        changed = con.execute(
            "UPDATE orders SET status='CANCELLED',cancelled_reason=?,updated_at=? "
            "WHERE id=? AND user_id=? AND status NOT IN ('DELIVERED','CANCELLED')",
            (str(reason)[:250], time.time(), order_id, user["id"]),
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "Order was already delivered or cancelled")
    return track_order(user, order_id)


def order_history(user: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    """Return recent completed/active orders for private preference memory."""
    limit = max(1, min(int(limit), 100))
    with db() as con:
        rows = con.execute(
            "SELECT id,items_json,total,status,created_at FROM orders WHERE user_id=? "
            "ORDER BY created_at DESC LIMIT ?", (user["id"], limit)
        ).fetchall()
    return [
        {
            "id": row["id"], "items": json_load(row["items_json"], []),
            "total": float(row["total"]), "status": row["status"], "created_at": float(row["created_at"]),
        }
        for row in rows
    ]
