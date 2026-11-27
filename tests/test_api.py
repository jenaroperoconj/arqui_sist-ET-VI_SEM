import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import closing
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import urlopen
from wsgiref.util import setup_testing_defaults

from model_server import ModelHandler
from shopfast.api import create_app
from shopfast.events import PublishUnavailable, drain_local
from shopfast.model import Recommender


class ApiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "events.sqlite3"
        env = patch.dict(os.environ, {"SHOPFAST_DEMO_ENABLED": "1",
                                      "SHOPFAST_JWT_SECRET": "z" * 32,
                                      "SHOPFAST_EVENT_MODE": "sqlite",
                                      "SHOPFAST_RATE_LIMIT": "180",
                                      "SHOPFAST_SQLITE_PATH": str(self.db),
                                      "SHOPFAST_MODEL_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        catalog = [{"id": f"p{i:03d}", "name": f"Producto {i}", "category": "Audio",
                    "price_clp": 1000, "available": i > 0} for i in range(14)]
        ids = [item["id"] for item in catalog]
        self.model = Recommender({"format_version": 1, "model_version": "unit-test",
                                  "catalog": catalog, "popular_ids": ids[::-1], "mean_rating": 3.0,
                                  "user_bias": {"u001": 0.0}, "item_bias": {},
                                  "user_factors": {"u001": [1.0]},
                                  "item_factors": {pid: [i / 50] for i, pid in enumerate(ids)}})
        self.app = create_app(model=self.model)
        self.token = self.app.tokens.issue_demo("u001")

    def request(self, path, method="GET", body=None, token=None, use_auth=True):
        env = {}
        setup_testing_defaults(env)
        env["PATH_INFO"], _, env["QUERY_STRING"] = path.partition("?")
        env["REQUEST_METHOD"] = method
        if use_auth:
            env["HTTP_AUTHORIZATION"] = "Bearer " + (token or self.token)
        if body is not None:
            payload = json.dumps(body).encode()
            env.update({"wsgi.input": io.BytesIO(payload), "CONTENT_TYPE": "application/json",
                        "CONTENT_LENGTH": str(len(payload))})
        result = []
        blob = b"".join(self.app(env, lambda status, headers: result.append((status, headers))))
        return int(result[0][0].split(" ")[0]), json.loads(blob)

    def click(self):
        return {"event_id": str(uuid.uuid4()), "product_id": "p001", "type": "click",
                "timestamp": "2026-01-12T10:00:00-03:00", "schema_version": 1}

    def test_home_has_ten_available_unique_products(self):
        code, data = self.request("/recommendations/u001")
        ids = [p["id"] for p in data["items"]]
        self.assertEqual(code, 200)
        self.assertEqual(len(set(ids)), 10)
        self.assertNotIn("p000", ids)
        self.assertFalse(data["fallback"])

    def test_product_detail_excludes_viewed_product(self):
        code, data = self.request("/recommendations/u001?context=product&product_id=p013")
        self.assertEqual(code, 200)
        self.assertEqual(len(data["items"]), 5)
        self.assertNotIn("p013", {p["id"] for p in data["items"]})
        self.assertEqual(self.request("/recommendations/u001?context=product")[0], 400)

    def test_unknown_user_uses_popular_products(self):
        token = self.app.tokens.issue_demo("new-user")
        code, data = self.request("/recommendations/new-user", token=token)
        self.assertEqual(code, 200)
        self.assertTrue(data["fallback"])
        self.assertEqual(data["items"][0]["id"], "p013")
        self.assertIsNone(data["items"][0]["score"])

    def test_invalid_event_is_not_enqueued(self):
        event = {**self.click(), "type": "rating", "rating": False}
        self.assertEqual(self.request("/track-interaction", "POST", event)[0], 400)
        self.assertFalse(self.db.exists())

    def test_expired_and_tampered_tokens_are_rejected(self):
        expired = self.app.tokens.issue_demo("u001", -20)
        self.assertEqual(self.request("/recommendations/u001", token=expired)[0], 401)
        self.assertEqual(self.request("/recommendations/u001", token=self.token + "a")[0], 401)
        self.assertEqual(self.request("/api/catalog", use_auth=False)[0], 401)

    def test_ranking_is_bound_to_token_subject(self):
        self.assertEqual(self.request("/recommendations/u002")[0], 403)

    def test_http_model_is_invoked_with_requested_candidates(self):
        service = self.model
        calls = []

        class RecordingModel:
            model_version = "remote-test"

            def predict(self, user_id, candidate_ids):
                calls.append((user_id, candidate_ids))
                response = service.predict(user_id, candidate_ids)
                response["model_version"] = "remote-test"
                return response

        class Handler(ModelHandler):
            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.model = RecordingModel()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{server.server_port}"
                try:
                    with urlopen(base_url + "/ping", timeout=2) as ping:
                        self.assertEqual(ping.status, 200)
                except URLError as exc:
                    if getattr(exc.reason, "winerror", None) == 10013:
                        self.skipTest("El sandbox Windows bloquea TCP en loopback (10013).")
                    raise
                with patch.dict(os.environ, {"SHOPFAST_MODEL_URL": base_url + "/invocations"}):
                    self.app = create_app(model=self.model)
                code, ranked = self.request("/recommendations/u001?context=product&product_id=p009")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(code, 200)
        self.assertEqual(calls[0][0], "u001")
        self.assertNotIn("p009", calls[0][1])
        self.assertEqual(ranked["model_version"], "remote-test")

    def test_http_adapter_serializes_the_inference_contract(self):
        url = "http://model:8080/invocations"
        def respond(request, timeout):
            self.assertEqual(request.full_url, url)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Content-type"), "application/json")
            self.assertGreater(timeout, 0)
            payload = json.loads(request.data)
            self.assertNotIn("p013", payload["candidate_ids"])
            result = self.model.predict(**payload)
            result["model_version"] = "adapter-test"
            return io.BytesIO(json.dumps(result).encode())

        with patch.dict(os.environ, {"SHOPFAST_MODEL_URL": url}):
            self.app = create_app(model=self.model)
        with patch("shopfast.api.urlopen", side_effect=respond) as send:
            code, ranked = self.request("/recommendations/u001?context=product&product_id=p013")
        send.assert_called_once()
        self.assertEqual((code, ranked["model_version"], ranked["fallback"]), (200, "adapter-test", False))

    def test_model_timeout_recovers_or_returns_unavailable(self):
        class Offline:
            def predict(self, user_id, ids):
                raise TimeoutError

        self.app.predictor = Offline()
        code, data = self.request("/recommendations/u001")
        self.assertEqual(code, 200)
        self.assertTrue(data["fallback"])
        self.model.popular_ids.clear()
        self.assertEqual(self.request("/recommendations/u001")[0], 503)

    def test_accepted_event_reaches_real_local_database(self):
        event = {**self.click(), "user_id": "spoofed"}
        code, accepted = self.request("/track-interaction", "POST", event)
        self.assertEqual((code, accepted["event_id"]), (202, event["event_id"]))
        self.assertEqual(drain_local(self.db), 1)
        with closing(sqlite3.connect(self.db)) as conn:
            identity, product = conn.execute("SELECT user_id,product_id FROM interactions").fetchone()
        self.assertEqual((identity, product), ("u001", "p001"))

    def test_redelivered_event_persists_once(self):
        event = self.click()
        for _ in range(2):
            self.assertEqual(self.request("/track-interaction", "POST", event)[0], 202)
        self.assertEqual(drain_local(self.db), 2)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM interactions").fetchone()[0], 1)

    def test_rate_limit_is_applied_per_subject(self):
        with patch.dict(os.environ, {"SHOPFAST_RATE_LIMIT": "1"}), patch("shopfast.api.time.time", return_value=1750000000):
            self.app = create_app(model=self.model)
            self.assertEqual(self.request("/api/catalog")[0], 200)
            self.assertEqual(self.request("/api/catalog")[0], 429)
            token = self.app.tokens.issue_demo("u002")
            self.assertEqual(self.request("/api/catalog", token=token)[0], 200)

    def test_broker_failure_returns_503(self):
        class Disconnected:
            def publish(self, event):
                raise PublishUnavailable

        self.app.publisher = Disconnected()
        self.assertEqual(self.request("/track-interaction", "POST", self.click())[0], 503)
        self.app.publisher = None
        with patch.dict(os.environ, {"SHOPFAST_EVENT_MODE": "disabled"}):
            self.assertEqual(self.request("/track-interaction", "POST", self.click())[0], 503)

    def test_public_demo_cannot_confirm_a_purchase(self):
        self.assertEqual(self.request("/api/session?profile=admin", use_auth=False)[0], 400)
        code, data = self.request("/api/session?profile=u002", use_auth=False)
        self.assertEqual((code, data["user_id"]), (200, "u002"))
        event = {**self.click(), "type": "purchase"}
        self.assertEqual(self.request("/track-interaction", "POST", event, token=data["token"])[0], 403)
        self.assertFalse(self.db.exists())
        with patch.dict(os.environ, {"SHOPFAST_DEMO_ENABLED": "0"}):
            self.app = create_app(model=self.model)
        self.assertEqual(self.request("/api/session", use_auth=False)[0], 404)

    def test_contract_and_readiness_are_public(self):
        status, specification = self.request("/openapi.json", use_auth=False)
        self.assertEqual(status, 200)
        self.assertIn("/track-interaction", specification["paths"])
        self.assertEqual(self.request("/ready", use_auth=False)[0], 200)
        with patch.dict(os.environ, {"SHOPFAST_DEMO_ENABLED": "0", "SHOPFAST_JWT_SECRET": ""}):
            self.app = create_app(model=self.model)
        self.assertEqual(self.request("/ready", use_auth=False)[0], 503)


if __name__ == "__main__":
    unittest.main()
