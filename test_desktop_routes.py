"""Smoke-test the same FastAPI app as Railway, without making network calls."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import main


class DesktopRoutes(unittest.TestCase):
    def test_all_routes_present_once(self):
        prefix = "/api/desktop/"
        routes = [(verb, route.path[len(prefix):]) for route in main.app.routes
                  if route.path.startswith(prefix) for verb in route.methods]
        for spec in ("GET session", "GET config", "POST exchange", "POST logout",
                     "GET members", "POST members", "GET settings", "PUT settings",
                     "GET releases/latest", "POST releases/prepare", "POST releases/publish"):
            with self.subTest(spec=spec):
                self.assertEqual(routes.count(tuple(spec.split())), 1)

    def test_login_dependencies_are_mounted_and_protected(self):
        with TestClient(main.app) as client, patch("desktop_updates.storage") as storage:
            for path in ("session", "settings", "releases/latest"):
                with self.subTest(path=path):
                    self.assertEqual(client.get("/api/desktop/" + path).status_code, 401)
            for path in ("releases/prepare", "releases/publish"):
                self.assertEqual(client.post("/api/desktop/" + path, json={}).status_code, 401)
            storage.assert_not_called()
