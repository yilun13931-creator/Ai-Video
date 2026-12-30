"""Opt-in, outbound desktop relay. No desktop credential is ever issued to a browser."""
import base64
import json
import os
import re
import secrets
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

try:
    from pywebpush import webpush
except ImportError:
    webpush = None

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import account_settings
import desktop_access as access
from projection_relay import ProjectionRelay


class MobileFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update({
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
        })
        return response


static = MobileFiles(directory=str(Path(__file__).with_name("mobile")), html=True, check_dir=False)
router = APIRouter()
COOKIE = "__Host-muse-remote"
NO_STORE = {"Cache-Control": "no-store"}


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _seal(obj, *scope):
    nonce = secrets.token_bytes(12)
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    aad = json.dumps(("remote-v1", *scope), separators=(",", ":")).encode("ascii")
    return nonce + account_settings._cipher().encrypt(nonce, data, aad)


def _open(data, *scope):
    aad = json.dumps(("remote-v1", *scope), separators=(",", ":")).encode("ascii")
    return json.loads(account_settings._cipher().decrypt(data[:12], data[12:], aad))


def _google(credential):
    client = os.getenv("MUSE_WEB_CLIENT_ID", "").strip()
    if not client:
        raise HTTPException(503, "未設定網頁 Google 登入，請改用電腦配對碼")
    try:
        claims = access.id_token.verify_oauth2_token(credential, access.GoogleRequest(), audience=client)
        email = claims["email"].strip().lower()
        if (claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com")
                or claims.get("aud") != client or claims.get("azp", client) != client
                or claims.get("email_verified") is not True or not claims.get("sub")
                or int(claims.get("exp", 0)) <= int(time.time())
                or not (email.endswith("@gmail.com") or claims.get("hd"))):
            raise ValueError
        return email, claims["sub"]
    except Exception:
        raise HTTPException(401, "Google 登入失敗") from None


ONLINE = 20
CLAIM_TTL = 30
DATA_TTL = 600
PAIR_TTL = 300
DEVICE = re.compile(r"[a-f0-9]{32}")
COMMAND = re.compile(r"[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}")
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS remote_desktops(
        account TEXT, device TEXT, parent TEXT, seen INTEGER DEFAULT 0, snapshot BLOB,
        alert TEXT, revoked_through INTEGER DEFAULT 0, PRIMARY KEY(account,device))""",
    """CREATE TABLE IF NOT EXISTS remote_pair(
        account TEXT, device TEXT, code TEXT UNIQUE, expires INTEGER, parent TEXT,
        PRIMARY KEY(account,device))""",
    """CREATE TABLE IF NOT EXISTS remote_sessions(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT UNIQUE, account TEXT, email TEXT,
        device TEXT, parent TEXT, expires INTEGER, endpoint TEXT, subscription BLOB)""",
    """CREATE TABLE IF NOT EXISTS remote_commands(
        account TEXT, device TEXT, sid TEXT, id TEXT, created INTEGER,
        claimed INTEGER, task BLOB, result BLOB, PRIMARY KEY(account,id))""",
    "CREATE INDEX IF NOT EXISTS remote_queue ON remote_commands(account,device,created) WHERE task IS NOT NULL",
    "CREATE TABLE IF NOT EXISTS remote_throttle(bucket TEXT PRIMARY KEY, expires INTEGER, attempts INTEGER)",
    "CREATE TABLE IF NOT EXISTS remote_keys(name TEXT PRIMARY KEY, value BLOB)",
)


@contextmanager
def _db():
    # Every command claim and every one-time code consumption commits before the HTTP response.
    with closing(access.connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for sql in _SCHEMA:
            db.execute(sql)
        now = int(time.time())
        db.execute("DELETE FROM remote_throttle WHERE expires<=?", (now,))
        db.execute("DELETE FROM remote_sessions WHERE expires<=?", (now,))
        db.execute("DELETE FROM remote_pair WHERE expires<=?", (now,))
        db.execute("UPDATE remote_desktops SET snapshot=NULL WHERE seen<=? AND snapshot IS NOT NULL",
                   (now - DATA_TTL,))
        db.execute("UPDATE remote_commands SET task=NULL WHERE created<=? AND task IS NOT NULL",
                   (now - CLAIM_TTL,))
        db.execute("UPDATE remote_commands SET result=NULL WHERE created<=? AND result IS NOT NULL",
                   (now - DATA_TTL,))
        db.execute("DELETE FROM remote_commands WHERE created<=?", (now - access.TTL,))
        yield db, now


def _account(db, email, expected=None):
    row = db.execute("SELECT subject FROM people WHERE email=?", (email,)).fetchone()
    if (not access.configured() or not row or not row[0] or not access.admitted(db, email)
            or (expected is not None and row[0] != expected)):
        raise HTTPException(403, "此 Google 帳號尚未在電腦完成登入或已停用")
    return access.digest("remote:" + row[0])


def _desktop(db, auth):
    token = access.bearer(auth)
    if access.owner(token):
        raise HTTPException(403)
    email, _ = access.current_user(db, token)
    return _account(db, email), access.digest(token)


def _check(ok):
    if not ok:
        raise HTTPException(400, "請求格式不正確")


def _shape(obj, required, optional=()):
    _check(type(obj) is dict and set(required) <= obj.keys() <= set(required).union(optional))


def _text(value, n=256, empty=False):
    _check(isinstance(value, str) and len(value) <= n and (empty or value.strip()) and "\x00" not in value)
    return value


def _device(value):
    _check(DEVICE.fullmatch(_text(value, 32)))
    return value


def _command(value):
    _check(COMMAND.fullmatch(_text(value, 32)))
    return value


def _throttle(ip):
    # Count failed attempts too. Do not trust client-supplied forwarding headers.
    with _db() as (db, now):
        for key, limit in ((access.digest("ip:" + ip), 12), ("all", 100)):
            db.execute("INSERT INTO remote_throttle VALUES(?,?,1) ON CONFLICT(bucket) DO UPDATE "
                       "SET attempts=attempts+1", (key, now + 60))
            if db.execute("SELECT attempts FROM remote_throttle WHERE bucket=?", (key,)).fetchone()[0] > limit:
                raise HTTPException(429, "嘗試次數過多，請稍後再試")


def _pair(db, now, account, parent, device):
    # Reissuing replaces the previous code. Only the hash is kept on the server.
    code = f"{secrets.randbelow(10**10):010d}"
    db.execute("INSERT INTO remote_pair VALUES(?,?,?,?,?) ON CONFLICT(account,device) DO UPDATE "
               "SET code=excluded.code,expires=excluded.expires,parent=excluded.parent",
               (account, device, access.digest("pair:" + code), now + PAIR_TTL, parent))
    return {"code": code, "expires": now + PAIR_TTL}


def _login(body, ip, old_sid):
    _throttle(ip)
    if body.keys() == {"credential"}:
        email, sub = _google(_text(body["credential"], 8192))
        code = None
    else:
        _shape(body, ("code",))
        code = re.sub(r"[- ]", "", _text(body["code"], 24))
        _check(re.fullmatch(r"[0-9]{10}", code))
    raw = secrets.token_urlsafe(40)
    with _db() as (db, now):
        parent = device = None
        if code is None:
            account = _account(db, email, sub)
        else:
            digest = access.digest("pair:" + code)
            row = db.execute("SELECT p.account,p.device,p.parent,s.email FROM remote_pair p "
                             "JOIN sessions s ON s.key=p.parent WHERE p.code=? AND s.expires>?",
                             (digest, now)).fetchone()
            if not row:
                raise HTTPException(401, "配對碼無效或已到期，請從電腦重新取得")
            account, device, parent, email = row
            if account != _account(db, email):
                raise HTTPException(403)
            db.execute("DELETE FROM remote_pair WHERE code=?", (digest,))
        db.execute("DELETE FROM remote_sessions WHERE sid=?", (old_sid,))
        db.execute("INSERT INTO remote_sessions(sid,account,email,device,parent,expires) VALUES(?,?,?,?,?,?)",
                   (access.digest(raw), account, email, device, parent, now + access.TTL))
    return raw


def _phone(db, now, sid):
    row = db.execute("SELECT account,email,device,seq FROM remote_sessions WHERE sid=? "
                     "AND (parent IS NULL OR parent IN (SELECT key FROM sessions WHERE expires>?))",
                     (sid, now)).fetchone()
    if not row or row[0] != _account(db, row[1]):
        raise HTTPException(401, "請重新登入")
    return row


def _revoke(db, account, device):
    scope = (account, device)
    db.execute("DELETE FROM remote_pair WHERE account=? AND device=?", scope)
    db.execute("DELETE FROM remote_sessions WHERE account=? AND device=?", scope)
    db.execute("UPDATE remote_commands SET task=NULL,result=NULL WHERE account=? AND device=?", scope)
    # Keep the revocation boundary when polling resumes. An old Google login must sign in again.
    db.execute("UPDATE remote_desktops SET snapshot=NULL,seen=0,alert=NULL,parent=NULL,"
               "revoked_through=(SELECT COALESCE(MAX(seq),0) FROM remote_sessions) "
               "WHERE account=? AND device=?", scope)
    return {"ok": True}


def _devices(db, now, who, target=None):
    account, email, device, seq = who
    rows = db.execute("SELECT device,seen,snapshot FROM remote_desktops WHERE account=? AND seen>0 "
                      "AND revoked_through<? AND (? IS NULL OR device=?) AND (? IS NULL OR device=?) "
                      "AND parent IN (SELECT key FROM sessions WHERE expires>? AND email=?) "
                      "ORDER BY seen DESC", (account, seq, device, device, target, target, now, email))
    devices = []
    for key, seen, blob in rows:
        info = _open(blob, "pc", account, key, seen) if blob else {}
        online = seen > now - ONLINE
        if target:
            return {"online": online, "seen": seen, "state": info.get("state", {"jobs": [], "history": []})}
        devices.append({"id": key, "name": info.get("name", "離線電腦"), "version": info.get("version", ""),
                        "online": online, "seen": seen})
    if target:
        raise HTTPException(404, "找不到這台電腦")
    return {"devices": devices, "email": email}


def _validate(action, args):
    if action == "start":
        _shape(args, ("job",))
        _check(args["job"] in ("scripts", "batch", "single", "captions", "upload"))
    elif action == "produce_list":
        _shape(args, (), ("cursor",))
        if "cursor" in args:
            _check(isinstance(args["cursor"], str) and re.fullmatch("[0-9a-f]{32}", args["cursor"]))
    elif action == "produce_plan":
        # Selection only. The desktop creates its own quote and awaits a separate answer.
        _shape(args, ("ids", "mode", "duration", "stages"))
        ids, steps = args["ids"], args["stages"]
        _check(type(ids) is list and ids and all(
            isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key) for key in ids))
        _check(len(set(ids)) == len(ids))
        _check(args["mode"] in ("auto", "staged") and type(args["duration"]) is int
               and args["duration"] in (8, 15))
        names = ("script", "video", "caption")
        _check(type(steps) is list and steps and all(s in names for s in steps)
               and len(set(steps)) == len(steps))
        _check(args["mode"] == "staged" or len(steps) == len(names))
    elif action == "answer":
        _shape(args, ("job", "prompt", "value"))
        _text(args["job"])
        _text(args["prompt"])
        _text(args["value"], 4096, True)
    elif action in ("cancel","pause","resume"):
        _shape(args, ("job",))
        _text(args["job"])
    elif action == "phone":
        _shape(args, ("job", "phone", "control"))
        _text(args["job"])
        _text(args["phone"])
        _check(args["control"] in ("check", "resume", "end"))
    elif action in ("cloud", "earnings", "reviews", "velo"):
        _shape(args, ("page", "query", "filter"))
        _check(type(args["page"]) is int and 1 <= args["page"] < 2**31)
        _text(args["query"], 512, True)
        _text(args["filter"], 256, True)
    elif action == "review":
        _shape(args, ("id", "decision", "reason"))
        _check("://" not in _text(args["id"]) and args["decision"] in ("pass", "report"))
        _text(args["reason"], 512, True)
    elif action == "import":
        _shape(args, ("ids",))
        _check(type(args["ids"]) is list and args["ids"])
        for item in args["ids"]:
            _check("://" not in _text(item))
    else:
        raise HTTPException(400, "不支援這項操作")


def _enqueue(db, now, who, sid, body):
    _shape(body, ("device", "id", "action", "args"))
    device, key = _device(body["device"]), _command(body["id"])
    _validate(body["action"], body["args"])
    account = who[0]
    row = db.execute("SELECT device,sid FROM remote_commands WHERE account=? AND id=?",
                     (account, key)).fetchone()
    if row:
        if row != (device, sid):
            raise HTTPException(409, "操作編號已使用")
        return {"ok": True}
    if not _devices(db, now, who, device)["online"]:
        raise HTTPException(409, "電腦已離線，操作沒有送出")
    task = _seal({k: body[k] for k in ("id", "action", "args")}, "task", account, device, sid, key, now)
    db.execute("INSERT INTO remote_commands(account,device,sid,id,created,task) VALUES(?,?,?,?,?,?)",
               (account, device, sid, key, now, task))
    return {"ok": True}


def _result(db, now, account, sid, key):
    row = db.execute("SELECT device,created,claimed,result FROM remote_commands "
                     "WHERE account=? AND sid=? AND id=?", (account, sid, key)).fetchone()
    if row is None:
        return {"status": "unknown"}
    device, created, claimed, blob = row
    if blob:
        return {"status": "done", "result": _open(blob, "result", account, device, sid, key, created)}
    if created <= now - (DATA_TTL if claimed else CLAIM_TTL):
        return {"status": "expired"}
    return {"status": "claimed" if claimed else "queued"}


def _complete(db, now, account, device, result):
    _shape(result, ("id", "ok", "message"), ("data",))
    key = _command(result["id"])
    _check(type(result["ok"]) is bool and type(result.get("data", {})) is dict)
    _text(result["message"], 4096, True)
    row = db.execute("SELECT sid,created FROM remote_commands WHERE account=? AND device=? AND id=? "
                     "AND claimed IS NOT NULL AND result IS NULL AND created>?",
                     (account, device, key, now - DATA_TTL)).fetchone()
    if row:
        sid, created = row
        data = _seal({k: v for k, v in result.items() if k != "id"},
                     "result", account, device, sid, key, created)
        db.execute("UPDATE remote_commands SET result=? WHERE account=? AND id=?", (data, account, key))


def _claim(db, now, account, device):
    # A lost poll response cannot double-execute. In one transaction read then destroy one envelope.
    row = db.execute("SELECT c.sid,c.id,c.created,c.task FROM remote_commands c "
                     "JOIN remote_sessions s ON s.sid=c.sid AND s.account=c.account "
                     "WHERE c.account=? AND c.device=? AND c.task IS NOT NULL AND c.claimed IS NULL "
                     "AND (s.parent IS NULL OR s.parent IN (SELECT key FROM sessions WHERE expires>?)) "
                     "ORDER BY c.created,c.rowid LIMIT 1", (account, device, now)).fetchone()
    if not row:
        return []
    sid, key, created, blob = row
    item = _open(blob, "task", account, device, sid, key, created)
    db.execute("UPDATE remote_commands SET task=NULL,claimed=? WHERE account=? AND id=?", (now, account, key))
    return [item]


def _poll(db, now, account, parent, body, tasks):
    _shape(body, ("device", "name", "version", "state", "results"), ("alert",))
    device = _device(body["device"])
    _text(body["name"])
    _text(body["version"], 64)
    _check(type(body["state"]) is dict and type(body["results"]) is list)
    blob = _seal({k: body[k] for k in ("name", "version", "state")}, "pc", account, device, now)
    db.execute("INSERT INTO remote_desktops(account,device,parent,seen,snapshot) VALUES(?,?,?,?,?) "
               "ON CONFLICT(account,device) DO UPDATE SET parent=excluded.parent,seen=excluded.seen,"
               "snapshot=excluded.snapshot", (account, device, parent, now, blob))
    for result in body["results"]:
        _complete(db, now, account, device, result)
    alert = body.get("alert")
    if alert is not None:
        _shape(alert, ("id", "title", "body"))
        tag = access.digest(_text(alert["id"]))
        _text(alert["title"], 200)
        _text(alert["body"], 512)
        fresh = db.execute("UPDATE remote_desktops SET alert=? WHERE account=? AND device=? AND alert IS NOT ?",
                           (tag, account, device, tag))
        if fresh.rowcount:
            tasks.add_task(_notify, account, device, {"title": alert["title"], "body": alert["body"]})
    result = {"commands": _claim(db, now, account, device)}
    if projection.requested(account, device, parent):
        result["projection"] = True
    return result


def _vapid(db):
    row = db.execute("SELECT value FROM remote_keys WHERE name='vapid'").fetchone()
    if row:
        secret = _open(row[0], "vapid")
        raw = base64.urlsafe_b64decode(secret + "===")
        key = serialization.load_der_private_key(raw, password=None)
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        secret = _b64(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        db.execute("INSERT INTO remote_keys VALUES('vapid',?)", (_seal(secret, "vapid"),))
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64(public), secret


def _config():
    public = ""
    if webpush is not None:
        try:
            with _db() as (db, _):
                public = _vapid(db)[0]
        except Exception:
            public = ""
    return {"client_id": os.getenv("MUSE_WEB_CLIENT_ID", "").strip(), "vapid": public}


def _subscription(item):
    _shape(item, ("endpoint", "keys"), ("expirationTime",))
    _shape(item["keys"], ("p256dh", "auth"))
    endpoint = _text(item["endpoint"], 2048)
    try:
        url = urlsplit(endpoint)
        # No arbitrary URLs, custom ports, userinfo, IP literals, redirects or proxy target overrides.
        valid = (url.netloc in ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com")
                 or re.fullmatch(r"[a-z0-9-]+\.notify\.windows\.com", url.netloc))
        _check(valid and url.scheme == "https" and endpoint.isascii() and not url.fragment
               and len(url.path) > 1 and not re.search(r"[\x00-\x20\\\x7f]", endpoint))
        keys = item["keys"]
        for name, size in (("p256dh", 65), ("auth", 16)):
            value = _text(keys[name], 128)
            raw = base64.urlsafe_b64decode(value + "===")
            _check(len(raw) == size and _b64(raw) == value)
            if name == "p256dh":
                ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError:
        raise HTTPException(400, "推播訂閱格式不正確") from None
    return {"endpoint": endpoint, "keys": keys}


def _subscribe(db, account, sid, body):
    _shape(body, ("subscription",))
    if webpush is None:
        raise HTTPException(503, "推播服務尚未啟用")
    item = _subscription(body["subscription"])
    _vapid(db)
    tag = access.digest(item["endpoint"])
    db.execute("UPDATE remote_sessions SET endpoint=NULL,subscription=NULL WHERE endpoint=?", (tag,))
    db.execute("UPDATE remote_sessions SET endpoint=?,subscription=? WHERE sid=?",
               (tag, _seal(item, "push", account, sid), sid))
    return {"ok": True}


class _DirectPush(requests.Session):
    def request(self, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(*args, **kwargs)


# RFC 8292 allows a contact HTTPS URI. py-vapid's default checks for
# mailto only. Supply our fixed public service URI, never a user's email.
PUSH_CONTACT = "https://muse-prompt-api-production.up.railway.app/mobile/"


def _push_key(private):
    from py_vapid import Vapid
    signer = Vapid.from_string(private)
    signer.conf = dict(signer.conf or {}, **{"no-strict": True})
    return signer


def _notify(account, device, message):
    """An optional post-response task. Never hold the database lock during network I/O."""
    if webpush is None:
        return
    try:
        with _db() as (db, now):
            rows = db.execute("SELECT s.sid,s.endpoint,s.subscription FROM remote_sessions s "
                              "JOIN remote_desktops d ON s.account=d.account "
                              "WHERE s.account=? AND d.device=? AND d.seen>0 AND s.seq>d.revoked_through "
                              "AND (s.device IS NULL OR s.device=d.device) AND s.subscription IS NOT NULL "
                              "AND (s.parent IS NULL OR s.parent IN (SELECT key FROM sessions WHERE expires>?))",
                              (account, device, now)).fetchall()
            if not rows:
                return
            private = _vapid(db)[1]
        signer = _push_key(private)
        for sid, tag, blob in rows:
            try:
                item = _subscription(_open(blob, "push", account, sid))
                with _DirectPush() as http:
                    webpush(subscription_info=item, data=json.dumps(message, ensure_ascii=False),
                            vapid_private_key=signer, vapid_claims={"sub": PUSH_CONTACT},
                            ttl=300, timeout=8, requests_session=http)
            except Exception as exc:
                if getattr(getattr(exc, "response", None), "status_code", None) in (404, 410):
                    with _db() as (db, _):
                        db.execute("UPDATE remote_sessions SET subscription=NULL,endpoint=NULL "
                                   "WHERE sid=? AND endpoint=?", (sid, tag))
    except Exception:
        # A push failure must not invalidate a successful command receipt or log subscription details.
        return


def _execute(op, body, target, auth, sid, ip, tasks):
    if op == "config":
        return _config(), None
    if op == "login":
        return {"ok": True}, _login(body, ip, sid)
    with _db() as (db, now):
        if op in ("poll", "pair", "revoke"):
            account, parent = _desktop(db, auth)
            if op == "poll":
                return _poll(db, now, account, parent, body, tasks), None
            _shape(body, ("device",))
            device = _device(body["device"])
            if op == "pair":
                return _pair(db, now, account, parent, device), None
            return _revoke(db, account, device), None
        if op == "logout":
            _shape(body, ())
            db.execute("DELETE FROM remote_sessions WHERE sid=?", (sid,))
            return {"ok": True}, None
        who = _phone(db, now, sid)
        if op == "devices":
            return _devices(db, now, who), None
        if op == "state":
            return _devices(db, now, who, _device(target)), None
        if op == "command":
            return _enqueue(db, now, who, sid, body), None
        if op == "result":
            return _result(db, now, who[0], sid, _command(target)), None
        if op == "subscribe":
            return _subscribe(db, who[0], sid, body), None
    raise HTTPException(404)


async def _handle(op, request, target=None, tasks=None):
    try:
        desktop = op in ("poll", "pair", "revoke")
        _check(not request.url.query)
        if not desktop:
            origin = request.headers.get("origin")
            if ((origin is not None and origin != "https://" + request.headers.get("host", ""))
                    or (request.method == "POST" and (not origin or request.headers.get("x-muse-remote") != "1"))):
                raise HTTPException(403, "請從原本的工作台網頁操作")
        body = {}
        if request.method == "POST":
            _check(request.headers.get("content-type", "").lower().split(";")[0].strip() == "application/json")
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > (2 * 1024 * 1024 if desktop else 128 * 1024):
                    raise HTTPException(413, "內容過大")
                raw.extend(chunk)
            try:
                body = account_settings._json(raw)
                _check(type(body) is dict)
                json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (ValueError, RecursionError):
                raise HTTPException(400, "請求格式不正確") from None
        ip = request.client.host if request.client else "-"
        sid = access.digest(request.cookies.get(COOKIE, ""))
        data, raw_session = await run_in_threadpool(
            _execute, op, body, target, request.headers.get("authorization"), sid, ip, tasks)
        response = JSONResponse(data, headers=NO_STORE)
        if raw_session is not None:
            response.set_cookie(COOKIE, raw_session, max_age=access.TTL, path="/",
                                httponly=True, secure=True, samesite="strict")
        elif op == "logout":
            response.delete_cookie(COOKIE, path="/", httponly=True, secure=True, samesite="strict")
        return response
    except HTTPException as exc:
        detail = str(exc.detail)
        if detail.isascii():
            detail = {401: "請重新登入", 403: "帳號未獲授權", 404: "找不到指定項目"}.get(
                exc.status_code, "請求格式不正確")
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=NO_STORE)
    except Exception:
        return JSONResponse({"detail": "遠端服務暫時無法使用"}, status_code=503, headers=NO_STORE)


@router.post("/api/desktop/remote/poll")
async def poll(request: Request, tasks: BackgroundTasks):
    return await _handle("poll", request, tasks=tasks)


@router.post("/api/desktop/remote/pair")
async def pair(request: Request):
    return await _handle("pair", request)


@router.post("/api/desktop/remote/revoke")
async def revoke(request: Request):
    return await _handle("revoke", request)


@router.get("/api/remote/config")
async def config(request: Request):
    return await _handle("config", request)


@router.post("/api/remote/login")
async def login(request: Request):
    return await _handle("login", request)


@router.post("/api/remote/logout")
async def logout(request: Request):
    return await _handle("logout", request)


@router.get("/api/remote/devices")
async def devices(request: Request):
    return await _handle("devices", request)


@router.get("/api/remote/state/{id}")
async def state(id: str, request: Request):
    return await _handle("state", request, id)


@router.post("/api/remote/command")
async def command(request: Request):
    return await _handle("command", request)


@router.get("/api/remote/result/{id}")
async def result(id: str, request: Request):
    return await _handle("result", request, id)


@router.post("/api/remote/subscribe")
async def subscribe(request: Request):
    return await _handle("subscribe", request)


projection = ProjectionRelay(router, access, _phone, _desktop, _open, account_settings._json, COOKIE, ONLINE)
