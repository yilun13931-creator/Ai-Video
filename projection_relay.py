"""One-shot, read-only phone previews. All frames live in the waiting requests.

Single ASGI process, like the existing SQLite-backed desktop service. A miss
on another process times out safely. No frame enters SQLite or the mailbox.
"""
import asyncio
import base64
import binascii
import re
import secrets
import threading
import time
from contextlib import closing

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool


def require(ok):
    if not ok:
        raise HTTPException(400, "投影請求格式不正確")


def identifier(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{32}", value))
    return value


class Shot:
    def __init__(self, scope, sid, view, focus, ttl):
        self.scope, self.sid, self.view, self.focus = scope, sid, view, focus
        self.deadline = time.monotonic() + ttl
        self.ticket = secrets.token_hex(16)
        self.claimed = False
        self.phones = None
        self.ready = asyncio.Event()


class ProjectionRelay:
    # A waiting viewer creates one ticket per refresh. Closing that request
    # cancels its ticket. No repeating capture subscription on the computer.
    phone_timeout = 12.0
    desk_timeout = 4.5

    def __init__(self, router, access, phone, desktop, unpack, parse, cookie, online):
        self.access, self.phone, self.desktop = access, phone, desktop
        self.unpack, self.parse, self.cookie, self.online = unpack, parse, cookie, online
        self.waiting = {}
        self.opening = {}
        self.lock = threading.Lock()
        for path, endpoint in (
            ("/api/remote/projection", self.watch),
            ("/api/remote/projection/stop", self.stop),
            ("/api/desktop/remote/projection/next", self.next_frame),
            ("/api/desktop/remote/projection/frame", self.frame),
        ):
            router.add_api_route(path, endpoint, methods=["POST"], include_in_schema=False)

    def _candidate(self, scope):
        now = time.monotonic()
        with self.lock:
            return next((shot for shot in self.waiting.values()
                         if shot.scope == scope and not shot.claimed and shot.deadline > now), None)

    def requested(self, account, device, parent):
        return self._candidate((account, device, parent)) is not None

    def _authorize(self, device, sid=None, auth=None, opening=False):
        # Read-only authorization. In particular we do not call the command
        # queue's BEGIN IMMEDIATE or its periodic housekeeping on every frame.
        now = int(time.time())
        with closing(self.access.connection()) as db:
            db.execute("BEGIN")
            if sid is not None:
                if not db.execute("SELECT 1 FROM remote_sessions WHERE sid=? AND expires>?",
                                  (sid, now)).fetchone():
                    raise HTTPException(401, "請重新登入")
                account, email, bound, seq = self.phone(db, now, sid)
                if bound is not None and bound != device:
                    raise HTTPException(403, "請選擇已配對的電腦")
                row = db.execute(
                    "SELECT parent,seen,snapshot FROM remote_desktops WHERE account=? AND device=? "
                    "AND revoked_through<? AND parent IN (SELECT key FROM sessions WHERE email=? AND expires>?)",
                    (account, device, seq, email, now)).fetchone()
                if not row:
                    raise HTTPException(403, "請重新選擇或配對電腦")
                parent, seen, blob = row
                if not blob or seen <= now - self.online:
                    raise HTTPException(409, "電腦已離線，請先開啟工作台")
                if opening:
                    version = str(self.unpack(blob, "pc", account, device, seen).get("version", ""))
                    nums = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
                    if not nums or tuple(map(int, nums.groups())) < (1, 5, 147):
                        raise HTTPException(426, "請先將電腦工作台更新至 1.5.147 或更新版本")
            if auth is not None:
                desk_account, desk_parent = self.desktop(db, auth)
                if sid is None:
                    account, parent = desk_account, desk_parent
                    if not db.execute("SELECT 1 FROM remote_desktops WHERE account=? AND device=? AND parent=? "
                                      "AND seen>?", (account, device, parent, now-self.online)).fetchone():
                        raise HTTPException(403, "電腦連線已失效")
                elif (account, parent) != (desk_account, desk_parent):
                    raise HTTPException(403, "電腦連線已變更")
            return account, device, parent

    async def _handle(self, request, fn, names, desktop=False, limit=2048):
        headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        try:
            require(not request.url.query)
            if desktop:
                key = request.headers.get("authorization")
                if not key:
                    raise HTTPException(401, "電腦尚未登入")
            else:
                if (request.headers.get("origin") != "https://" + request.headers.get("host", "")
                        or request.headers.get("x-muse-remote") != "1"):
                    raise HTTPException(403, "請從原本的工作台網頁開啟投影")
                key = self.access.digest(request.cookies.get(self.cookie, ""))
            require(request.headers.get("content-type", "").lower().split(";")[0].strip() == "application/json")
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > limit:
                    raise HTTPException(413, "畫面資料過大")
                raw.extend(chunk)
            try:
                obj = self.parse(raw)
            except (ValueError, RecursionError):
                raise HTTPException(400, "投影請求格式不正確") from None
            del raw
            require(type(obj) is dict and set(obj) == set(names))
            identifier(obj["device"])
            result = await fn(request, key, obj)
            return JSONResponse(result, headers=headers)
        except HTTPException as exc:
            detail = str(exc.detail)
            if detail.isascii():
                detail = "投影暫時無法使用，請重新連線"
            return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=headers)
        except Exception:
            return JSONResponse({"detail": "投影連線中斷，請重新觀看"}, status_code=503, headers=headers)

    async def watch(self, request: Request):
        return await self._handle(request, self._watch, ("device", "view", "focus"))

    async def stop(self, request: Request):
        return await self._handle(request, self._stop, ("device", "view"))

    async def next_frame(self, request: Request):
        return await self._handle(request, self._next, ("device",), True)

    async def frame(self, request: Request):
        return await self._handle(request, self._frame, ("device", "ticket", "phones"), True, 8*1024*1024)

    def _release(self, shot):
        key = (shot.sid, shot.scope[1])
        with self.lock:
            if self.waiting.get(key) is shot:
                del self.waiting[key]
        shot.phones = None
        shot.ready.set()

    async def _watch(self, request, sid, obj):
        device, view, focus = obj["device"], identifier(obj["view"]), obj["focus"]
        if focus != "":
            identifier(focus)
        key = (sid, device)
        # Authorization can finish out of order when the user changes focus.
        marker = (view, object())
        self.opening[key] = marker
        try:
            scope = await run_in_threadpool(self._authorize, device, sid, None, True)
            if await request.is_disconnected() or self.opening.get(key) is not marker:
                raise HTTPException(409, "已停止觀看")
        finally:
            if self.opening.get(key) is marker:
                del self.opening[key]
        shot = Shot(scope, sid, view, focus, self.phone_timeout)
        with self.lock:
            previous = self.waiting.get(key)
            self.waiting[key] = shot
        if previous:
            self._release(previous)
        try:
            while not shot.ready.is_set():
                if await request.is_disconnected():
                    raise HTTPException(409, "已停止觀看")
                if time.monotonic() >= shot.deadline:
                    raise HTTPException(504, "未收到投影畫面，請確認工作台與手機連線後重新觀看")
                try:
                    await asyncio.wait_for(shot.ready.wait(), .15)
                except asyncio.TimeoutError:
                    pass
            if (shot.phones is None or
                    scope != await run_in_threadpool(self._authorize, device, sid) or
                    self.waiting.get(key) is not shot or time.monotonic() >= shot.deadline):
                raise HTTPException(409, "投影連線已結束")
            return {"phones": shot.phones}
        finally:
            self._release(shot)

    async def _stop(self, request, sid, obj):
        view = identifier(obj["view"])
        # Removal can only address this exact browser request and is safe
        # after the login has expired. No image or session data is returned.
        key = (sid, obj["device"])
        opening = self.opening.get(key)
        if opening and opening[0] == view:
            del self.opening[key]
        shot = self.waiting.get(key)
        if shot and shot.view == view:
            self._release(shot)
        return {"ok": True}

    async def _next(self, request, auth, obj):
        device = obj["device"]
        scope = await run_in_threadpool(self._authorize, device, None, auth)
        deadline = time.monotonic() + self.desk_timeout
        while time.monotonic() < deadline and not await request.is_disconnected():
            shot = self._candidate(scope)
            if shot is None:
                await asyncio.sleep(.06)
                continue
            try:
                active = await run_in_threadpool(self._authorize, device, shot.sid, auth)
            except HTTPException:
                self._release(shot)
                raise
            if active != scope:
                self._release(shot)
                break
            if (self.waiting.get((shot.sid, device)) is shot and not shot.claimed
                    and time.monotonic() < shot.deadline):
                shot.claimed = True
                return {"ticket": shot.ticket, "focus": shot.focus}
        return {"ticket": "", "focus": ""}

    async def _frame(self, request, auth, obj):
        device, ticket = obj["device"], identifier(obj["ticket"])
        scope = await run_in_threadpool(self._authorize, device, None, auth)
        shot = next((s for s in self.waiting.values() if s.scope == scope and s.ticket == ticket), None)
        if not shot or not shot.claimed or shot.ready.is_set() or time.monotonic() >= shot.deadline:
            return {"ok": False}
        phones = obj["phones"]
        require(type(phones) is list)
        seen = set()
        for item in phones:
            require(type(item) is dict and set(item) == {"id", "order", "name", "image"})
            phone_id = identifier(item["id"])
            require(phone_id not in seen)
            seen.add(phone_id)
            require(type(item["order"]) is int and item["order"] > 0)
            require(type(item["name"]) is str and len(item["name"]) <= 80)
            image = item["image"]
            require(type(image) is str and len(image) <= 512*1024)
            if image:
                require(not shot.focus or phone_id == shot.focus)
                try:
                    data = base64.b64decode(image, validate=True)
                except (ValueError, binascii.Error):
                    raise HTTPException(400, "投影畫面格式不正確") from None
                require(data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"))
        if self.waiting.get((shot.sid, device)) is not shot or shot.ready.is_set():
            return {"ok": False}
        shot.phones = phones
        shot.ready.set()
        return {"ok": True}
