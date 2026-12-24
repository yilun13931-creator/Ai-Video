"""Private desktop settings. Only a current Google session selects the account."""
import base64
import json
import os
import secrets
import sqlite3
from contextlib import closing

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool


router = APIRouter(prefix="/api/desktop")
MAX_BYTES = 32 * 1024
MAX_REVISION = (1 << 63) - 1
FIELDS = frozenset({
    "apipool.api_key", "sora.api_key", "script_api.base_url", "script_api.token",
    "notion.api_key", "notion.database_id", "groq.api_key", "gemini.api_key",
    "r2.endpoint", "r2.access_key_id", "r2.secret_access_key", "r2.bucket_name",
    "r2.public_url", "shopee.telegram_bot_token", "shopee.telegram_chat_id",
})
_PROJECTS = "groq.projects"
_PROJECT_FIELDS = FIELDS | {_PROJECTS}
_HEADERS = {"Cache-Control": "no-store"}


def _reply(code, detail):
    return JSONResponse({"detail": detail}, status_code=code, headers=_HEADERS)


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_object)


def _project_text(value):
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError
    value.encode("utf-8")  # Reject lone surrogates escaped inside the nested JSON.
    return value


def _validate_projects(raw):
    # The selected key stays in groq.api_key. Store just its label and the
    # named alternatives together in the same encrypted account revision.
    item = json.loads(raw, object_pairs_hook=_object)
    if (type(item) is not dict or item.keys() != {"name", "others"}
            or type(item["others"]) is not list):
        raise ValueError
    names = {_project_text(item["name"]).casefold()}
    for pair in item["others"]:
        if type(pair) is not list or len(pair) != 2:
            raise ValueError
        name = _project_text(pair[0]).casefold()
        _project_text(pair[1])
        if name in names:
            raise ValueError
        names.add(name)


def _encoded(values, *, projects):
    if type(values) is not dict or not values.keys() <= (_PROJECT_FIELDS if projects else FIELDS):
        raise ValueError
    if any(type(v) is not str or len(v) > 4096 for v in values.values()):
        raise ValueError
    if _PROJECTS in values:
        _validate_projects(values[_PROJECTS])
    data = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError
    return data


async def _body(request, projects):
    # Parse here, not as a FastAPI model. Validation failures must never echo credentials.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413)
        body.extend(chunk)
    try:
        item = _json(body)
        if type(item) is not dict or item.keys() != {"revision", "values"}:
            raise ValueError
        revision = item["revision"]
        if type(revision) is not int or not 0 <= revision < MAX_REVISION:
            raise ValueError
        return revision, item["values"], _encoded(item["values"], projects=projects)
    except (ValueError, RecursionError):
        raise HTTPException(400) from None


def _cipher():
    value = os.environ.get("MUSE_SETTINGS_KEY", "")
    key = base64.b64decode(value, validate=True)
    if len(key) != 32 or base64.b64encode(key).decode("ascii") != value:
        raise ValueError
    return AESGCM(key)


def _aad(subject, revision):
    return json.dumps(["desktop-settings-v1", subject, revision], separators=(",", ":")).encode("ascii")


def _settings(authorization, change, projects):
    import desktop_access
    with closing(desktop_access.connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        token = desktop_access.bearer(authorization)
        if desktop_access.owner(token):
            raise desktop_access.denied()
        email, _ = desktop_access.current_user(db, token)
        subject = db.execute("SELECT subject FROM people WHERE email=?", (email,)).fetchone()[0]
        cipher = _cipher()
        db.execute("CREATE TABLE IF NOT EXISTS account_settings ("
                   "subject TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL CHECK(revision>0), "
                   "nonce BLOB NOT NULL UNIQUE, ciphertext BLOB NOT NULL)")
        row = db.execute("SELECT revision,nonce,ciphertext FROM account_settings WHERE subject=?",
                         (subject,)).fetchone()
        revision, values = 0, {}
        if row is not None:
            # Authenticate and validate the existing record even on replacement. An unreadable
            # record must never be mistaken for a new account or overwritten by empty defaults.
            revision, nonce, ciphertext = row
            if (type(revision) is not int or not 0 < revision <= MAX_REVISION
                    or type(nonce) is not bytes or len(nonce) != 12
                    or type(ciphertext) is not bytes or not 16 <= len(ciphertext) <= MAX_BYTES + 16):
                raise ValueError
            values = _json(cipher.decrypt(nonce, ciphertext, _aad(subject, revision)))
            _encoded(values, projects=True)
        if change is not None:
            expected, updated, data = change
            if expected != revision:
                raise HTTPException(409)
            # Legacy clients replace all 15 known fields on every save.
            # Preserve fields they cannot see, inside the same transaction.
            if not projects and _PROJECTS in values:
                updated[_PROJECTS] = values[_PROJECTS]
                try:
                    data = _encoded(updated, projects=True)
                except ValueError:
                    # Both inputs were validated. Their combined size can exceed the cap.
                    raise HTTPException(413) from None
            values = updated
            revision += 1
            nonce = secrets.token_bytes(12)
            if db.execute("SELECT 1 FROM account_settings WHERE nonce=?", (nonce,)).fetchone():
                raise ValueError
            ciphertext = cipher.encrypt(nonce, data, _aad(subject, revision))
            db.execute("INSERT INTO account_settings(subject,revision,nonce,ciphertext) VALUES (?,?,?,?) "
                       "ON CONFLICT(subject) DO UPDATE SET revision=excluded.revision, "
                       "nonce=excluded.nonce, ciphertext=excluded.ciphertext",
                       (subject, revision, nonce, ciphertext))
    if not projects:
        values.pop(_PROJECTS, None)
    return {"revision": revision, "values": values}


@router.get("/settings")
@router.put("/settings")
async def settings(request: Request):
    try:
        if request.url.query:
            raise HTTPException(400)
        projects = request.headers.getlist("x-muse-groq-projects") == ["1"]
        change = await _body(request, projects) if request.method == "PUT" else None
        result = await run_in_threadpool(_settings, request.headers.get("authorization"), change, projects)
        return JSONResponse(result, headers=_HEADERS)
    except HTTPException as exc:
        return _reply(exc.status_code, {
            401: "Authorization required", 403: "Account unavailable or not approved",
            409: "Settings changed", 413: "Settings too large",
        }.get(exc.status_code, "Invalid settings"))
    except (InvalidTag, ValueError, TypeError, RecursionError, OSError, sqlite3.Error):
        return _reply(503, "Settings unavailable")
