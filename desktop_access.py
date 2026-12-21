"""MUSE desktop sign-in. Only an approved Google identity may use the shared provider."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Optional

import requests
from fastapi import APIRouter, Header, HTTPException, Response
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/desktop")
TTL = 30 * 24 * 3600
LEGACY_TTL = 12 * 3600
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"


def denied():
    return HTTPException(status_code=403, detail="Account unavailable or not approved")


def configured():
    return bool(os.getenv("MUSE_GOOGLE_CLIENT_ID") and os.getenv("MUSE_GOOGLE_CLIENT_SECRET")
                and os.getenv("MUSE_OWNER_EMAIL"))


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


def authorize(token):
    if not configured() or not token.startswith("mv1_"):
        raise denied()
    with closing(connection()) as db:
        row = db.execute("SELECT email,expires FROM sessions WHERE key=? AND expires>?",
                         (digest(token), int(time.time()))).fetchone()
    if not row or row[0] not in allowed():
        raise denied()
    return row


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


@router.get("/config")
def config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": configured(), "client_id": os.getenv("MUSE_GOOGLE_CLIENT_ID", "") if configured() else "",
            "version": 1}


@router.post("/exchange")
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
    if (not email or not sub or email not in allowed()
            or not (email.endswith("@gmail.com") or claims.get("hd"))):
        raise denied()
    session = "mv1_" + secrets.token_urlsafe(40)
    now = int(time.time())
    with closing(connection()) as db, db:
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT OR IGNORE INTO people (email,subject) VALUES(?,?)", (email, sub))
        binding = db.execute("SELECT subject FROM people WHERE email=?", (email,)).fetchone()
        if not binding or binding[0] != sub:
            raise denied()
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(session), email, now + TTL))
    response.headers["Cache-Control"] = "no-store"
    return {"token": session, "email": email, "expires": now + TTL}


@router.get("/session")
def status(response: Response, authorization: Optional[str] = Header(None)):
    email, end = authorize(bearer(authorization))
    response.headers["Cache-Control"] = "no-store"
    return {"email": email, "expires": end, "shared": bool(os.getenv("MUSE_SHARED_DEFAPI_KEY"))}


@router.post("/logout")
def logout(authorization: Optional[str] = Header(None)):
    token = bearer(authorization)
    if not token.startswith("mv1_"):
        raise denied()
    with closing(connection()) as db, db:
        db.execute("DELETE FROM sessions WHERE key=?", (digest(token),))
    return {"ok": True}
