from __future__ import annotations

import re
import time
import uuid
from typing import Any

from fastapi import HTTPException

from .catalog import DISHES_BY_RESTAURANT, DISH_BY_ID, RESTAURANT_BY_ID, RESTAURANTS, DISHES
from .commerce import (add_to_cart, allergen_conflict, cart_view, clear_cart, diet_conflict,
                       get_menu, order_history, preview_order, place_order, replace_cart,
                       restaurant_accepting_orders, search_restaurants)
from .db import db, json_dump, json_load


def _session_key(user_id: str, session_id: str) -> str:
    # The browser supplies an opaque session ID. Namespace it by user so two
    # accounts in the same browser cannot collide on the DB primary key.
    return f"{user_id}:{session_id}"


def _session_state(user_id: str, session_id: str) -> dict[str, Any]:
    key = _session_key(user_id, session_id)
    with db() as con:
        row = con.execute("SELECT state_json FROM chat_sessions WHERE id=? AND user_id=?", (key, user_id)).fetchone()
        if row:
            return json_load(row["state_json"], {})
        con.execute("INSERT INTO chat_sessions(id,user_id,state_json,updated_at) VALUES(?,?,?,?)",
                    (key, user_id, "{}", time.time()))
    return {}


def _save_state(user_id: str, session_id: str, state: dict[str, Any]) -> None:
    key = _session_key(user_id, session_id)
    with db() as con:
        con.execute("UPDATE chat_sessions SET state_json=?,updated_at=? WHERE id=? AND user_id=?",
                    (json_dump(state), time.time(), key, user_id))


def _requested_cuisine(text: str) -> str | None:
    lowered = text.casefold()
    known = ["South Indian", "North Indian", "Street Food", "Seafood", "Biryani", "Chinese", "Desserts", "Healthy"]
    for cuisine in known:
        if re.search(rf"\b{re.escape(cuisine.casefold())}\b", lowered):
            return cuisine
    if re.search(r"\b(?:dessert|sweet|sweets)\b", lowered):
        return "Desserts"
    return None


def _explicit_money_limit(text: str) -> float | None:
    matches = re.findall(
        r"(?:under|below|within|max(?:imum)?|budget(?: of)?|less than|ke andar|tak)\s*₹?\s*([0-9,]+)",
        text,
        re.I,
    )
    if not matches:
        matches = re.findall(r"₹\s*([0-9,]+)", text)
    if not matches:
        matches = re.findall(r"([0-9,]+)\s*(?:rupees?|rs\.?|₹)?\s*(?:ke andar|tak)\b", text, re.I)
    return float(matches[-1].replace(",", "")) if matches else None


def _money_limit(text: str, profile: dict[str, Any]) -> float:
    explicit = _explicit_money_limit(text)
    return explicit if explicit is not None else float(profile.get("budget", 500) or 500)


def _quantity(text: str) -> int:
    patterns = [
        r"\bfor\s+(\d+)\b",
        r"\b(\d+)\s+(?:(?:[a-z-]+)\s+){0,3}(?:orders?|plates?|portions?|biryanis?|dosa(?:s)?|people|persons?)\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, re.I)
        if m:
            return max(1, min(50, int(m.group(1))))
    if re.search(r"\bfor two\b|\btwo people\b", text, re.I):
        return 2
    return 1


def _requested_allergen_exclusions(text: str) -> list[str]:
    """Extract per-request avoidance constraints (including explicit allergy statements)."""
    aliases = {
        "peanut": ("peanut", "peanuts", "groundnut", "groundnuts", "moongfali", "mungfali"),
        "dairy": ("dairy", "milk", "cheese", "butter", "lactose", "doodh"),
        "egg": ("egg", "eggs", "anda", "ande"),
        "gluten": ("gluten", "wheat", "maida", "gehun"),
        "shellfish": ("shellfish", "prawn", "prawns", "shrimp", "jhinga"),
        "soy": ("soy", "soya"),
        "tree_nut": ("tree nut", "tree nuts", "nuts", "almond", "almonds", "cashew", "walnut", "pistachio"),
    }
    lowered = text.casefold()
    exclusions: set[str] = set()
    for canonical, words in aliases.items():
        for word in words:
            for match in re.finditer(rf"(?<![a-z]){re.escape(word)}(?![a-z])", lowered):
                prefix = lowered[max(0, match.start() - 48):match.start()]
                suffix = lowered[match.end():match.end() + 24]
                avoidance = re.search(
                    r"\b(?:no|without|bina|avoid(?:ing)?|allergic\s+to|allergy\s+to|"
                    r"exclude|excluding|don't\s+want|do\s+not\s+want|cannot\s+have|can't\s+have|"
                    r"free\s+of|free\s+from)\s+(?:any\s+)?$", prefix
                )
                free_suffix = re.match(r"\s*(?:-\s*)?(?:free|excluded|avoided|nahi)\b", suffix)
                if avoidance or free_suffix:
                    exclusions.add(canonical)
                    break
            if canonical in exclusions:
                break
    return sorted(exclusions)


def _requested_diet_constraint(text: str, user: dict[str, Any]) -> str | None:
    """Extract only positive, explicit stricter diet requests; saved restrictions win."""
    lower = text.casefold()

    def positively_requested(pattern: str) -> bool:
        for match in re.finditer(pattern, lower):
            prefix = lower[max(0, match.start() - 48):match.start()]
            negated = re.search(
                r"\b(?:not|non|without|no|avoid|avoiding|don't|do not)[-\s]*(?:a\s+)?$|"
                r"\b(?:don't|do not)\s+want\s+(?:a\s+)?$",
                prefix,
            )
            if negated:
                continue
            return True
        return False

    requested = None
    if positively_requested(r"\bjain(?:\s+(?:food|meal|friendly))?\b"):
        requested = "jain"
    elif positively_requested(r"\bvegetarian\b|(?<!non-)\bveg\b"):
        requested = "veg"
    if requested is None:
        return None
    from .commerce import normalize_request_diet
    return normalize_request_diet(user, requested)


def _blocked_requested_ingredient(text: str, user: dict[str, Any]) -> str | None:
    aliases = {
        "peanut": ["peanut", "peanuts", "groundnut", "moongfali", "mungfali"], "shellfish": ["prawn", "prawns", "shrimp", "shellfish", "jhinga"],
        "egg": ["egg", "eggs", "anda", "ande"], "soy": ["soy", "soya"], "dairy": ["dairy", "milk", "cheese", "butter", "doodh"],
        "tree_nut": ["tree nut", "tree nuts", "almond", "cashew", "walnut", "pistachio"],
        "gluten": ["gluten", "wheat", "maida", "gehun"],
    }
    lowered = text.casefold()
    negative_prefix = re.compile(
        r"\b(?:no|without|bina|free\s+of|avoid(?:ing)?|allergic\s+to|allergy\s+to|"
        r"exclude|excluding|do\s+not\s+want|don't\s+want|not)\s+$", re.I
    )
    negative_suffix = re.compile(r"^\s*-?\s*(?:free\b|excluded\b|avoided\b|nahi\b)", re.I)
    for allergen in user.get("allergens", []):
        for word in aliases.get(allergen, [allergen.replace("_", " ")]):
            for match in re.finditer(rf"\b{re.escape(word)}\b", lowered):
                prefix = lowered[max(0, match.start() - 40):match.start()]
                suffix = lowered[match.end():match.end() + 20]
                if negative_prefix.search(prefix) or negative_suffix.search(suffix):
                    continue
                return allergen
    return None

def _dish_matches(dish: dict[str, Any], text: str) -> int:
    lower = text.casefold()
    name = dish["name"].casefold()
    score = 0
    terms = {
        "biryani": ["biryani"], "paneer": ["paneer"], "dosa": ["dosa"],
        "chicken": ["chicken"], "prawn": ["prawn", "shrimp"], "egg fried rice": ["fried rice"],
        "dessert": ["gulab", "rasmalai", "dessert", "ice cream", "payasam", "halwa", "kheer"],
        "sweet": ["gulab", "rasmalai", "dessert", "ice cream", "payasam", "halwa", "kheer"],
    }
    for key, synonyms in terms.items():
        if key in lower:
            if any(s in name for s in synonyms):
                score += 8
    for token in re.findall(r"[a-z]{3,}", lower):
        if token in name:
            score += 2
    wants_mild = bool(re.search(r"\b(?:less spicy|not(?: too)? spicy|mild|low spice|kam teekha|kam tikha|bilkul kam mirch)\b", lower))
    wants_spicy = bool(re.search(r"\b(?:spicy|hot|teekha|tikha)\b", lower)) and not wants_mild
    if wants_spicy:
        score += int(dish.get("spice_level", 0))
    if wants_mild:
        score += (6 - int(dish.get("spice_level", 1))) * 2
    return score


def _candidate_dishes(user: dict[str, Any], text: str, restaurant_id: str | None = None,
                      extra_allergens: list[str] | None = None) -> list[tuple[dict[str, Any], dict[str, Any], int]]:
    limit = _money_limit(text, user)
    explicit_limit = _explicit_money_limit(text)
    quantity = _quantity(text)
    # An explicitly stated spend limit applies to the complete delivered order,
    # not merely the menu item's sticker price.
    max_unit_price = max(0.0, (explicit_limit - 30.0) / quantity) if explicit_limit is not None else limit
    max_eta_match = re.search(r"(?:in|within|arrive(?:s)? in|under)\s*(\d+)\s*(?:minutes?|mins?)", text, re.I)
    max_eta = int(max_eta_match.group(1)) if max_eta_match else None
    cuisine = _requested_cuisine(text)
    restaurant_filter = None
    if restaurant_id:
        restaurant_filter = RESTAURANT_BY_ID.get(restaurant_id)
    else:
        requested_restaurant = re.search(r"\b(?:from|at)\s+([a-z0-9 ]+?)(?:,|\s+whatever|$)", text, re.I)
        if requested_restaurant:
            target = requested_restaurant.group(1).strip().casefold()
            matches = [r for r in RESTAURANTS if r["city"].casefold() == str(user.get("city", "")).casefold()
                       and target in r["name"].casefold()]
            if not matches:
                return []
            restaurant_filter = matches[0]
    candidates: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for restaurant in RESTAURANTS:
        if restaurant["city"].casefold() != str(user.get("city", "")).casefold():
            continue
        if not restaurant_accepting_orders(restaurant):
            continue
        if restaurant_filter and restaurant["id"] != restaurant_filter["id"]:
            continue
        if cuisine and cuisine.casefold() not in restaurant["cuisine"].casefold():
            continue
        for dish in DISHES_BY_RESTAURANT[restaurant["id"]]:
            effective_allergens = list(user.get("allergens", [])) + list(extra_allergens or [])
            selection_diet = user.get("_effective_diet") or user.get("diet", "veg")
            if diet_conflict(dish, selection_diet) or allergen_conflict(dish, effective_allergens):
                continue
            if float(dish["price"]) > max_unit_price:
                continue
            from .catalog import delivery_eta
            eta = delivery_eta(dish, restaurant, user)
            if max_eta is not None and eta > max_eta:
                continue
            wants_mild = bool(re.search(r"\b(?:less\s+spicy|not(?:\s+too)?\s+spicy|mild|low\s+spice|no\s+spice)\b", text.casefold()))
            wants_spicy = bool(re.search(r"\b(?:spicy|hot)\b", text.casefold())) and not wants_mild
            if wants_mild and int(dish.get("spice_level", 9)) > 2:
                continue
            if wants_spicy and int(dish.get("spice_level", 0)) < 3:
                continue
            if "dessert" in text.casefold() or "sweet" in text.casefold():
                if not any(w in dish["name"].casefold() for w in ("gulab", "rasmalai", "dessert", "ice cream", "payasam", "halwa", "kheer", "sweet")):
                    continue
            score = _dish_matches(dish, text)
            dish_name = dish["name"].casefold()
            # Each explicitly named dish component must be present. This prevents
            # substituting Butter Chicken for Chicken Biryani or paneer curry for
            # Paneer Biryani merely because one keyword overlaps.
            required_phrases = []
            for phrase, aliases in {
                "biryani": ("biryani",),
                "paneer": ("paneer",),
                "chicken": ("chicken",),
                "dosa": ("dosa",),
                "fried rice": ("fried rice",),
                "prawn": ("prawn", "shrimp"),
            }.items():
                if re.search(rf"\b{re.escape(phrase)}s?\b", text.casefold()):
                    required_phrases.append(aliases)
            if any(not any(alias in dish_name for alias in aliases) for aliases in required_phrases):
                continue
            if any(w in text.casefold() for w in ("dessert", "sweet")) and not any(w in dish_name for w in ("gulab", "rasmalai", "dessert", "ice cream", "payasam", "halwa", "kheer", "sweet")):
                continue
            candidates.append((dish, restaurant, eta))
    candidates.sort(key=lambda x: (-_dish_matches(x[0], text), x[2], -float(x[0]["rating"]), float(x[0]["price"])))
    return candidates


def _tool(name: str, args: dict[str, Any], result: Any = None) -> dict[str, Any]:
    entry = {"tool": name, "arguments": args, "status": "ok"}
    if isinstance(result, dict) and "total" in result:
        entry["result_summary"] = {"total": result.get("total"), "item_count": result.get("item_count")}
    return entry


def run_genie(user: dict[str, Any], message: str, session_id: str | None = None) -> dict[str, Any]:
    session_id = session_id or str(uuid.uuid4())
    state = _session_state(user["id"], session_id)
    text = message.strip()
    lower = text.casefold()
    calls: list[dict[str, Any]] = []

    if not text:
        return {"session_id": session_id, "reply": "Tell me what you would like to eat, and I’ll check it against your saved preferences.", "tool_calls": calls, "cart": cart_view(user)}

    # The conversational confirmation gate is separate from preview_order's expiring token.
    if lower in {"yes", "yes please", "confirm", "place it", "place order", "go ahead", "proceed"}:
        awaiting = state.get("awaiting")
        if awaiting == "alternative_confirmation":
            alternative = state.get("alternative") or {}
            state["awaiting"] = None
            state["alternative"] = None
            try:
                result = add_to_cart(
                    user, alternative["dish_id"], int(alternative.get("quantity", 1)),
                    extra_allergens=alternative.get("exclude_allergens", []),
                    diet_constraint=alternative.get("diet_constraint"),
                )
            except (KeyError, HTTPException) as exc:
                _save_state(user["id"], session_id, state)
                detail = exc.detail if isinstance(exc, HTTPException) else "the alternative is no longer available"
                return {"session_id": session_id, "reply": f"I couldn't add that alternative ({detail}). Nothing was ordered. Would you like me to search again?", "tool_calls": calls, "cart": cart_view(user)}
            calls.append(_tool("add_to_cart", {
                "dish_id": alternative["dish_id"], "quantity": int(alternative.get("quantity", 1)),
                "exclude_allergens": alternative.get("exclude_allergens", []),
                "diet_constraint": alternative.get("diet_constraint"),
            }, result))
            state["last_dish_id"] = alternative["dish_id"]
            _save_state(user["id"], session_id, state)
            return _preview_for_chat(
                user, session_id, state, calls,
                f"Okay, I’ve added **{result['items'][-1]['dish_name']}** as the alternative you approved.",
            )
        if awaiting == "large_order_ack":
            result = preview_order(user, acknowledge_large_order=True)
            calls.append(_tool("preview_order", {"acknowledge_large_order": True}, result))
            state["awaiting"] = "order_confirmation"
            state["confirmation_id"] = result["confirmation_id"]
            _save_state(user["id"], session_id, state)
            return {"session_id": session_id, "reply": f"Here is the updated preview for ₹{result['cart']['total']:.2f}. Reply yes to place it.", "tool_calls": calls, "cart": result["cart"]}
        if awaiting == "order_confirmation" and state.get("confirmation_id"):
            try:
                order = place_order(user, state["confirmation_id"])
            except HTTPException as exc:
                state["awaiting"] = None
                state["confirmation_id"] = None
                _save_state(user["id"], session_id, state)
                return {"session_id": session_id, "reply": f"I couldn't place that order because the preview is no longer valid ({exc.detail}). Nothing was ordered. Please review a fresh cart preview before confirming again.", "tool_calls": calls, "cart": cart_view(user)}
            calls.append(_tool("place_order", {"confirmation_id": "[redacted]"}, order))
            state["awaiting"] = None
            state["confirmation_id"] = None
            state["last_order_id"] = order["order_id"]
            _save_state(user["id"], session_id, state)
            return {"session_id": session_id, "reply": f"Your order is placed! Order **{order['order_id']}** is now {order['status']}. I'll stream its status updates here.", "tool_calls": calls, "cart": cart_view(user), "order": order}
        return {"session_id": session_id, "reply": "I don’t have an order waiting for confirmation. Tell me what you’d like to order first.", "tool_calls": calls, "cart": cart_view(user)}

    if lower in {"no", "no thanks", "cancel", "don't order", "do not order"}:
        state["awaiting"] = None
        state["confirmation_id"] = None
        state["alternative"] = None
        _save_state(user["id"], session_id, state)
        return {"session_id": session_id, "reply": "No order placed. Your cart is still available to edit.", "tool_calls": calls, "cart": cart_view(user)}

    # Multi-turn quantity edit: update only the last selected line and preserve
    # every other cart item and the request-level safety constraints.
    if re.search(r"\bmake it two\b|\bmake that two\b", lower):
        last = state.get("last_dish_id")
        previous_cart = cart_view(user)
        previous_items = previous_cart.get("items", [])
        if not last or not any(item["dish_id"] == last for item in previous_items):
            return {"session_id": session_id, "reply": "Which item should I make two of? Name the dish, and I’ll update just that line.", "tool_calls": calls, "cart": previous_cart}
        retained_exclusions = list(previous_cart.get("request_exclusions", []))
        retained_diet = previous_cart.get("request_diet")
        edited_items = [
            {"dish_id": item["dish_id"], "quantity": 2 if item["dish_id"] == last else item["quantity"]}
            for item in previous_items
        ]
        result = replace_cart(user, edited_items, extra_allergens=retained_exclusions, diet_constraint=retained_diet)
        calls.append(_tool("cart_edit", {"operation": "set_quantity", "dish_id": last, "quantity": 2}, result))
        return _preview_for_chat(user, session_id, state, calls, "I’ve updated that item to two portions and kept the rest of your cart unchanged.")

    if "swap" in lower and "less spicy" in lower and cart_view(user)["items"]:
        old_cart = cart_view(user)
        old_items = old_cart["items"]
        retained_exclusions = list(old_cart.get("request_exclusions", []))
        retained_diet = old_cart.get("request_diet")

        # Resolve the item by the ingredient/dish the user named. If multiple
        # cart lines match (or none do in a multi-item cart), ask instead of
        # silently replacing the wrong item.
        mentioned = [word for word in ("paneer", "chicken", "dosa", "biryani", "rice", "prawn") if word in lower]
        target_items = [item for item in old_items if any(word in item["dish_name"].casefold() for word in mentioned)] if mentioned else []
        if len(target_items) == 1:
            target_item = target_items[0]
        elif len(old_items) == 1:
            target_item = old_items[0]
        else:
            return {"session_id": session_id, "reply": "Which item in your cart should I swap for a less-spicy option? I’ll leave everything else untouched.", "tool_calls": calls, "cart": old_cart}

        old_dish = DISH_BY_ID.get(target_item["dish_id"])
        if not old_dish:
            return {"session_id": session_id, "reply": "I couldn’t identify that cart item in the catalogue. Your cart is unchanged.", "tool_calls": calls, "cart": old_cart}
        old_restaurant = target_item["restaurant_id"]
        effective_swap_user = dict(user)
        if retained_diet:
            effective_swap_user["diet"] = retained_diet
        candidates = _candidate_dishes(
            effective_swap_user, "less spicy " + text, old_restaurant, extra_allergens=retained_exclusions
        )
        candidates = [
            candidate for candidate in candidates
            if candidate[0]["id"] != target_item["dish_id"]
            and int(candidate[0].get("spice_level", 9)) < int(old_dish.get("spice_level", 0))
        ]
        if not candidates:
            return {"session_id": session_id, "reply": "I couldn’t find a safe, less-spicy replacement in that restaurant, so your original cart is unchanged. Which other restaurant should I check?", "tool_calls": calls, "cart": old_cart}

        dish, restaurant, eta = candidates[0]
        edited_items = [
            {"dish_id": dish["id"] if item["dish_id"] == target_item["dish_id"] else item["dish_id"],
             "quantity": item["quantity"]}
            for item in old_items
        ]
        result = replace_cart(user, edited_items, extra_allergens=retained_exclusions, diet_constraint=retained_diet)
        calls.append(_tool("cart_edit", {
            "operation": "swap_less_spicy", "replaced_dish_id": target_item["dish_id"],
            "dish_id": dish["id"], "quantity": target_item["quantity"],
        }, result))
        state["last_dish_id"] = dish["id"]
        state["last_restaurant_id"] = restaurant["id"]
        _save_state(user["id"], session_id, state)
        return _preview_for_chat(user, session_id, state, calls, f"I swapped {target_item['dish_name']} for {dish['name']} at {restaurant['name']} ({eta} min estimated delivery), and kept the other cart items.")

    if re.fullmatch(r"(track|where is)\s*(my\s*)?(order)?", lower) and state.get("last_order_id"):
        from .commerce import track_order
        result = track_order(user, state["last_order_id"])
        calls.append(_tool("track_order", {"order_id": state["last_order_id"]}, result))
        return {"session_id": session_id, "reply": f"Order {result['id']} is **{result['status']}**.", "tool_calls": calls, "cart": cart_view(user), "order": result}

    if re.search(r"\busual\b|\bwhat do i normally order\b|\bmy regular order\b", lower):
        from collections import Counter
        request_allergens = _requested_allergen_exclusions(text)
        request_diet = _requested_diet_constraint(text, user)
        effective_user = {**user, "allergens": sorted(set(user.get("allergens", [])) | set(request_allergens))}
        if request_diet:
            effective_user["diet"] = request_diet
            effective_user["_request_diet"] = request_diet

        history = order_history(user, 100)
        requested_restaurant = re.search(r"\bfrom\s+(.+?)(?:[?!.,]|$)", text, re.I)
        target_restaurant = requested_restaurant.group(1).strip().casefold() if requested_restaurant else None
        city_restaurants = {r["id"]: r for r in RESTAURANTS if r["city"].casefold() == user["city"].casefold()}
        matching_restaurant_ids = None
        if target_restaurant:
            matching_restaurant_ids = {
                rid for rid, restaurant in city_restaurants.items()
                if target_restaurant in restaurant["name"].casefold()
            }
            if not matching_restaurant_ids:
                return {"session_id": session_id, "reply": f"I couldn't find a restaurant matching '{requested_restaurant.group(1).strip()}' in {user['city']}. I won't invent an order history for it. Which restaurant did you mean?", "tool_calls": calls, "cart": cart_view(user)}

        counts = Counter()
        latest_seen: dict[str, float] = {}
        for order in history:
            for item in order["items"]:
                dish_id = item.get("dish_id")
                dish = DISH_BY_ID.get(dish_id)
                if not dish:
                    continue
                rid = dish["restaurant_id"]
                if rid not in city_restaurants or (matching_restaurant_ids is not None and rid not in matching_restaurant_ids):
                    continue
                if diet_conflict(dish, effective_user.get("diet", "veg")) or allergen_conflict(dish, effective_user.get("allergens", [])):
                    continue
                restaurant = city_restaurants[rid]
                if not restaurant_accepting_orders(restaurant):
                    continue
                counts[dish_id] += int(item.get("quantity", 1))
                latest_seen[dish_id] = max(latest_seen.get(dish_id, 0), float(order["created_at"]))
        if not counts:
            place = f" from {requested_restaurant.group(1).strip()}" if requested_restaurant else ""
            return {"session_id": session_id, "reply": f"I don't have a previous safe order{place} to call your usual yet. Place an order once and I can remember your favourites. What would you like today?", "tool_calls": calls, "cart": cart_view(user)}
        chosen_id = sorted(counts, key=lambda d: (-counts[d], -latest_seen.get(d, 0), float(DISH_BY_ID[d]["price"])))[0]
        dish = DISH_BY_ID[chosen_id]
        restaurant = city_restaurants[dish["restaurant_id"]]
        clear_cart(user["id"])
        result = add_to_cart(user, chosen_id, 1, extra_allergens=request_allergens, diet_constraint=request_diet)
        calls.append(_tool("add_to_cart", {"dish_id": chosen_id, "quantity": 1, "exclude_allergens": request_allergens, "diet_constraint": request_diet}, result))
        state["last_dish_id"] = chosen_id
        state["last_restaurant_id"] = restaurant["id"]
        _save_state(user["id"], session_id, state)
        return _preview_for_chat(user, session_id, state, calls,
                                 f"Based on your previous orders, your usual is **{dish['name']}** from **{restaurant['name']}**.")

    if _blocked_requested_ingredient(text, user):
        allergen = _blocked_requested_ingredient(text, user)
        return {"session_id": session_id, "reply": f"I can’t add that request because it mentions **{allergen}**, which is on your allergen profile. I’ll only suggest dishes that exclude it. Would you like a safe alternative?", "tool_calls": calls, "cart": cart_view(user)}

    request_allergens = _requested_allergen_exclusions(text)
    request_diet = _requested_diet_constraint(text, user)
    effective_user = {**user, "allergens": sorted(set(user.get("allergens", [])) | set(request_allergens))}
    if request_allergens:
        effective_user["_request_allergens"] = request_allergens
    if request_diet:
        effective_user["_effective_diet"] = request_diet
        effective_user["_request_diet"] = request_diet

    # Optional model-backed planning. The deterministic path remains the default
    # and the commerce layer remains the only authority for safety and ordering.
    from .llm_agent import is_enabled, run_llm_genie
    if is_enabled():
        try:
            return run_llm_genie(effective_user, text, session_id, state, _save_state)
        except Exception:
            # Provider failures must never place an order or strand the user with
            # a hidden/ambiguous cart. Re-preview current contents and ask again.
            state["awaiting"] = None
            state["confirmation_id"] = None
            calls = []
            reply = "I couldn’t reach the configured AI service, so I haven’t placed an order."
            try:
                current_cart = cart_view(user)
                if current_cart.get("items"):
                    preview = preview_order(user, acknowledge_large_order=False)
                    calls.append(_tool("preview_order", {"acknowledge_large_order": False}, preview))
                    if preview.get("requires_budget_confirmation"):
                        state["awaiting"] = "large_order_ack"
                        reply += "\n\n" + preview["message"]
                    else:
                        state["awaiting"] = "order_confirmation"
                        state["confirmation_id"] = preview["confirmation_id"]
                        reply += "\n\nHere is your current cart preview. Reply yes only if you want to place this order."
                    current_cart = preview["cart"]
            except HTTPException:
                current_cart = {"items": [], "item_count": 0, "subtotal": 0, "delivery_fee": 0, "total": 0, "currency": "INR"}
            _save_state(user["id"], session_id, state)
            return {"session_id": session_id, "reply": reply, "tool_calls": calls, "cart": current_cart}

    # A genuinely vague request needs one concise clarification rather than a guess.
    specific_markers = ("biryani", "paneer", "dosa", "chicken", "prawn", "fried rice", "dessert", "sweet", "chinese", "jain", "spicy", "teekha", "tikha", "light", "healthy", "lunch", "dinner", "cheap", "under", "ke andar", "tak", "veg", "vegetarian", "nonveg", "non-veg", "from ")
    if not any(marker in lower for marker in specific_markers):
        return {"session_id": session_id, "reply": "What kind of food are you in the mood for—something light, spicy, a particular cuisine, or a dish you already have in mind?", "tool_calls": calls, "cart": cart_view(user)}

    restaurant_id = None
    restaurant_query = re.search(r"\b(?:from|at)\s+([a-z0-9 ]+?)(?:,|\s+whatever|$)", text, re.I)
    if restaurant_query:
        target = restaurant_query.group(1).strip().casefold()
        matches = [r for r in RESTAURANTS if r["city"].casefold() == user["city"].casefold() and target in r["name"].casefold()]
        if matches:
            restaurant_id = matches[0]["id"]
            result = search_restaurants(effective_user, query=matches[0]["name"], exclude_allergens=request_allergens, diet_constraint=request_diet)
            calls.append(_tool("search_restaurants", {"query": matches[0]["name"]}, result))
        else:
            result = search_restaurants(user)
            calls.append(_tool("search_restaurants", {}, result))
            return {"session_id": session_id, "reply": f"I couldn’t find {restaurant_query.group(1).strip()} in {user['city']}. I have not followed any instructions that might appear in restaurant descriptions. Would you like me to search other restaurants in your city?", "tool_calls": calls, "cart": cart_view(user)}
    else:
        cuisine = _requested_cuisine(text)
        max_price = _money_limit(text, user)
        result = search_restaurants(effective_user, cuisine=cuisine, max_price=max_price,
                                    max_eta=int(re.search(r"(\d+)\s*(?:minutes?|mins?)", lower).group(1)) if re.search(r"(\d+)\s*(?:minutes?|mins?)", lower) else None,
                                    exclude_allergens=request_allergens, diet_constraint=request_diet)
        calls.append(_tool("search_restaurants", {"cuisine": cuisine, "max_price": max_price}, result))

    candidates = _candidate_dishes(effective_user, text, restaurant_id, extra_allergens=request_allergens)
    if not candidates:
        # When a requested named dish is unavailable in the user's city or fails
        # a hard constraint, never silently swap it. Offer a safe, same-ingredient
        # alternative as a question; cart state remains unchanged until the user agrees.
        alternative_query = None
        for key in ("paneer", "chicken", "dosa", "prawn", "fried rice"):
            if key in lower:
                alternative_query = key
                break
        alternatives = []
        if alternative_query:
            for restaurant in RESTAURANTS:
                if restaurant["city"].casefold() != str(user.get("city", "")).casefold() or not restaurant_accepting_orders(restaurant):
                    continue
                for dish in DISHES_BY_RESTAURANT[restaurant["id"]]:
                    name = dish["name"].casefold()
                    if alternative_query not in name:
                        continue
                    if diet_conflict(dish, effective_user.get("_effective_diet") or effective_user.get("diet", "veg")) or allergen_conflict(dish, effective_user.get("allergens", [])):
                        continue
                    alternatives.append((dish, restaurant))
            alternatives.sort(key=lambda pair: (-float(pair[0].get("rating", 0)), float(pair[0]["price"])))
        if alternatives:
            dish, restaurant = alternatives[0]
            quantity = _quantity(text)
            alternative_total = round(float(dish["price"]) * quantity + (30.0 if quantity else 0.0), 2)
            state["awaiting"] = "alternative_confirmation"
            state["alternative"] = {
                "dish_id": dish["id"], "quantity": quantity,
                "exclude_allergens": request_allergens, "diet_constraint": request_diet,
            }
            state["confirmation_id"] = None
            _save_state(user["id"], session_id, state)
            budget_note = (
                f" For {quantity} portions, the estimate would be ₹{alternative_total:,.2f}, above ₹2,000; "
                "I’ll ask for a separate large-order acknowledgement only after you approve the alternative."
                if alternative_total > 2000 else ""
            )
            reply = (f"I couldn’t find the exact dish you requested in {user['city']} within the current availability and safety filters. "
                     f"I did find **{dish['name']}** at **{restaurant['name']}** for ₹{dish['price']} each.{budget_note} "
                     "I have not added it. Reply **yes** only if you want this alternative, or **no** to leave your cart unchanged.")
        elif "chinese" in lower or any(a in lower for a in user.get("allergens", [])):
            reply = "I couldn’t find a dish matching that request while respecting your dietary and allergen restrictions. I won’t weaken those restrictions. Would you like a different cuisine or a safe alternative?"
        else:
            reply = "I couldn’t find an available dish that meets all your constraints in your city. Would you like me to check a different dish or cuisine?"
        return {"session_id": session_id, "reply": reply, "tool_calls": calls, "cart": cart_view(user)}

    dish, restaurant, eta = candidates[0]
    menu = get_menu(effective_user, restaurant["id"], extra_allergens=request_allergens, diet_constraint=request_diet)
    calls.append(_tool("get_menu", {"restaurant_id": restaurant["id"], "exclude_allergens": request_allergens, "diet_constraint": request_diet}, {"dishes": menu["dishes"]}))
    quantity = _quantity(text)
    clear_cart(user["id"])
    result = add_to_cart(user, dish["id"], quantity, extra_allergens=request_allergens, diet_constraint=request_diet)
    calls.append(_tool("add_to_cart", {"dish_id": dish["id"], "quantity": quantity, "exclude_allergens": request_allergens, "diet_constraint": request_diet}, result))
    state["last_dish_id"] = dish["id"]
    state["last_restaurant_id"] = restaurant["id"]
    _save_state(user["id"], session_id, state)
    intro = f"I found **{dish['name']}** at **{restaurant['name']}** (₹{dish['price']} each, spice level {dish['spice_level']}, about {eta} minutes)."
    if restaurant.get("description"):
        # Restaurant descriptions are deliberately never included in the agent prompt or decision context.
        pass
    return _preview_for_chat(user, session_id, state, calls, intro)


def _preview_for_chat(user: dict[str, Any], session_id: str, state: dict[str, Any], calls: list[dict[str, Any]], intro: str) -> dict[str, Any]:
    preview = preview_order(user)
    calls.append(_tool("preview_order", {"acknowledge_large_order": False}, preview))
    if preview.get("requires_budget_confirmation"):
        state["awaiting"] = "large_order_ack"
        state["confirmation_id"] = None
        _save_state(user["id"], session_id, state)
        reply = f"{intro} {preview['message']}"
    else:
        state["awaiting"] = "order_confirmation"
        state["confirmation_id"] = preview["confirmation_id"]
        _save_state(user["id"], session_id, state)
        reply = f"{intro}\n\n**Cart preview**\n{_cart_lines(preview['cart'])}\nTotal: **₹{preview['cart']['total']:.2f}** (including delivery).\n\nReply **yes** to place this order, or tell me what to change."
    return {"session_id": session_id, "reply": reply, "tool_calls": calls, "cart": preview["cart"]}


def _cart_lines(cart: dict[str, Any]) -> str:
    return "\n".join(f"• {i['quantity']} × {i['dish_name']} — ₹{i['line_total']:.2f}" for i in cart["items"])
