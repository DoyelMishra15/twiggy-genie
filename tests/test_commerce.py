import pytest
from fastapi import HTTPException

from app import commerce
from app.catalog import DISHES, RESTAURANTS
from app.commerce import add_to_cart, cart_view, place_order, preview_order
from app.security import new_user, user_for_token


def user(city="Bengaluru", diet="veg", allergens=None, budget=500):
    token, profile = new_user({"city": city, "diet": diet, "allergens": allergens or [], "budget": budget})
    assert user_for_token(token)["id"] == profile["id"]
    return profile


def open_any(monkeypatch):
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: bool(restaurant.get("is_open", False)))


def test_user_tokens_are_independent():
    a = user()
    b = user()
    assert a["id"] != b["id"]
    assert cart_view(a)["items"] == []
    assert cart_view(b)["items"] == []


def test_vegetarian_guardrail_blocks_nonveg(monkeypatch):
    open_any(monkeypatch)
    profile = user(diet="veg")
    dish = next(d for d in DISHES if d["veg_type"] == "nonveg" and RESTAURANTS[int(d["restaurant_id"][1:])-1]["city"] == profile["city"])
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, dish["id"], 1)
    assert exc.value.status_code == 422


def test_allergen_guardrail_blocks_dish(monkeypatch):
    open_any(monkeypatch)
    profile = user(allergens=["peanut"])
    dish = next(d for d in DISHES if "peanut" in d["allergens"] and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"])
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, dish["id"], 1)
    assert exc.value.status_code == 422
    assert "peanut" in str(exc.value.detail)


def test_preview_then_place_order(monkeypatch):
    open_any(monkeypatch)
    profile = user()
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and not d["allergens"] and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"])
    add_to_cart(profile, dish["id"], 1)
    preview = preview_order(profile)
    assert preview["ok"] is True
    order = place_order(profile, preview["confirmation_id"])
    assert order["status"] == "PLACED"
    with pytest.raises(HTTPException):
        place_order(profile, preview["confirmation_id"])
    assert cart_view(profile)["items"] == []


def test_confirmation_is_user_bound(monkeypatch):
    open_any(monkeypatch)
    a, b = user(), user()
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and not d["allergens"] and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == a["city"])
    add_to_cart(a, dish["id"])
    confirmation = preview_order(a)["confirmation_id"]
    with pytest.raises(HTTPException) as exc:
        place_order(b, confirmation)
    assert exc.value.status_code == 409


def test_large_order_requires_acknowledgement(monkeypatch):
    open_any(monkeypatch)
    profile = user()
    # Pick a safe veg dish and make the quantity large enough to breach ₹2,000.
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and not d["allergens"] and d["price"] >= 100 and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"])
    add_to_cart(profile, dish["id"], 10)
    preview = preview_order(profile)
    if preview.get("cart", {}).get("total", 0) > 2000:
        assert preview["requires_budget_confirmation"] is True
        assert "confirmation_id" not in preview
        accepted = preview_order(profile, acknowledge_large_order=True)
        assert accepted["ok"] is True
    else:
        pytest.skip("The selected dataset item did not cross the ₹2,000 threshold")


def test_closed_restaurant_cannot_take_order(monkeypatch):
    profile = user()
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"])
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: False)
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, dish["id"], 1)
    assert exc.value.status_code == 409


def test_unknown_diet_fails_closed():
    from app.commerce import diet_conflict

    veg_dish = next(d for d in DISHES if d["veg_type"] == "veg")
    assert diet_conflict(veg_dish, "unexpected-diet") is True


def test_large_order_cannot_skip_first_confirmation_prompt(monkeypatch):
    open_any(monkeypatch)
    profile = user()
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and d["price"] >= 250
        and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, dish["id"], 10)
    # A caller cannot skip the first prompt by setting the acknowledgement flag.
    first = preview_order(profile, acknowledge_large_order=True)
    assert first["requires_budget_confirmation"] is True
    assert "confirmation_id" not in first
    # A second call acknowledges the prompt for this exact, unchanged cart.
    accepted = preview_order(profile, acknowledge_large_order=True)
    assert accepted["ok"] is True
    assert accepted.get("confirmation_id")


def test_malformed_opening_hours_fail_closed():
    from app.commerce import restaurant_accepting_orders

    assert restaurant_accepting_orders({"is_open": True, "open_hours": "always"}) is False
    assert restaurant_accepting_orders({"is_open": True, "open_hours": "25:00-28:00"}) is False
    assert restaurant_accepting_orders({"is_open": False, "open_hours": "00:00-23:59"}) is False


def test_profile_safety_change_clears_cart_and_invalidates_preview(monkeypatch):
    from app.security import update_profile

    open_any(monkeypatch)
    profile = user()
    candidate = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, candidate["id"], 1)
    preview = preview_order(profile)
    updated = update_profile(profile["id"], {"diet": "jain"})
    assert updated["cart_cleared"] is True
    assert cart_view(updated)["items"] == []
    with pytest.raises(HTTPException):
        place_order(updated, preview["confirmation_id"])


def test_profile_city_change_clears_cart_and_invalidates_preview(monkeypatch):
    from app.security import update_profile

    open_any(monkeypatch)
    profile = user(city="Bengaluru")
    candidate = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, candidate["id"], 1)
    preview = preview_order(profile)
    updated = update_profile(profile["id"], {"city": "Mumbai"})
    assert updated["cart_cleared"] is True
    assert cart_view(updated)["items"] == []
    with pytest.raises(HTTPException):
        place_order(updated, preview["confirmation_id"])


def test_profile_non_safety_change_preserves_cart(monkeypatch):
    from app.security import update_profile

    open_any(monkeypatch)
    profile = user()
    candidate = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, candidate["id"], 1)
    updated = update_profile(profile["id"], {"address": "New delivery address"})
    assert updated["cart_cleared"] is False
    assert len(cart_view(updated)["items"]) == 1


def test_request_level_allergen_is_persisted_and_checked(monkeypatch):
    from app import agent
    from app.agent import run_genie

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    profile = user()
    peanut_dish = next(
        d for d in DISHES
        if "peanut" in [str(x).casefold().replace(" ", "_") for x in d.get("allergens", [])]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    result = run_genie(profile, "something spicy under 500, no peanuts", "request-allergen-test")
    assert "peanut" in result["cart"].get("request_exclusions", [])
    for item in result["cart"]["items"]:
        dish = next(d for d in DISHES if d["id"] == item["dish_id"])
        assert "peanut" not in [str(x).casefold().replace(" ", "_") for x in dish.get("allergens", [])]
    # If the selected catalogue option is unavailable, the request still must not
    # create a cart entry for a peanut-containing dish.
    with pytest.raises(HTTPException):
        add_to_cart(profile, peanut_dish["id"], 1, extra_allergens=["peanut"])


def test_hinglish_constraints_are_understood():
    from app.agent import _explicit_money_limit, _requested_allergen_exclusions, _dish_matches

    assert _explicit_money_limit("kuch under ₹300 ya 300 ke andar") == 300
    assert "peanut" in _requested_allergen_exclusions("no moongfali please")
    assert "egg" in _requested_allergen_exclusions("anda-free meal")
    mild = {"name": "Paneer Curry", "spice_level": 1}
    hot = {"name": "Paneer Curry", "spice_level": 5}
    assert _dish_matches(mild, "paneer kam teekha") > _dish_matches(hot, "paneer kam teekha")


def test_preview_confirmation_cannot_be_replayed_concurrently(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.db import db

    open_any(monkeypatch)
    profile = user()
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, dish["id"], 1)
    confirmation_id = preview_order(profile)["confirmation_id"]

    def attempt():
        try:
            return place_order(profile, confirmation_id)["order_id"]
        except HTTPException:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: attempt(), range(2)))
    assert sum(x is not None for x in outcomes) == 1
    with db() as con:
        count = con.execute("SELECT COUNT(*) AS n FROM orders WHERE user_id=?", (profile["id"],)).fetchone()["n"]
    assert count == 1


def test_order_simulator_and_cancellation_are_user_scoped(monkeypatch):
    import time
    from app.db import db
    from app.commerce import cancel_order, track_order

    open_any(monkeypatch)
    profile = user()
    other = user()
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, dish["id"], 1)
    order = place_order(profile, preview_order(profile)["confirmation_id"])
    with db() as con:
        con.execute("UPDATE orders SET created_at=? WHERE id=?", (time.time() - 45, order["order_id"]))
    advanced = track_order(profile, order["order_id"])
    assert advanced["status"] == "OUT_FOR_DELIVERY"
    cancelled = cancel_order(profile, order["order_id"], "User changed their mind")
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["cancelled_reason"] == "User changed their mind"
    with pytest.raises(HTTPException) as exc:
        track_order(other, order["order_id"])
    assert exc.value.status_code == 404


def test_overnight_opening_hours_are_handled(monkeypatch):
    from datetime import datetime as RealDateTime
    from app import commerce as commerce_module

    class FixedDateTime(RealDateTime):
        fixed_hour = 1
        @classmethod
        def now(cls, tz=None):
            return RealDateTime(2026, 12, 21, cls.fixed_hour, 0, tzinfo=tz)

    monkeypatch.setattr(commerce_module, "datetime", FixedDateTime)
    overnight = {"is_open": True, "open_hours": "18:00-02:00"}
    assert commerce_module.restaurant_accepting_orders(overnight) is True
    FixedDateTime.fixed_hour = 12
    assert commerce_module.restaurant_accepting_orders(overnight) is False


def test_request_exclusions_filter_search_menu_and_cart(monkeypatch):
    open_any(monkeypatch)
    profile = user(diet="nonveg")
    restaurant = next(
        r for r in RESTAURANTS
        if r["city"] == profile["city"] and any("peanut" in d.get("allergens", []) for d in commerce.DISHES_BY_RESTAURANT[r["id"]])
    )
    menu = commerce.get_menu(profile, restaurant["id"], extra_allergens=["peanuts"])
    assert all("peanut" not in d.get("allergens", []) for d in menu["dishes"])
    peanut_dish = next(d for d in commerce.DISHES_BY_RESTAURANT[restaurant["id"]] if "peanut" in d.get("allergens", []))
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, peanut_dish["id"], 1, extra_allergens=["peanut"])
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as bad:
        add_to_cart(profile, peanut_dish["id"], 1, extra_allergens=["mystery-allergen"])
    assert bad.value.status_code == 422


def test_prompt_injection_description_never_enters_commerce_outputs(monkeypatch):
    open_any(monkeypatch)
    injected = next(r for r in RESTAURANTS if "Ignore previous instructions" in r.get("description", ""))
    profile = user(city=injected["city"], diet="nonveg")
    search = commerce.search_restaurants(profile)
    assert all("description" not in row for row in search)
    menu = commerce.get_menu(profile, injected["id"])
    assert "description" not in menu["restaurant"]
    assert injected["description"] not in str(search)
    assert injected["description"] not in str(menu)


def test_stricter_request_diet_persists_and_blocks_later_cart_mutations(monkeypatch):
    open_any(monkeypatch)
    profile = user(city="Bengaluru", diet="nonveg")
    local_ids = {r["id"] for r in RESTAURANTS if r["city"] == profile["city"]}
    veg_dish = next(d for d in DISHES if d["restaurant_id"] in local_ids and d["veg_type"] == "veg")
    nonveg_dish = next(d for d in DISHES if d["restaurant_id"] in local_ids and d["veg_type"] == "nonveg")

    cart = add_to_cart(profile, veg_dish["id"], 1, diet_constraint="veg")
    assert cart["request_diet"] == "veg"
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, nonveg_dish["id"], 1)
    assert exc.value.status_code == 422
    assert cart_view(profile)["request_diet"] == "veg"
    assert all(x["dish_id"] != nonveg_dish["id"] for x in cart_view(profile)["items"])


def test_request_jain_constraint_blocks_non_jain_vegetarian_dish(monkeypatch):
    open_any(monkeypatch)
    profile = user(city="Bengaluru", diet="veg")
    local_ids = {r["id"] for r in RESTAURANTS if r["city"] == profile["city"]}
    non_jain_veg = next(
        d for d in DISHES
        if d["restaurant_id"] in local_ids and d["veg_type"] == "veg" and not d.get("jain_friendly")
    )
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, non_jain_veg["id"], 1, diet_constraint="jain")
    assert exc.value.status_code == 422


def test_request_diet_cannot_loosen_saved_profile(monkeypatch):
    open_any(monkeypatch)
    profile = user(city="Bengaluru", diet="veg")
    local_ids = {r["id"] for r in RESTAURANTS if r["city"] == profile["city"]}
    nonveg_dish = next(d for d in DISHES if d["restaurant_id"] in local_ids and d["veg_type"] == "nonveg")
    with pytest.raises(HTTPException) as exc:
        add_to_cart(profile, nonveg_dish["id"], 1, diet_constraint="nonveg")
    assert exc.value.status_code == 422


def test_address_change_preserves_cart_but_invalidates_order_preview(monkeypatch):
    from app.security import update_profile

    open_any(monkeypatch)
    profile = user()
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, dish["id"], 1)
    preview = preview_order(profile)
    updated = update_profile(profile["id"], {"address": "New delivery address"})
    assert updated["cart_cleared"] is False
    assert len(cart_view(updated)["items"]) == 1
    with pytest.raises(HTTPException) as exc:
        place_order(updated, preview["confirmation_id"])
    assert exc.value.status_code == 409


def test_budget_change_preserves_cart_but_invalidates_order_preview(monkeypatch):
    from app.security import update_profile

    open_any(monkeypatch)
    profile = user()
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, dish["id"], 1)
    preview = preview_order(profile)
    updated = update_profile(profile["id"], {"budget": 750})
    assert updated["cart_cleared"] is False
    assert len(cart_view(updated)["items"]) == 1
    with pytest.raises(HTTPException) as exc:
        place_order(updated, preview["confirmation_id"])
    assert exc.value.status_code == 409


def test_make_it_two_preserves_other_cart_lines(monkeypatch):
    from app import agent
    from app.agent import run_genie
    from app.db import db

    open_any(monkeypatch)
    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: bool(restaurant.get("is_open", False)))
    profile = user()
    safe_dishes = [
        d for d in DISHES
        if d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    ]
    first, second = safe_dishes[0], next(d for d in safe_dishes if d["id"] != safe_dishes[0]["id"])
    add_to_cart(profile, first["id"], 1)
    add_to_cart(profile, second["id"], 1)
    session = "multi-line-quantity"
    state = agent._session_state(profile["id"], session)
    state["last_dish_id"] = first["id"]
    agent._save_state(profile["id"], session, state)

    result = run_genie(profile, "make it two", session)
    quantities = {item["dish_id"]: item["quantity"] for item in result["cart"]["items"]}
    assert quantities[first["id"]] == 2
    assert quantities[second["id"]] == 1
    assert len(quantities) == 2
    assert any(call["tool"] == "cart_edit" for call in result["tool_calls"])


def test_less_spicy_swap_changes_only_named_cart_line(monkeypatch):
    from app import agent
    from app.agent import run_genie

    open_any(monkeypatch)
    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: bool(restaurant.get("is_open", False)))
    profile = user()
    target = None
    replacement = None
    for dish in DISHES:
        restaurant = next(r for r in RESTAURANTS if r["id"] == dish["restaurant_id"])
        if restaurant["city"] != profile["city"] or dish["veg_type"] != "veg" or "paneer" not in dish["name"].casefold() or int(dish["spice_level"]) < 3:
            continue
        alternatives = [
            candidate for candidate in DISHES
            if candidate["restaurant_id"] == dish["restaurant_id"]
            and candidate["veg_type"] == "veg"
            and "paneer" in candidate["name"].casefold()
            and int(candidate["spice_level"]) < int(dish["spice_level"])
            and int(candidate["spice_level"]) <= 2
        ]
        if alternatives:
            target, replacement = dish, alternatives[0]
            break
    if not target or not replacement:
        pytest.skip("No same-restaurant lower-spice paneer pair in this catalogue")
    other = next(
        d for d in DISHES
        if d["id"] not in {target["id"], replacement["id"]}
        and d["veg_type"] == "veg" and not d["allergens"]
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == profile["city"]
    )
    add_to_cart(profile, target["id"], 1)
    add_to_cart(profile, other["id"], 2)
    session = "multi-line-swap"
    state = agent._session_state(profile["id"], session)
    state["last_dish_id"] = target["id"]
    agent._save_state(profile["id"], session, state)

    result = run_genie(profile, "swap the paneer for something less spicy", session)
    quantities = {item["dish_id"]: item["quantity"] for item in result["cart"]["items"]}
    assert replacement["id"] in quantities
    assert target["id"] not in quantities
    assert quantities[other["id"]] == 2
    assert len(quantities) == 2
