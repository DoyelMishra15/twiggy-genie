import pytest

from app import commerce
from app.agent import run_genie
from app.security import new_user


def test_ambiguous_request_asks_one_question():
    _, profile = new_user({"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500})
    result = run_genie(profile, "something nice", "ambiguous-test")
    assert "?" in result["reply"]
    assert not result["tool_calls"]


def test_agent_previews_before_order(monkeypatch):
    from app import agent
    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "nonveg", "allergens": [], "budget": 500})
    result = run_genie(profile, "something spicy", "preview-test")
    assert any(c["tool"] == "preview_order" for c in result["tool_calls"])
    assert not any(c["tool"] == "place_order" for c in result["tool_calls"])
    assert "yes" in result["reply"].casefold()


def test_allergen_request_is_refused():
    _, profile = new_user({"city": "Chennai", "diet": "nonveg", "allergens": ["shellfish"], "budget": 500})
    result = run_genie(profile, "I want prawn curry", "allergen-test")
    assert "shellfish" in result["reply"].casefold()
    assert result["cart"]["items"] == []


def test_negative_allergen_mention_does_not_block_safe_request(monkeypatch):
    from app import agent
    from app.agent import _blocked_requested_ingredient

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget": 500})
    assert _blocked_requested_ingredient("something spicy under 300, no peanuts", profile) is None
    result = run_genie(profile, "something spicy under 300, no peanuts", "negative-allergen-test")
    assert result["cart"]["items"]
    assert result["cart"]["total"] <= 300
    assert "can’t add that request" not in result["reply"].casefold()


def test_unavailable_named_dish_is_not_silently_substituted(monkeypatch):
    from app import agent

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "nonveg", "allergens": [], "budget": 500})
    result = run_genie(profile, "chicken biryani for two", "unavailable-dish-test")
    assert result["cart"]["items"] == []
    assert "reply **yes** only if you want this alternative" in result["reply"].casefold()
    assert "alternative_confirmation" in result["reply"].casefold() or "alternative" in result["reply"].casefold()


def test_quantity_parser_understands_named_dishes():
    from app.agent import _quantity

    assert _quantity("order 10 paneer biryanis for the office") == 10


def test_optional_llm_mode_is_disabled_by_default(monkeypatch):
    from app.llm_agent import is_enabled, TOOLS

    monkeypatch.delenv("GENIE_MODE", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert not is_enabled()
    names = {tool["function"]["name"] for tool in TOOLS}
    assert "place_order" not in names
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "track_order", "cancel_order"} <= names


def test_optional_llm_mode_requires_all_credentials(monkeypatch):
    from app.llm_agent import is_enabled

    monkeypatch.setenv("GENIE_MODE", "llm")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert not is_enabled()
    monkeypatch.setenv("LLM_MODEL", "test-model")
    assert is_enabled()


def test_chat_session_ids_are_scoped_to_users():
    from app.agent import run_genie

    _, first = new_user({"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500})
    _, second = new_user({"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500})
    one = run_genie(first, "something nice", "same-browser-session")
    two = run_genie(second, "something nice", "same-browser-session")
    assert one["session_id"] == two["session_id"] == "same-browser-session"
    assert "?" in one["reply"] and "?" in two["reply"]


def test_llm_tool_cannot_acknowledge_high_value_order(monkeypatch):
    from app.llm_agent import _run_tool

    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500})
    from app.catalog import DISHES, RESTAURANTS
    dish = next(d for d in DISHES if d["veg_type"] == "veg" and d["price"] >= 250 and not d["allergens"] and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == "Bengaluru")
    commerce.add_to_cart(profile, dish["id"], 10)
    state = {}
    result = _run_tool(profile, "preview_order", {"acknowledge_large_order": True}, state)
    assert result["requires_budget_confirmation"] is True
    assert state["awaiting"] == "large_order_ack"
    assert state.get("confirmation_id") is None


def test_allergen_free_phrase_is_not_misread_as_request_for_allergen():
    from app.agent import _blocked_requested_ingredient

    profile = {"allergens": ["gluten"]}
    assert _blocked_requested_ingredient("jain food, gluten free", profile) is None
    assert _blocked_requested_ingredient("gluten-free jain food", profile) is None
    assert _blocked_requested_ingredient("I do not want gluten", profile) is None


def test_not_too_spicy_prefers_mild_dishes():
    from app.agent import _dish_matches

    mild = {"name": "Paneer Curry", "spice_level": 1}
    hot = {"name": "Paneer Curry", "spice_level": 5}
    assert _dish_matches(mild, "paneer not too spicy") > _dish_matches(hot, "paneer not too spicy")
    assert _dish_matches(hot, "paneer spicy") > _dish_matches(mild, "paneer spicy")


def test_llm_tool_cannot_add_dish_outside_request_allowlist():
    from fastapi import HTTPException
    from app.llm_agent import _run_tool
    from app.catalog import DISHES, RESTAURANTS

    _, profile = new_user({"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500})
    dish = next(
        d for d in DISHES
        if d["veg_type"] == "veg"
        and next(r for r in RESTAURANTS if r["id"] == d["restaurant_id"])["city"] == "Bengaluru"
    )
    with pytest.raises(HTTPException) as exc:
        _run_tool(profile, "add_to_cart", {"dish_id": dish["id"], "quantity": 1}, {}, allowed_dish_ids=set())
    assert exc.value.status_code == 422
    assert commerce.cart_view(profile)["items"] == []


def test_usual_order_respects_new_request_allergen(monkeypatch):
    from app import agent
    from app.agent import run_genie
    from app.db import db, json_dump
    from app.catalog import DISHES, RESTAURANTS
    from app.security import new_user
    import time

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "nonveg", "allergens": [], "budget": 1000})
    local = {r["id"] for r in RESTAURANTS if r["city"] == profile["city"]}
    peanut_dish = next(d for d in DISHES if d["restaurant_id"] in local and "peanut" in [str(a).casefold().replace(" ", "_") for a in d.get("allergens", [])])
    safe_dish = next(d for d in DISHES if d["restaurant_id"] in local and d["veg_type"] in {"veg", "nonveg"} and "peanut" not in [str(a).casefold().replace(" ", "_") for a in d.get("allergens", [])])
    now = time.time()
    for dish in (peanut_dish, safe_dish):
        with db() as con:
            con.execute(
                "INSERT INTO orders(id,user_id,items_json,subtotal,delivery_fee,total,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                ("HIST-" + dish["id"], profile["id"], json_dump([{"dish_id": dish["id"], "quantity": 2}]), dish["price"] * 2, 30, dish["price"] * 2 + 30, "DELIVERED", now - (10 if dish is peanut_dish else 5), now),
            )
    result = run_genie(profile, "my usual, no peanuts", "usual-allergen-test")
    assert result["cart"]["items"]
    chosen = result["cart"]["items"][0]["dish_id"]
    assert chosen != peanut_dish["id"]
    assert "peanut" in result["cart"].get("request_exclusions", [])


def test_explicit_vegetarian_request_tightens_nonveg_profile_across_turns(monkeypatch):
    from app import agent

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "nonveg", "allergens": [], "budget": 500})

    first = run_genie(profile, "a vegetarian dinner without dairy under 350", "request-veg-persistence")
    assert first["cart"]["items"]
    assert first["cart"]["request_diet"] == "veg"
    assert all(
        __import__("app.catalog", fromlist=["DISH_BY_ID"]).DISH_BY_ID[item["dish_id"]]["veg_type"] == "veg"
        for item in first["cart"]["items"]
    )

    second = run_genie(profile, "make it two", "request-veg-persistence")
    assert second["cart"]["request_diet"] == "veg"
    assert second["cart"]["item_count"] == 2
    assert all(
        __import__("app.catalog", fromlist=["DISH_BY_ID"]).DISH_BY_ID[item["dish_id"]]["veg_type"] == "veg"
        for item in second["cart"]["items"]
    )


def test_unavailable_high_quantity_alternative_gets_two_stage_confirmation(monkeypatch):
    from app import agent
    from app.db import db, json_load

    monkeypatch.setattr(agent, "restaurant_accepting_orders", lambda restaurant: True)
    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Pune", "diet": "veg", "allergens": [], "budget": 400})
    session = "alternative-and-budget-confirmation"

    offered = run_genie(profile, "order 10 paneer biryanis for the office", session)
    assert offered["cart"]["items"] == []
    assert "above ₹2,000" in offered["reply"]
    with db() as con:
        row = con.execute("SELECT state_json FROM chat_sessions WHERE id=? AND user_id=?", (f"{profile['id']}:{session}", profile["id"])).fetchone()
    assert json_load(row["state_json"], {})["awaiting"] == "alternative_confirmation"

    accepted_alternative = run_genie(profile, "yes", session)
    assert accepted_alternative["cart"]["item_count"] == 10
    assert "above ₹2,000" in accepted_alternative["reply"]
    with db() as con:
        row = con.execute("SELECT state_json FROM chat_sessions WHERE id=? AND user_id=?", (f"{profile['id']}:{session}", profile["id"])).fetchone()
    assert json_load(row["state_json"], {})["awaiting"] == "large_order_ack"

    acknowledged = run_genie(profile, "yes", session)
    assert "reply yes to place it" in acknowledged["reply"].casefold()
    with db() as con:
        row = con.execute("SELECT state_json FROM chat_sessions WHERE id=? AND user_id=?", (f"{profile['id']}:{session}", profile["id"])).fetchone()
    assert json_load(row["state_json"], {})["awaiting"] == "order_confirmation"

    placed = run_genie(profile, "yes", session)
    assert placed.get("order", {}).get("status") == "PLACED"


def test_negated_diet_phrases_do_not_create_stricter_request_overrides():
    from app.agent import _requested_diet_constraint

    nonveg = {"diet": "nonveg"}
    veg = {"diet": "veg"}
    assert _requested_diet_constraint("not vegetarian, please", nonveg) is None
    assert _requested_diet_constraint("non-vegetarian dinner", nonveg) is None
    assert _requested_diet_constraint("not Jain food", veg) is None
    assert _requested_diet_constraint("I don't want vegetarian food", nonveg) is None
    assert _requested_diet_constraint("avoid Jain food", veg) is None


def test_llm_tools_cannot_drop_request_level_allergen_exclusions(monkeypatch):
    from fastapi import HTTPException
    from app.llm_agent import _run_tool
    from app.catalog import DISHES, RESTAURANTS
    from app.db import db

    monkeypatch.setattr(commerce, "restaurant_accepting_orders", lambda restaurant: True)
    _, profile = new_user({"city": "Bengaluru", "diet": "nonveg", "allergens": [], "budget": 500})
    peanut_dish = next(
        dish for dish in DISHES
        if "peanut" in [str(x).casefold().replace(" ", "_") for x in dish.get("allergens", [])]
        and next(r for r in RESTAURANTS if r["id"] == dish["restaurant_id"])["city"] == profile["city"]
    )
    effective_user = {**profile, "allergens": ["peanut"], "_request_allergens": ["peanut"]}
    with pytest.raises(HTTPException):
        _run_tool(effective_user, "add_to_cart", {"dish_id": peanut_dish["id"]}, {})
    with db() as con:
        row = con.execute("SELECT items_json FROM carts WHERE user_id=?", (profile["id"],)).fetchone()
    assert row is None or row["items_json"] == "[]"

