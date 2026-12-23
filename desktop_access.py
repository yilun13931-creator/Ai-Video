"""MUSE desktop sign-in. Only an approved Google identity may use the shared provider."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Literal, Optional

import requests
from fastapi import APIRouter, Header, HTTPException, Response
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pydantic import BaseModel, Field

_access = APIRouter(prefix="/api/desktop")
TTL = 30 * 24 * 3600
LEGACY_TTL = 12 * 3600
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"


def denied():
    return HTTPException(status_code=403, detail="Account unavailable or not approved")


def configured():
    return bool(os.getenv("MUSE_GOOGLE_CLIENT_ID") and os.getenv("MUSE_GOOGLE_CLIENT_SECRET")
                and os.getenv("MUSE_OWNER_EMAIL"))


def owner_email():
    return os.getenv("MUSE_OWNER_EMAIL", "").strip().lower()


def allowed():
    return {v.strip().lower() for v in (
        os.getenv("MUSE_OWNER_EMAIL", "") + "," + os.getenv("MUSE_ALLOWED_EMAILS", "")
    ).split(",") if v.strip()}


def bearer(value):
    if not value or not value.startswith("Bearer ") or len(value) > 512:
        raise HTTPException(status_code=401, detail="Authorization required")
    return value[7:]


def owner(token):
    expected = os.getenv("MUSE_OWNER_TOKEN", "")
    return bool(expected and token and token.isascii() and hmac.compare_digest(token, expected))


def owner_only(authorization: Optional[str] = Header(None)):
    token = bearer(authorization)
    if not owner(token):
        raise denied()
    return token


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def connection():
    folder = os.environ.get("MUSE_AUTH_DIR", "/data/muse-access")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    db = sqlite3.connect(os.path.join(folder, "login.sqlite3"), timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS people (email TEXT PRIMARY KEY, subject TEXT NOT NULL UNIQUE)")
    db.execute("CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, email TEXT NOT NULL, expires INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS member_access (email TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
    # The old expiry was exactly twelve hours after sign-in. Preserve the
    # original issue time and migrate live sessions only, once per database.
    if db.execute("PRAGMA user_version").fetchone()[0] == 0:
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    now = int(time.time())
                    db.execute("UPDATE sessions SET expires = expires + ? WHERE expires > ? AND expires <= ?",
                               (TTL - LEGACY_TTL, now, now + LEGACY_TTL))
                    db.execute("PRAGMA user_version = 1")
        except Exception:
            db.close()
            raise
    return db


def membership(db):
    """Retain environment grants until an explicit owner decision overrides them."""
    entries = dict.fromkeys(allowed(), True)
    entries.update((email, bool(flag)) for email, flag in db.execute("SELECT email,enabled FROM member_access"))
    entries.pop(owner_email(), None)
    return entries


def admitted(db, email):
    if email == owner_email():
        return True
    row = db.execute("SELECT enabled FROM member_access WHERE email=?", (email,)).fetchone()
    return bool(row[0]) if row else email in allowed()


def current_user(db, token):
    if not configured() or not token.startswith("mv1_"):
        raise denied()
    row = db.execute("SELECT s.email,s.expires FROM sessions s JOIN people p ON p.email=s.email "
                     "WHERE s.key=? AND s.expires>? AND p.subject<>''",
                     (digest(token), int(time.time()))).fetchone()
    if not row or not admitted(db, row[0]):
        raise denied()
    return row


def authorize(token):
    with closing(connection()) as db:
        return current_user(db, token)


def require_google_owner(db, authorization):
    token = bearer(authorization)
    if owner(token) or current_user(db, token)[0] != owner_email():
        raise denied()


def member_list(db, response):
    response.headers["Cache-Control"] = "no-store"
    return {"members": [{"email": email, "enabled": flag} for email, flag in sorted(membership(db).items())]}


class MemberChange(BaseModel):
    action: Literal["add", "disable", "enable"]
    email: str


@_access.get("/members")
def list_members(response: Response, authorization: Optional[str] = Header(None)):
    with closing(connection()) as db, db:
        db.execute("BEGIN")
        require_google_owner(db, authorization)
        return member_list(db, response)


@_access.post("/members")
def manage_members(item: MemberChange, response: Response, authorization: Optional[str] = Header(None)):
    with closing(connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        require_google_owner(db, authorization)
        email = item.email.strip().lower()
        if email == owner_email():
            raise HTTPException(409, detail="protected")
        local, _, domain = email.partition("@")
        if (len(email) > 254 or len(local) > 64 or local.startswith(".") or local.endswith(".")
                or ".." in local or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_|\x60{}~-]+", local)
                or "." not in domain or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                                           for part in domain.split("."))):
            raise HTTPException(400, detail="invalid")
        exists = email in membership(db)
        if item.action == "add" and exists:
            raise HTTPException(409, detail="exists")
        if item.action != "add" and not exists:
            raise HTTPException(404, detail="missing")
        enabled = item.action != "disable"
        db.execute("INSERT INTO member_access(email,enabled) VALUES (?,?) "
                   "ON CONFLICT(email) DO UPDATE SET enabled=excluded.enabled", (email, enabled))
        if not enabled:
            db.execute("DELETE FROM sessions WHERE email=?", (email,))
        return member_list(db, response)


def script_access(authorization: Optional[str] = Header(None)):
    token = bearer(authorization)
    if not owner(token):
        authorize(token)
    return token


def provider_key(token, personal):
    if owner(token):
        if not personal:
            raise HTTPException(status_code=400, detail="Provider key required")
        return personal
    authorize(token)
    key = os.getenv("MUSE_SHARED_DEFAPI_KEY", "")
    if not key:
        raise HTTPException(status_code=503, detail="Provider not enabled")
    return key


class Code(BaseModel):
    code: str = Field(min_length=5, max_length=2048)
    verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")
    port: int = Field(ge=1024, le=65535)


@_access.get("/config")
def config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": configured(), "client_id": os.getenv("MUSE_GOOGLE_CLIENT_ID", "") if configured() else "",
            "version": 1}


@_access.post("/exchange")
def exchange(item: Code, response: Response):
    if not configured():
        raise HTTPException(status_code=503, detail="Sign-in is not configured")
    client = os.environ["MUSE_GOOGLE_CLIENT_ID"]
    try:
        result = requests.post(GOOGLE_TOKEN, data={"client_id": client,
            "client_secret": os.environ["MUSE_GOOGLE_CLIENT_SECRET"], "code": item.code,
            "code_verifier": item.verifier, "grant_type": "authorization_code",
            "redirect_uri": f"http://127.0.0.1:{item.port}/"}, timeout=(5, 20), allow_redirects=False)
        if result.status_code != 200:
            raise ValueError("exchange")
        claims = id_token.verify_oauth2_token(result.json()["id_token"], GoogleRequest(), audience=client)
        if (claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com")
                or claims.get("aud") != client or claims.get("email_verified") is not True
                or int(claims.get("exp", 0)) <= int(time.time())):
            raise ValueError("claims")
        email, sub = claims["email"].lower().strip(), claims["sub"]
    except Exception:
        raise HTTPException(status_code=401, detail="Google login failed") from None
    if (not email or not sub
            or not (email.endswith("@gmail.com") or claims.get("hd"))):
        raise denied()
    session = "mv1_" + secrets.token_urlsafe(40)
    now = int(time.time())
    with closing(connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not admitted(db, email):
            raise denied()
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT OR IGNORE INTO people (email,subject) VALUES(?,?)", (email, sub))
        binding = db.execute("SELECT subject FROM people WHERE email=?", (email,)).fetchone()
        if not binding or binding[0] != sub:
            raise denied()
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(session), email, now + TTL))
    response.headers["Cache-Control"] = "no-store"
    return {"token": session, "email": email, "expires": now + TTL, "is_owner": email == owner_email()}


@_access.get("/session")
def status(response: Response, authorization: Optional[str] = Header(None)):
    email, end = authorize(bearer(authorization))
    response.headers["Cache-Control"] = "no-store"
    return {"email": email, "expires": end, "is_owner": email == owner_email(),
            "shared": bool(os.getenv("MUSE_SHARED_DEFAPI_KEY"))}


@_access.post("/logout")
def logout(authorization: Optional[str] = Header(None)):
    token = bearer(authorization)
    if not token.startswith("mv1_"):
        raise denied()
    with closing(connection()) as db, db:
        db.execute("DELETE FROM sessions WHERE key=?", (digest(token),))
    return {"ok": True}


# main.py has a single desktop entry point. A prompt-only edit must not detach
# the settings sync required by Google sign-in or the client update endpoints.
from account_settings import router as _settings
from desktop_updates import router as _releases

router = APIRouter()
router.include_router(_access)
router.include_router(_settings)
router.include_router(_releases)
