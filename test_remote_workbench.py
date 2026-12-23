"""Offline route tests using synthetic devices, temporary storage and intercepted push calls."""
import base64
import json
import os
import secrets
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

import desktop_access as access
import main
import remote_workbench as remote

ORIGIN = "https://example.invalid"
A, B = uuid.uuid4().hex, uuid.uuid4().hex
PWA = "/api/remote/"
PC = "/api/desktop/remote/"


class RemoteTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "MUSE_AUTH_DIR": self.temp, "MUSE_OWNER_TOKEN": "old-token",
            "MUSE_GOOGLE_CLIENT_ID": "fixture", "MUSE_GOOGLE_CLIENT_SECRET": "fixture",
            "MUSE_OWNER_EMAIL": "owner@example.invalid", "MUSE_ALLOWED_EMAILS": "user@example.invalid",
            "MUSE_WEB_CLIENT_ID": "gis-fixture",
            "MUSE_SETTINGS_KEY": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }))
        self.enterContext(patch("logging.Logger.handle"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("offline")))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline")))
        self.t = int(time.time())
        self.clock = self.enterContext(patch.object(remote, "time", Mock(time=Mock(return_value=self.t))))
        with closing(access.connection()) as db, db:
            for name in ("owner", "user", "disabled"):
                email = name + "@example.invalid"
                db.execute("INSERT INTO people VALUES (?,?)", (email, "subject-" + name))
                db.execute("INSERT INTO sessions VALUES (?,?,?)",
                           (access.digest("mv1_" + name), email, self.t + 86400))
        self.client = self.browser()
        self.sender = self.enterContext(patch.object(remote, "webpush"))

    def browser(self):
        return self.enterContext(TestClient(main.app, base_url=ORIGIN))

    def call(self, route, body=None, status=200, browser=None, user=None, headers=None):
        client = browser or self.client
        h = {"Origin": ORIGIN, "X-Muse-Remote": "1"} if not user else {"Authorization": "Bearer " + user}
        path = (PC if user else PWA) + route
        resp = (client.get(path, headers=h) if body is None else
                client.post(path, json=body, headers=h if headers is None else headers))
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.headers["cache-control"], "no-store")
        self.assertNotIn("private-detail", resp.text)
        if route == "login" and status == 200:
            for flag in ("Secure", "HttpOnly", "SameSite=strict"):
                self.assertIn(flag, resp.headers["set-cookie"])
            self.assertEqual(resp.json(), {"ok": True})
        return resp.json()

    def poll(self, device=A, results=None, user="mv1_owner", status=200, **extra):
        payload = {"device": device, "results": results or [], "state": {"jobs": [], "history": []},
                   "name": "synthetic-pc", "version": "1.5.72", **extra}
        return self.call("poll", payload, user=user, status=status)

    def code(self, device=A, user="mv1_owner"):
        data = self.call("pair", {"device": device}, user=user)
        self.assertEqual(data["expires"], self.t + 300)
        self.assertRegex(data["code"], "^[0-9]{10}$")
        return data["code"]

    def pair(self, device=A, user="mv1_owner", browser=None):
        self.call("login", {"code": self.code(device, user)}, browser=browser)

    def google(self, browser=None, status=200, **extra):
        claims = {"hd": "example.invalid", "sub": "subject-owner", "email": "owner@example.invalid",
                  "aud": "gis-fixture", "iss": "accounts.google.com", "email_verified": True,
                  "exp": self.t + 400, **extra}
        with patch.object(access.id_token, "verify_oauth2_token", return_value=claims) as verifier:
            self.call("login", {"credential": "private-detail"}, status=status, browser=browser)
            self.assertEqual(verifier.call_args.kwargs["audience"], "gis-fixture")

    def command(self, action="start", args=None, device=A, key=None, **kwargs):
        item = {"device": device, "id": key or uuid.uuid4().hex, "action": action,
                "args": args if args is not None else {"job": "upload"}}
        self.call("command", item, **kwargs)
        return item["id"]

    def test_mobile_shell_and_upload_hold(self):
        response = self.client.get("/mobile/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin-allow-popups")
        self.assertIn("strict-origin-when-cross-origin", response.text)
        self.pair()
        self.poll()
        for op in ("pause", "resume"):
            self.command(op, {"job": "active-upload"})
            self.assertEqual(self.poll()["commands"][0]["action"], op)
            self.assertFalse(self.poll()["commands"])

    def test_pair_first_device_and_revoke(self):
        self.call("devices", status=401)
        self.pair()
        self.assertEqual(self.call("devices")["devices"], [])
        self.poll()
        self.poll(B)
        self.assertEqual([d["id"] for d in self.call("devices")["devices"]], [A])
        self.call("state/" + B, status=404)
        self.command(device=B, status=404)
        self.command()
        token = self.client.cookies.get(remote.COOKIE)
        self.assertEqual(self.client.get("/api/desktop/settings").status_code, 401)
        self.poll(user=token, status=403)
        self.call("revoke", {"device": A}, user="mv1_owner")
        self.call("devices", status=401)
        self.assertFalse(self.poll()["commands"])

    def test_code_used_once_replaced_and_expired(self):
        first, second = self.code(), self.code()
        self.call("login", {"code": first}, 401)
        self.call("login", {"code": second[:5] + " " + second[5:]})
        self.call("login", {"code": second}, 401)
        third = self.code()
        self.clock.time.return_value = self.t + 300
        self.call("login", {"code": third}, 401)
        self.call("logout", {})
        self.call("devices", status=401)

    def test_request_protection_and_throttling(self):
        for headers in ({}, {"Origin": "https://other.invalid", "X-Muse-Remote": "1"}, {"Origin": ORIGIN}):
            self.call("login", {"code": "0000000000"}, status=403, headers=headers)
        for _ in range(12):
            self.call("login", {"code": "0000000000"}, 401)
        self.call("login", {"code": "0000000000"}, 429)
        self.poll(user="old-token", status=403)
        self.poll(user="mv1_disabled", status=403)

    def test_google_binding_scope_and_revocation(self):
        self.google(status=403, sub="other")
        self.google(status=401, aud="other")
        self.google(status=401, email_verified=False)
        self.google(status=401, exp=self.t)
        self.google(status=403, email="disabled@example.invalid", sub="subject-disabled")
        self.google()
        self.poll()
        self.poll(B)
        self.assertEqual(len(self.call("devices")["devices"]), 2)
        self.call("revoke", {"device": A}, user="mv1_owner")
        self.poll(A)
        self.call("state/" + A, status=404)
        self.assertTrue(self.call("state/" + B)["online"])
        self.google()
        self.assertTrue(self.call("state/" + A)["online"])
        with closing(access.connection()) as db, db:
            db.execute("DELETE FROM sessions")
        self.assertEqual(self.call("devices")["devices"], [])

    def test_accounts_and_command_result_session_are_isolated(self):
        self.poll()
        self.poll(user="mv1_user", state={"jobs": [], "history": ["other"]})
        self.pair()
        other, same = self.browser(), self.browser()
        self.pair(user="mv1_user", browser=other)
        self.pair(browser=same)
        self.assertFalse(self.call("state/" + A)["state"]["history"])
        self.assertTrue(self.call("state/" + A, browser=other)["state"]["history"])
        key = self.command()
        self.assertEqual(self.call("result/" + key)["status"], "queued")
        self.assertFalse(self.poll(user="mv1_user")["commands"])
        self.assertEqual(self.poll()["commands"][0]["id"], key)
        self.assertEqual(self.call("result/" + key)["status"], "claimed")
        reply = {"id": key, "ok": True, "message": "synthetic-response", "data": {"page": 1}}
        self.poll(B, [reply])
        self.assertEqual(self.call("result/" + key)["status"], "claimed")
        self.poll(A, [reply])
        self.assertEqual(self.call("result/" + key)["result"]["data"], {"page": 1})
        for browser in (other, same):
            self.assertEqual(self.call("result/" + key, browser=browser), {"status": "unknown"})
        self.command(key=key, browser=same, status=409)
        raw = (Path(self.temp) / "login.sqlite3").read_bytes()
        for value in (b"synthetic-pc", b"synthetic-response", b"mv1_owner", b'"upload"'):
            self.assertNotIn(value, raw)

    def test_claim_is_atomic_even_if_the_response_is_lost(self):
        self.pair()
        self.poll()
        key = self.command()
        self.command(key=key)
        with ThreadPoolExecutor(max_workers=4) as pool:
            got = [job["id"] for resp in pool.map(self.poll, [A] * 4) for job in resp["commands"]]
        self.assertEqual(got, [key])
        self.command(key=key)
        self.assertFalse(self.poll()["commands"])

    def test_offline_and_expired_never_replayed(self):
        self.pair()
        self.poll()
        key = self.command()
        self.clock.time.return_value = self.t + 31
        self.assertFalse(self.call("state/" + A)["online"])
        self.command(status=409)
        self.assertFalse(self.poll()["commands"])
        self.command(key=key)
        self.assertFalse(self.poll()["commands"])
        self.assertEqual(self.call("result/" + key)["status"], "expired")

    def test_whitelist(self):
        self.pair()
        self.poll()
        for action, args in (("exec", {}), ("start", {"job": "admin"}), ("cancel", {"job": "x", "all": True}),
                             ("import", {"ids": ["https://example.invalid"]}),
                             ("phone", {"job": "x", "phone": "y", "control": "reset"}),
                             ("cloud", {"page": True, "query": "", "filter": ""})):
            self.command(action, args, status=400)
        self.assertFalse(self.poll()["commands"])
        for action, args in (("start", {"job": "scripts"}), ("cancel", {"job": "j"}),
                             ("phone", {"job": "j", "phone": "x", "control": "check"}),
                             ("answer", {"job": "j", "prompt": "p", "value": "1,2"}),
                             ("review", {"id": "x", "decision": "pass", "reason": ""}),
                             ("import", {"ids": ["x"]}),
                             *((k, {"page": 1, "query": "", "filter": ""})
                               for k in ("cloud", "earnings", "reviews", "velo"))):
            key = self.command(action, args)
            self.assertEqual(self.poll()["commands"], [{"action": action, "args": args, "id": key}])

    def test_webpush_persistence_filtering_and_alert_scope(self):
        self.pair()
        config = self.call("config")
        self.assertEqual(len(config["vapid"]), 87)
        self.assertEqual(self.call("config"), config)
        public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        keys = {"p256dh": remote._b64(public), "auth": remote._b64(secrets.token_bytes(16))}
        for url in ("http://web.push.apple.com/a", "https://127.0.0.1/push",
                    "https://web.push.apple.com@evil.invalid/push", "https://web.push.apple.com.evil.invalid/a"):
            self.call("subscribe", {"subscription": {"endpoint": url, "keys": keys}}, status=400)
        self.call("subscribe", {"subscription": {"endpoint": "https://web.push.apple.com/fixture", "keys": keys}})
        alert = {"id": "x", "title": "title", "body": "body"}
        self.poll(B, alert=alert)
        self.sender.assert_not_called()
        self.poll(A, alert=alert)
        self.poll(A, alert=alert)
        self.sender.assert_called_once()
        self.assertEqual(json.loads(self.sender.call_args.kwargs["data"]), {"title": "title", "body": "body"})
        self.poll(A, alert={**alert, "id": "y"})
        self.assertEqual(self.sender.call_count, 2)
        with patch.object(remote, "webpush", None):
            self.assertEqual(self.call("config")["vapid"], "")
            self.call("subscribe", {"subscription": {}}, status=503)
