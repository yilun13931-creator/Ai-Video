"""No network, real keys or persistent user data. Test through the public HTTP routes."""
import base64
import os
import secrets
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import requests
from fastapi.testclient import TestClient

import desktop_access as access
import main
import script_results as results


class ScriptResultsTest(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(tempfile.TemporaryDirectory(dir="."))
        self.enterContext(patch.dict(os.environ, {
            "MUSE_AUTH_DIR": self.root, "MUSE_OWNER_TOKEN": "legacy",
            "MUSE_OWNER_EMAIL": "owner@example.invalid", "MUSE_ALLOWED_EMAILS": "member@example.invalid",
            "MUSE_SETTINGS_KEY": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
            "MUSE_GOOGLE_CLIENT_ID": "fixture", "MUSE_GOOGLE_CLIENT_SECRET": "fixture",
            "MUSE_SHARED_DEFAPI_KEY": "synthetic-provider",
        }))
        self.enterContext(patch("logging.Logger.handle"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("offline")))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline")))
        self.image = self.enterContext(patch("main.requests.get", return_value=Mock(
            headers={"Content-Type": "image/jpeg"}, content=b"synthetic-image")))
        self.provider = self.enterContext(patch("main.requests.post", return_value=Mock(status_code=200)))
        self.provider.return_value.json.return_value = self.answer("synthetic-script")
        with closing(access.connection()) as db, db:
            for name in ("owner", "member", "disabled"):
                email = name + "@example.invalid"
                db.execute("INSERT INTO people VALUES (?,?)", (email, "subject-" + name))
                db.execute("INSERT INTO sessions VALUES (?,?,?)",
                           (access.digest("mv1_" + name), email, int(time.time()) + 600))
            db.execute("INSERT INTO sessions VALUES (?,?,?)",
                       (access.digest("mv1_new"), "owner@example.invalid", int(time.time()) + 600))
            db.execute("INSERT INTO member_access VALUES ('disabled@example.invalid',0)")
        self.client = self.enterContext(TestClient(main.app))
        self.rid = uuid.uuid4().hex

    @staticmethod
    def answer(script):
        return {"choices": [{"message": {"content": script}}]}

    def call(self, method="GET", token="mv1_owner", status=200, legacy=False, **changes):
        headers = {"Authorization": "Bearer " + token} if token else {}
        if method == "GET":
            response = self.client.get("/api/script-results/" + self.rid, headers=headers)
        else:
            body = dict(image_url="https://example.invalid/image", product_name="synthetic-title",
                        duration=8, gemini_api_key="synthetic-personal")
            if not legacy:
                body["request_id"] = self.rid
            response = self.client.post("/api/generate", json={**body, **changes}, headers=headers)
        self.assertEqual(response.status_code, status, response.text)
        if status == 200:
            self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertNotIn("private-detail", response.text)
        return response.json()

    def provider_text(self):
        return self.provider.call_args.kwargs["json"]["messages"][0]["content"][0]["text"]

    def test_duration_uses_corresponding_packaged_prompt(self):
        folder = Path(main.__file__).resolve().parent / "prompts"
        for duration in (8, 15):
            with self.subTest(duration=duration):
                prompt = (folder / f"{duration}s.txt").read_text(encoding="utf-8-sig")
                self.assertTrue(prompt.strip())
                value = self.call("POST", duration=duration, legacy=True)
                self.assertTrue(value["success"])
                self.assertEqual(value["duration"], duration)
                self.assertTrue(self.provider_text().startswith(prompt + "\n\n"))

    def test_prompt_files_are_literal_and_independent(self):
        folder = Path(self.root)
        short = '\n8 秒 "單獨" {product} \\n\n'
        (folder / "8s.txt").write_bytes(short.encode("utf-8-sig"))
        (folder / "15s.txt").write_bytes(b"long\r\n")
        with patch.object(main, "_PROMPTS", folder):
            self.call("POST", duration=8, legacy=True)
            self.assertTrue(self.provider_text().startswith(short + "\n\n"))
            (folder / "15s.txt").write_bytes(b"completely different")
            self.call("POST", duration=8, legacy=True)
            self.assertTrue(self.provider_text().startswith(short + "\n\n"))
            (folder / "8s.txt").unlink()
            response = self.client.post("/api/generate", json={
                "image_url": "https://example.invalid/image", "product_name": "synthetic-title"
            }, headers={"Authorization": "Bearer mv1_owner"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["duration"], 15)
            self.assertTrue(self.provider_text().startswith("completely different\n\n"))

    def test_bad_prompt_is_local_to_one_duration_and_never_submits(self):
        folder = Path(self.root)
        (folder / "15s.txt").write_bytes(b"long")
        with patch.object(main, "_PROMPTS", folder):
            for data in (None, b"   \n", b"\xff"):
                with self.subTest(data=data):
                    if data is not None:
                        (folder / "8s.txt").write_bytes(data)
                    self.rid = uuid.uuid4().hex
                    self.assertEqual(self.call("POST", duration=8), results.failed(self.rid))
                    self.assertEqual(self.call(), results.failed(self.rid))
            self.image.assert_not_called()
            self.provider.assert_not_called()
            self.assertEqual(self.client.get("/mobile/").status_code, 200)
            self.assertEqual(self.client.get("/api/remote/config").status_code, 200)
            self.assertTrue(self.call("POST", duration=15, legacy=True)["success"])
            self.provider.assert_called_once()

    def test_prompt_edit_cannot_rebill_or_hide_a_saved_result(self):
        folder = Path(self.root)
        file = folder / "8s.txt"
        file.write_bytes(b"old")
        with patch.object(main, "_PROMPTS", folder):
            first = self.call("POST", duration=8)
            self.assertTrue(first["success"])
            file.write_bytes(b"new")
            self.assertEqual(self.call("POST", duration=8), first)
            file.unlink()
            self.assertEqual(self.call(), first)
            self.assertEqual(self.call("POST", duration=8), first)
            self.provider.assert_called_once()
            self.image.assert_called_once()

    def test_encrypted_success_and_replay_after_new_session(self):
        self.call(status=404)
        first = self.call("POST")
        self.assertEqual(first, {"success": True, "request_id": self.rid, "duration": 8,
                                 "prompt": "synthetic-script", "mode": "render_defapi_vision"})
        self.assertEqual(self.call(token="mv1_new"), first)
        self.assertEqual(self.call("POST", product_name="changed"), first)
        self.assertEqual((self.provider.call_count, self.image.call_count), (1, 1))
        opts = self.provider.call_args.kwargs
        self.assertEqual(opts["headers"]["Authorization"], "Bearer synthetic-provider")
        self.assertEqual(opts["timeout"][1], 600)
        self.assertFalse(opts["allow_redirects"])
        raw = (Path(self.root) / "login.sqlite3").read_bytes()
        for value in (b"synthetic-script", b"synthetic-title", b"synthetic-provider", b"mv1_owner",
                      b"example.invalid/image", b"synthetic-personal"):
            self.assertNotIn(value, raw)

    def test_accounts_legacy_and_disabled(self):
        self.call("POST")
        for token in ("mv1_member", "legacy"):
            self.call(token=token, status=404)
            self.provider.return_value.json.return_value = self.answer("unique-" + token)
            self.call("POST", token=token)
            self.assertEqual(self.call(token=token)["prompt"], "unique-" + token)
        self.assertEqual(self.provider.call_args.kwargs["headers"]["Authorization"], "Bearer synthetic-personal")
        self.assertEqual(self.call()["prompt"], "synthetic-script")
        for method in ("GET", "POST"):
            self.call(method, token=None, status=401)
            self.call(method, token="mv1_disabled", status=403)
        self.assertEqual(self.provider.call_count, 3)

    def test_old_client_can_still_generate(self):
        data = self.call("POST", token="legacy", legacy=True, duration=15)
        self.assertEqual(data, {"success": True, "prompt": "synthetic-script",
                                "mode": "render_defapi_vision", "duration": 15})
        self.call(status=404)

    def test_parallel_submission_and_read_only_lookup(self):
        entered, release = Event(), Event()

        def hold(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(6))
            return self.provider.return_value

        self.provider.side_effect = hold
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.call, "POST")
            try:
                self.assertTrue(entered.wait(4))
                session = self.client.get("/api/desktop/session", headers={"Authorization": "Bearer mv1_member"})
                self.assertEqual(session.status_code, 200)
                self.assertEqual(self.call(), results.pending(self.rid))
                self.assertEqual(self.call("POST", token="mv1_new"), results.pending(self.rid))
            finally:
                release.set()
            self.assertTrue(first.result()["success"])
        self.assertEqual(self.call(), first.result())
        self.provider.assert_called_once()

    def test_interrupted_worker_leaves_a_durable_reservation(self):
        # Simulate process loss between the committed reservation and a final result.
        _, prior = results.reserve("mv1_owner", self.rid)
        self.assertIsNone(prior)
        self.assertEqual(self.call("POST"), results.pending(self.rid))
        self.assertEqual(self.call(), results.pending(self.rid))
        self.provider.assert_not_called()
        self.image.assert_not_called()

    def test_unknown_acceptance_is_never_retried(self):
        self.provider.side_effect = [requests.ReadTimeout("private-detail"),
                                     requests.ConnectionError("private-detail"),
                                     Mock(status_code=502, text="private-detail"),
                                     Mock(status_code=307, headers={"Location": "https://example.invalid/skip"}),
                                     Mock(status_code=200, json=Mock(return_value={}))]
        for _ in range(5):
            self.rid = uuid.uuid4().hex
            for method in ("POST", "GET", "POST"):
                self.assertEqual(self.call(method), results.pending(self.rid))
        self.assertEqual(self.provider.call_count, 5)

    def test_definitive_refusal_and_image_failure(self):
        self.provider.return_value.status_code = 401
        for _ in range(2):
            self.rid = uuid.uuid4().hex
            for method in ("POST", "GET", "POST"):
                self.assertEqual(self.call(method), results.failed(self.rid))
            self.image.side_effect = requests.ReadTimeout("private-detail")
        self.provider.assert_called_once()

    def test_expired_results_keep_the_duplicate_barrier(self):
        self.call("POST")
        past = int(time.time()) + results.RETENTION + 5
        with patch.object(results, "time", Mock(time=Mock(return_value=past))):
            expired = {**results.pending(self.rid), "expired": True}
            self.assertEqual(self.call(), expired)
            self.assertEqual(self.call("POST"), expired)
        self.assertEqual(self.call(), expired)
        with closing(access.connection()) as db:
            self.assertEqual(db.execute("SELECT nonce,ciphertext FROM script_results").fetchone(), (None, None))
        self.provider.assert_called_once()

    def test_damaged_result_cannot_trigger_a_second_generation(self):
        self.call("POST")
        with closing(access.connection()) as db, db:
            db.execute("UPDATE script_results SET ciphertext=?", (b"private-detail",))
        for method in ("GET", "POST"):
            self.call(method, status=503)
        self.provider.assert_called_once()

    def test_bad_ids_missing_key_and_validation_redaction(self):
        for value in ("a" * 32, "A" * 32, "private-detail", None):
            self.call("POST", request_id=value, status=400)
        self.call("POST", request_id=["private-detail"], status=422)
        with patch.dict(os.environ, {"MUSE_SETTINGS_KEY": ""}):
            self.call("POST", status=503)
        self.call(status=404)
        self.provider.assert_not_called()
        self.image.assert_not_called()
