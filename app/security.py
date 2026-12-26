from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import uuid
from typing import Any

from fastapi import Header, HTTPException

from .db import db, json_dump, json_load


_ALLERGEN_ALIASES = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy", "cheese": "dairy", "butter": "dairy",
    "egg": "egg", "eggs": "egg",
    "gluten": "gluten", "wheat": "gluten", "maida": "gluten",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish",
    "soy": "soy", "soya": "soy",
    "tree_nut": "tree_nut", "tree nut": "tree_nut", "tree nuts": "tree_nut", "nuts": "tree_nut",
    "almond": "tree_nut", "almonds": "tree_nut", "cashew": "tree_nut", "walnut": "tree_nut",
    "pistachio": "tree_nut",
}


def normalize_allergens(values: list[str] | None) -> list[str]:
    normalized: set[str] = set()
    for raw in values or []:
        key = str(raw).strip().casefold().replace("-", " ")
        canonical = _ALLERGEN_ALIASES.get(key)
        if not canonical:
            raise ValueError(f"Unsupported allergen: {raw}")
        normalized.add(canonical)
    return sorted(normalized)


def _hash_token(token: str) -> str:
    pepper = os.getenv("TOKEN_PEPPER", "development-only-change-me")
    return hmac.new(pepper.encode(), token.encode(), hashlib.sha256).hexdigest()


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240_000)
    return f"{salt.hex()}${digest.hex()}"


def _password_ok(password: str, encoded: str) -> bool:
    try:
        salt_hex, expected = encoded.split("$", 1)
        return hmac.compare_digest(_password_hash(password, bytes.fromhex(salt_hex)).split("$", 1)[1], expected)
    except (ValueError, TypeError):
        return False


def new_user(profile: dict[str, Any], email: str | None = None, password: str | None = None) -> tuple[str, dict[str, Any]]:
    user_id = str(uuid.uuid4())
    token = secrets.token_urlsafe(36)
    default_profile = {
        "name": profile.get("name", ""),
        "address": profile.get("address", ""),
        "city": profile.get("city", "Bengaluru"),
        "diet": profile.get("diet", "veg"),
        "allergens": normalize_allergens(profile.get("allergens") or []),
        "budget": float(profile.get("budget", 500) or 500),
        "lat": profile.get("lat"),
        "lng": profile.get("lng"),
    }
    with db() as con:
        con.execute(
            "INSERT INTO users(id,email,password_hash,profile_json,token_hash,created_at) VALUES(?,?,?,?,?,?)",
            (user_id, email.lower() if email else None, _password_hash(password) if password else None,
             json_dump(default_profile), _hash_token(token), time.time()),
        )
        con.execute("INSERT INTO carts(user_id,items_json,updated_at) VALUES(?,?,?)", (user_id, "[]", time.time()))
    return token, {"id": user_id, **default_profile}


def user_for_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with db() as con:
        row = con.execute("SELECT id,profile_json FROM users WHERE token_hash=?", (_hash_token(token),)).fetchone()
    if not row:
        return None
    return {"id": row["id"], **json_load(row["profile_json"], {})}


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    with db() as con:
        row = con.execute("SELECT id,profile_json FROM users WHERE id=?", (user_id,)).fetchone()
    return {"id": row["id"], **json_load(row["profile_json"], {})} if row else None


def authenticate_header(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer token required")
    user = user_for_token(authorization.split(" ", 1)[1].strip())
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired bearer token")
    return user


def login(email: str, password: str) -> tuple[str, dict[str, Any]] | None:
    with db() as con:
        row = con.execute("SELECT id,password_hash,profile_json FROM users WHERE email=?", (email.lower(),)).fetchone()
        if not row or not row["password_hash"] or not _password_ok(password, row["password_hash"]):
            return None
        token = secrets.token_urlsafe(36)
        con.execute("UPDATE users SET token_hash=? WHERE id=?", (_hash_token(token), row["id"]))
    return token, {"id": row["id"], **json_load(row["profile_json"], {})}


def update_profile(user_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    # Safety and destination changes must never leave a preview usable against
    # stale assumptions. Diet/allergen/city changes clear the cart; address,
    # coordinates and budget changes keep its contents but require a fresh preview.
    cart_cleared = False
    cart_safety_keys = {"city", "diet", "allergens"}
    preview_context_keys = cart_safety_keys | {"address", "lat", "lng", "budget"}
    with db(immediate=True) as con:
        row = con.execute("SELECT profile_json FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found")
        profile = json_load(row["profile_json"], {})
        cart_safety_changed = any(
            key in fields and fields[key] != profile.get(key)
            for key in cart_safety_keys
        )
        preview_context_changed = any(
            key in fields and fields[key] != profile.get(key)
            for key in preview_context_keys
        )
        profile.update({k: v for k, v in fields.items() if k in {"name", "address", "city", "diet", "allergens", "budget", "lat", "lng"}})
        if "allergens" in fields:
            profile["allergens"] = sorted(set(fields["allergens"] or []))
        con.execute("UPDATE users SET profile_json=? WHERE id=?", (json_dump(profile), user_id))
        if preview_context_changed:
            con.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0", (user_id,))
            con.execute("DELETE FROM budget_prompts WHERE user_id=?", (user_id,))
        if cart_safety_changed:
            con.execute(
                "UPDATE carts SET items_json='[]',constraints_json='[]',diet_constraint=NULL,updated_at=? WHERE user_id=?",
                (time.time(), user_id),
            )
            cart_cleared = True
    return {"id": user_id, **profile, "cart_cleared": cart_cleared}
