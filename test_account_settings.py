"""Offline API tests with a disposable login database and synthetic sessions."""
import base64
import json
import os
import secrets
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import account_settings as settings
import desktop_access as access

PATH = "/api/desktop/settings"
TEST_VALUE = "synthetic-only-value-not-for-logs"
EMPTY = {"revision": 0, "values": {}}


def test_key():
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "MUSE_AUTH_DIR": self.folder, "MUSE_SETTINGS_KEY": test_key(),
            "MUSE_GOOGLE_CLIENT_ID": "fixture", "MUSE_GOOGLE_CLIENT_SECRET": "fixture",
            "MUSE_OWNER_EMAIL": "owner@example.invalid", "MUSE_OWNER_TOKEN": "legacy",
            "MUSE_ALLOWED_EMAILS": "member@example.invalid",
        }))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("offline")))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline")))
        with closing(access.connection()) as db, db:
            for who in ("owner", "member", "expired", "disabled"):
                email = who + "@example.invalid"
                db.execute("INSERT INTO people VALUES (?,?)", (email, "subject-" + who))
                expiry = int(time.time()) + (-60 if who == "expired" else 600)
                db.execute("INSERT INTO sessions VALUES (?,?,?)",
                           (access.digest("mv1_" + who), email, expiry))
            db.execute("INSERT INTO member_access VALUES ('disabled@example.invalid',0)")
            db.execute("INSERT INTO member_access VALUES ('expired@example.invalid',1)")
        app = FastAPI()
        app.include_router(settings.router)
        self.client = self.enterContext(TestClient(app))

    def request(self, body=None, *, who="owner", status=200, url=PATH, content=None, projects=False):
        headers = {"Authorization": "Bearer mv1_" + who} if who is not None else {}
        if projects:
            headers["X-Muse-Groq-Projects"] = "1"
        if who == "legacy":
            headers["Authorization"] = "Bearer legacy"
        if content is not None:
            result = self.client.put(url, content=content, headers=headers)
        elif body is None:
            result = self.client.get(url, headers=headers)
        else:
            result = self.client.put(url, json=body, headers=headers)
        self.assertEqual(result.status_code, status)
        self.assertEqual(result.headers["cache-control"], "no-store")
        if status != 200:
            self.assertEqual(set(result.json()), {"detail"})
            self.assertNotIn(TEST_VALUE, result.text)
        return result.json()

    def row(self):
        with closing(access.connection()) as db:
            return db.execute("SELECT revision,nonce,ciphertext FROM account_settings "
                              "WHERE subject='subject-owner'").fetchone()

    def execute(self, sql, *params):
        with closing(access.connection()) as db, db:
            db.execute(sql, params)

    def test_roundtrip_isolation_and_full_replacement(self):
        self.assertEqual(self.request(), EMPTY)
        values = {name: TEST_VALUE + " 中文" for name in settings.FIELDS}
        self.assertEqual(len(values), 15)
        result = self.request({"revision": 0, "values": values})
        self.assertEqual(result, {"revision": 1, "values": values})
        self.assertEqual(self.request(), result)
        self.assertEqual(self.request(who="member"), EMPTY)
        other = self.request({"revision": 0, "values": {"r2.endpoint": "example"}}, who="member")
        self.assertEqual(self.request(who="member"), other)
        self.assertEqual(self.request(), result)
        self.assertEqual(self.request({"revision": 1, "values": {}}), {"revision": 2, "values": {}})
        self.assertEqual(self.request(who="member"), other)

    def test_project_roundtrip_legacy_clients_and_removal(self):
        initial = {"groq.api_key": "selected"}
        self.request({"revision": 0, "values": initial})
        self.assertEqual(self.request(projects=True), {"revision": 1, "values": initial})
        raw = json.dumps({"name": "字幕", "others": [["B", TEST_VALUE]]}, ensure_ascii=False)
        full = {**initial, "groq.projects": raw}
        payload = {"revision": 1, "values": full}
        self.request(payload, status=400)  # Old clients cannot write the extension.
        self.assertEqual(self.request(payload, projects=True), {"revision": 2, "values": full})
        self.assertEqual(self.request(), {"revision": 2, "values": initial})
        changed = {"groq.api_key": "replaced", "notion.database_id": "other"}
        self.assertEqual(self.request({"revision": 2, "values": changed}),
                         {"revision": 3, "values": changed})
        self.assertEqual(self.request(projects=True),
                         {"revision": 3, "values": {**changed, "groq.projects": raw}})
        self.assertEqual(self.request({"revision": 3, "values": {}}), {"revision": 4, "values": {}})
        self.assertEqual(self.request(projects=True)["values"], {"groq.projects": raw})
        self.request({"revision": 4, "values": initial}, projects=True)
        self.assertEqual(self.request(projects=True), self.request())
        self.assertEqual(self.request()["values"], initial)

    def test_projects_isolated_encrypted_and_revision_checked(self):
        raw = json.dumps({"name": "synthetic-label-alpha", "others": [["beta", TEST_VALUE]]})
        values = {"groq.projects": raw}
        self.request({"revision": 0, "values": values}, projects=True)
        row = self.row()
        for needle in (TEST_VALUE.encode(), b"synthetic-label-alpha"):
            self.assertNotIn(needle, row[2])
            self.assertNotIn(needle, (Path(self.folder) / "login.sqlite3").read_bytes())
        self.assertEqual(self.request(projects=True, who="member"), EMPTY)
        self.request(projects=True, who="expired", status=403)
        self.request(projects=True, who="disabled", status=403)
        self.request(EMPTY, status=409, projects=True)
        self.request(EMPTY, status=409)
        self.assertEqual(self.row(), row)
        self.assertEqual(self.request(projects=True), {"revision": 1, "values": values})
        self.execute("UPDATE account_settings SET subject='subject-member'")
        self.request(projects=True, who="member", status=503)
        self.request({"revision": 1, "values": {}}, who="member", status=503)

    def test_project_validation_never_echoes_or_replaces(self):
        values = {"groq.projects": json.dumps({"name": "Only", "others": []})}
        self.request({"revision": 0, "values": values}, projects=True)
        row = self.row()
        bad = [None, "{" + TEST_VALUE, "[]", "null", "x" * 4097,
               '{"name":"a","name":"b","others":[]}', '{"name":"a","others":{},"extra":1}',
               '{"name":"a","others":null}', '{"name":1,"others":[]}', '{"name":"a"}',
               '{"name":"a","others":[],"extra":0}', '{"name":"\\ud800","others":[]}']
        bad.extend(json.dumps({"name": n, "others": [["B", TEST_VALUE]]})
                   for n in ("", " ", " B", "B ", "b", "B"))
        bad.extend(json.dumps({"name": "A", "others": other}) for other in (
            ["ab"], [None], [["A"]], [["B", TEST_VALUE, 1]], [["", TEST_VALUE]],
            [["B ", TEST_VALUE]], [["B", ""]], [["B", " key"]], [["B", "key "]],
            [["B", 2]], [[3, TEST_VALUE]], [["Straße", TEST_VALUE], ["STRASSE", "second"]]))
        for invalid in bad:
            self.request({"revision": 1, "values": {"groq.projects": invalid}}, projects=True, status=400)
        self.assertEqual(self.row(), row)
        self.assertEqual(self.request(projects=True)["values"], values)

    def test_legacy_save_with_hidden_projects_over_size_keeps_original(self):
        raw = json.dumps({"name": "A", "others": [["B", "x" * 4000]]})
        full = {"groq.projects": raw}
        self.request({"revision": 0, "values": full}, projects=True)
        row = self.row()
        large = {name: "v" * 4096 for name in sorted(settings.FIELDS)[:7]}
        large["shopee.telegram_chat_id"] = "z" * 800
        self.request({"revision": 1, "values": large}, status=413)
        self.assertEqual(self.row(), row)
        self.assertEqual(self.request(projects=True)["values"], full)

    def test_unauthorized_or_inactive(self):
        for who, code in [(None, 401), ("legacy", 403), ("disabled", 403), ("expired", 403), ("unknown", 403)]:
            for body in (None, EMPTY):
                self.request(body, who=who, status=code)
        self.request(EMPTY, who="member")
        self.execute("INSERT INTO member_access VALUES ('member@example.invalid',0)")
        self.request(who="member", status=403)
        self.request(EMPTY, who="member", status=403)

    def test_stale_and_concurrent_writers(self):
        payload = {"revision": 0, "values": {"r2.bucket_name": TEST_VALUE}}
        def send(_):
            return self.client.put(PATH, headers={"Authorization": "Bearer mv1_owner"}, json=payload).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(send, range(2))), [200, 409])
        original = self.row()
        self.request(EMPTY, status=409)
        self.request({"revision": 8, "values": {}}, status=409)
        self.assertEqual(self.row(), original)
        self.assertEqual(self.request()["values"], payload["values"])

    def test_reject_bad_data_without_echo(self):
        for revision in (-1, 1 << 63, True, 1.0, "0", None):
            self.request({"revision": revision, "values": {}}, status=400)
        for value in (None, [], {}, True, 1, "x" * 4097):
            self.request({"revision": 0, "values": {"sora.api_key": value}}, status=400)
        for doc in ([], {}, {"values": {}}, {"revision": 0, "values": []},
                    {**EMPTY, "subject": TEST_VALUE}, {**EMPTY, "email": TEST_VALUE},
                    {"revision": 0, "values": {"unknown": TEST_VALUE}}):
            self.request(doc, status=400)
        for raw in (b"\xff", b'{"revision":0,"revision":0,"values":{}}',
                    b'{"revision":0,"values":{"r2.endpoint":"\\ud800"}}',
                    b'{"revision":0,"values":{"groq.api_key":"one","groq.api_key":"two"}}',
                    ('{"secret":"' + TEST_VALUE).encode()):
            self.request(content=raw, status=400)
        self.request(url=PATH + "?subject=other", status=400)
        self.request(content=b" " * (settings.MAX_BYTES + 1), status=413)
        self.request({"revision": 0, "values": {n: "x" * 4096 for n in settings.FIELDS}}, status=413)
        self.assertEqual(self.request(), EMPTY)
        self.request({"revision": 0, "values": {"sora.api_key": "x" * 4096}})

    def test_nonplaintext_nonce_and_revision_authentication(self):
        values = {"groq.api_key": TEST_VALUE}
        self.request({"revision": 0, "values": values})
        rev, nonce, ciphertext = self.row()
        self.assertEqual(len(nonce), 12)
        self.assertNotIn(TEST_VALUE.encode(), ciphertext)
        self.assertNotIn(TEST_VALUE.encode(), (Path(self.folder) / "login.sqlite3").read_bytes())
        self.request({"revision": rev, "values": values})
        rev2, nonce2, ciphertext2 = self.row()
        self.assertNotEqual(nonce, nonce2)
        self.assertNotEqual(ciphertext, ciphertext2)
        for column, bad in (("revision", rev2 + 1), ("nonce", b"short"),
                            ("ciphertext", ciphertext2[:-1] + bytes([ciphertext2[-1] ^ 1]))):
            self.execute("UPDATE account_settings SET " + column + "=?", bad)
            changed = self.row()
            self.request(status=503)
            self.request({"revision": changed[0], "values": {}}, status=503)
            self.assertEqual(self.row(), changed)
            self.execute("UPDATE account_settings SET revision=?,nonce=?,ciphertext=?", rev2, nonce2, ciphertext2)
        self.execute("UPDATE account_settings SET subject='subject-member'")
        self.request(who="member", status=503)
        self.request({"revision": rev2, "values": {}}, who="member", status=503)

    def test_wrong_or_missing_key_cannot_erase_data(self):
        self.request({"revision": 0, "values": {"sora.api_key": TEST_VALUE}})
        saved = self.row()
        for key in ("", "not base64", "A" * 44, test_key()):
            with patch.dict(os.environ, {"MUSE_SETTINGS_KEY": key}):
                self.request(status=503)
                self.request({"revision": 1, "values": {}}, status=503)
                self.assertEqual(self.row(), saved)
        self.assertEqual(self.request()["values"]["sora.api_key"], TEST_VALUE)


if __name__ == "__main__":
    unittest.main()
