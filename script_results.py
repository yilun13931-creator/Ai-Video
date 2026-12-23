"""Durable per-account script requests. No prompts, images or raw tokens in the index."""
import json
import re
import secrets
import time
from contextlib import closing

from fastapi import HTTPException

import account_settings
import desktop_access

RETENTION = 7 * 24 * 3600
_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_TABLE = """
    CREATE TABLE IF NOT EXISTS script_results (
        account TEXT NOT NULL,
        request_id TEXT NOT NULL,
        status TEXT NOT NULL,
        expires INTEGER,
        nonce BLOB UNIQUE,
        ciphertext BLOB,
        PRIMARY KEY(account, request_id)
    )
"""


def valid_id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _account(db, token):
    if desktop_access.owner(token):
        return desktop_access.digest("script-owner:" + token)
    email, _ = desktop_access.current_user(db, token)
    subject, = db.execute("SELECT subject FROM people WHERE email=?", (email,)).fetchone()
    return desktop_access.digest("script-google:" + subject)


def _aad(account, request_id, expires):
    return f"script-results-v1:{account}:{request_id}:{expires}".encode("ascii")


def pending(request_id):
    return {"success": False, "status": "pending", "request_id": request_id}


def failed(request_id):
    return {"success": False, "status": "failed", "request_id": request_id}


def _lookup(db, account, request_id, now):
    row = db.execute("SELECT status,expires,nonce,ciphertext FROM script_results "
                     "WHERE account=? AND request_id=?", (account, request_id)).fetchone()
    if not row:
        return None
    status, expires, nonce, ciphertext = row
    if status == "failed":
        return failed(request_id)
    if status == "expired" or (status == "success" and expires <= now):
        return {**pending(request_id), "expired": True}
    if status != "success":
        return pending(request_id)
    data = account_settings._cipher().decrypt(nonce, ciphertext, _aad(account, request_id, expires))
    return json.loads(data)


def reserve(token, request_id):
    """Return a committed reservation or the prior result. Never hold the lock during I/O."""
    with closing(desktop_access.connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, token)
        db.execute(_TABLE)
        db.execute("CREATE INDEX IF NOT EXISTS script_expiry ON script_results(expires) "
                   "WHERE status='success'")
        now = int(time.time())
        # Erase expired payloads on writes. The small primary-key tombstone never expires.
        db.execute("UPDATE script_results SET status='expired', nonce=NULL, ciphertext=NULL "
                   "WHERE status='success' AND expires<=?", (now,))
        prior = _lookup(db, account, request_id, now)
        if prior is not None:
            return None, prior
        account_settings._cipher()  # Fail before contacting the provider if storage is unavailable.
        db.execute("INSERT INTO script_results(account,request_id,status) VALUES (?,?,'pending')",
                   (account, request_id))
    return (account, request_id), None


def read(token, request_id):
    with closing(desktop_access.connection()) as db, db:
        db.execute("BEGIN")
        account = _account(db, token)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='script_results'").fetchone():
            result = _lookup(db, account, request_id, int(time.time()))
            if result is not None:
                return result
    raise HTTPException(404, "Script result not found")


def finish(ticket, result):
    """Only a successful result or a confirmed failure may replace the pending state."""
    account, request_id = ticket
    if result.get("success") is True:
        result = {**result, "request_id": request_id}
        status = "success"
        expires = int(time.time()) + RETENTION
        nonce = secrets.token_bytes(12)
        data = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ciphertext = account_settings._cipher().encrypt(nonce, data, _aad(account, request_id, expires))
    elif result.get("status") == "failed":
        status = "failed"
        result = failed(request_id)
        expires = nonce = ciphertext = None
    else:
        return pending(request_id)
    with closing(desktop_access.connection()) as db, db:
        changed = db.execute("UPDATE script_results SET status=?,expires=?,nonce=?,ciphertext=? "
                             "WHERE account=? AND request_id=? AND status='pending'",
                             (status, expires, nonce, ciphertext, account, request_id))
        if changed.rowcount != 1:
            return pending(request_id)
    return result
