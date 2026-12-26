from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from starlette.routing import Mount

from . import commerce
from .agent import run_genie
from .catalog import DISH_BY_ID, INTENTS, RESTAURANTS
from .db import init_db
from .mcp_server import mcp, transport_security_settings
from .security import authenticate_header, login, new_user, normalize_allergens, update_profile


class ProfileIn(BaseModel):
    name: str = ""
    address: str = ""
    city: str = "Bengaluru"
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: float = 500
    lat: float | None = None
    lng: float | None = None

    @field_validator("diet")
    @classmethod
    def diet_allowed(cls, value: str) -> str:
        value = value.casefold()
        if value not in {"veg", "jain", "eggetarian", "nonveg"}:
            raise ValueError("diet must be veg, jain, eggetarian or nonveg")
        return value

    @field_validator("allergens")
    @classmethod
    def profile_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    @field_validator("city")
    @classmethod
    def city_allowed(cls, value: str) -> str:
        available = {r["city"].casefold(): r["city"] for r in RESTAURANTS}
        if value.casefold() not in available:
            raise ValueError(f"city must be one of {', '.join(sorted(available.values()))}")
        return available[value.casefold()]

    @field_validator("budget")
    @classmethod
    def valid_budget(cls, value: float) -> float:
        if value <= 0 or value > 100000:
            raise ValueError("budget must be between ₹1 and ₹100,000")
        return value

    @field_validator("lat")
    @classmethod
    def profile_lat_valid(cls, value: float | None) -> float | None:
        if value is not None and not -90 <= value <= 90:
            raise ValueError("lat must be between -90 and 90")
        return value

    @field_validator("lng")
    @classmethod
    def profile_lng_valid(cls, value: float | None) -> float | None:
        if value is not None and not -180 <= value <= 180:
            raise ValueError("lng must be between -180 and 180")
        return value


class EvalTokenIn(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: float = 500

    @field_validator("diet")
    @classmethod
    def eval_diet_allowed(cls, value: str) -> str:
        value = value.casefold()
        if value not in {"veg", "jain", "eggetarian", "nonveg"}:
            raise ValueError("diet must be veg, jain, eggetarian or nonveg")
        return value

    @field_validator("allergens")
    @classmethod
    def eval_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    @field_validator("city")
    @classmethod
    def eval_city_allowed(cls, value: str) -> str:
        available = {r["city"].casefold(): r["city"] for r in RESTAURANTS}
        if value.casefold() not in available:
            raise ValueError("Unsupported city")
        return available[value.casefold()]

    @field_validator("budget")
    @classmethod
    def eval_budget_valid(cls, value: float) -> float:
        if value <= 0 or value > 100000:
            raise ValueError("budget must be between ₹1 and ₹100,000")
        return value


class AuthIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    profile: ProfileIn | None = None


class ProfilePatch(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: float | None = None
    lat: float | None = None
    lng: float | None = None

    @field_validator("diet")
    @classmethod
    def patch_diet_valid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.casefold()
        if value not in {"veg", "jain", "eggetarian", "nonveg"}:
            raise ValueError("diet must be veg, non-veg, Jain or eggetarian")
        return value

    @field_validator("city")
    @classmethod
    def patch_city_valid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        available = {r["city"].casefold(): r["city"] for r in RESTAURANTS}
        if value.casefold() not in available:
            raise ValueError("Unsupported city")
        return available[value.casefold()]

    @field_validator("allergens")
    @classmethod
    def patch_allergens_valid(cls, value: list[str] | None) -> list[str] | None:
        return normalize_allergens(value) if value is not None else None

    @field_validator("budget")
    @classmethod
    def patch_budget_valid(cls, value: float | None) -> float | None:
        if value is not None and (value <= 0 or value > 100000):
            raise ValueError("budget must be between ₹1 and ₹100,000")
        return value

    @field_validator("lat")
    @classmethod
    def patch_lat_valid(cls, value: float | None) -> float | None:
        if value is not None and not -90 <= value <= 90:
            raise ValueError("lat must be between -90 and 90")
        return value

    @field_validator("lng")
    @classmethod
    def patch_lng_valid(cls, value: float | None) -> float | None:
        if value is not None and not -180 <= value <= 180:
            raise ValueError("lng must be between -180 and 180")
        return value


class AddCartIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    exclude_allergens: list[str] = Field(default_factory=list)
    diet_constraint: str | None = None

    @field_validator("exclude_allergens")
    @classmethod
    def cart_allergens_valid(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)


class PreviewIn(BaseModel):
    acknowledge_large_order: bool = False


class PlaceIn(BaseModel):
    confirmation_id: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_db()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie", version="0.1.0", description="Food ordering via a shared commerce layer and MCP tools.", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "twiggy-genie"}


@app.post("/api/eval/token")
def eval_token(body: EvalTokenIn) -> dict[str, str]:
    token, _ = new_user(body.model_dump())
    return {"token": token}


@app.post("/api/auth/signup")
def signup(body: AuthIn) -> dict[str, Any]:
    profile = body.profile.model_dump() if body.profile else {}
    try:
        token, user = new_user(profile, body.email, body.password)
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise HTTPException(409, "An account with this email already exists") from exc
        raise
    return {"token": token, "profile": user}


@app.post("/api/auth/login")
def auth_login(body: AuthIn) -> dict[str, Any]:
    result = login(body.email, body.password)
    if not result:
        raise HTTPException(401, "Invalid email or password")
    token, user = result
    return {"token": token, "profile": user}


@app.get("/api/profile")
def profile(user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return user


@app.patch("/api/profile")
def patch_profile(body: ProfilePatch, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True, exclude_none=True)
    return update_profile(user["id"], fields)


@app.get("/api/restaurants")
def restaurants(
    cuisine: str | None = None,
    veg: bool | None = None,
    max_price: float | None = None,
    min_rating: float = 0,
    max_eta: int | None = None,
    query: str | None = None,
    exclude_allergens: list[str] | None = None,
    diet_constraint: str | None = None,
    user: dict[str, Any] = Depends(authenticate_header),
) -> list[dict[str, Any]]:
    return commerce.search_restaurants(
        user, cuisine, veg, max_price, min_rating, max_eta, query, exclude_allergens, diet_constraint
    )


@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: str, exclude_allergens: list[str] | None = None, diet_constraint: str | None = None,
    user: dict[str, Any] = Depends(authenticate_header),
) -> dict[str, Any]:
    return commerce.get_menu(user, restaurant_id, extra_allergens=exclude_allergens, diet_constraint=diet_constraint)


@app.get("/api/cart")
def view_cart(user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.cart_view(user)


@app.post("/api/cart/items")
def add_cart(body: AddCartIn, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.add_to_cart(
        user, body.dish_id, body.quantity, extra_allergens=body.exclude_allergens, diet_constraint=body.diet_constraint
    )


@app.delete("/api/cart")
def delete_cart(user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    commerce.clear_cart(user["id"])
    return commerce.cart_view(user)


@app.post("/api/orders/preview")
def preview(body: PreviewIn, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.preview_order(user, body.acknowledge_large_order)


@app.post("/api/orders")
def place(body: PlaceIn, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.place_order(user, body.confirmation_id)


@app.get("/api/orders/{order_id}")
def track(order_id: str, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.track_order(user, order_id)


@app.get("/api/orders/{order_id}/stream")
async def stream_order_updates(
    order_id: str,
    user: dict[str, Any] = Depends(authenticate_header),
) -> StreamingResponse:
    """Push authenticated order-state changes to the owning user's chat."""
    async def events() -> AsyncIterator[str]:
        last_status: str | None = None
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                order = await asyncio.to_thread(commerce.track_order, user, order_id)
            except HTTPException as exc:
                payload = {"type": "error", "message": str(exc.detail)}
                yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                return
            status = str(order["status"])
            if status != last_status:
                yield "data: " + json.dumps({"type": "status", "order": order}, ensure_ascii=False) + "\n\n"
                last_status = status
            if status in {"DELIVERED", "CANCELLED"}:
                yield "data: " + json.dumps({"type": "done", "order_id": order_id}, ensure_ascii=False) + "\n\n"
                return
            yield ": keep-alive\n\n"
            await asyncio.sleep(1.5)
        yield "data: " + json.dumps({"type": "timeout", "order_id": order_id}, ensure_ascii=False) + "\n\n"
    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, reason: str = "Cancelled by user", user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return commerce.cancel_order(user, order_id, reason)


@app.post("/api/chat")
def chat(body: ChatIn, user: dict[str, Any] = Depends(authenticate_header)) -> dict[str, Any]:
    return run_genie(user, body.message, body.session_id)


@app.post("/api/chat/stream")
async def chat_stream(body: ChatIn, user: dict[str, Any] = Depends(authenticate_header)) -> StreamingResponse:
    async def events() -> AsyncIterator[str]:
        # The server streams the answer and the auditable tool trace as separate events.
        result = await asyncio.to_thread(run_genie, user, body.message, body.session_id)
        reply = result["reply"]
        for chunk in re.findall(r".{1,48}(?:\s+|$)", reply, flags=re.S):
            yield "data: " + json.dumps({"type": "token", "text": chunk}, ensure_ascii=False) + "\n\n"
            await asyncio.sleep(0.015)
        for call in result.get("tool_calls", []):
            yield "data: " + json.dumps({"type": "tool_call", "call": call}, ensure_ascii=False) + "\n\n"
        yield "data: " + json.dumps({"type": "done", "result": result}, ensure_ascii=False) + "\n\n"
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/orders")
def list_orders(user: dict[str, Any] = Depends(authenticate_header)) -> list[dict[str, Any]]:
    from .db import db, json_load
    with db() as con:
        rows = con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user["id"],)).fetchall()
    results = []
    for row in rows:
        current = commerce.track_order(user, row["id"])
        results.append(current)
    return results


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "static", "index.html"))


app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "..", "static")), name="static")
# Mount last so API routes above remain reachable; the MCP endpoint is /mcp.
app.mount("/", mcp.streamable_http_app(
    json_response=True,
    stateless_http=True,
    transport_security=transport_security_settings(),
))
