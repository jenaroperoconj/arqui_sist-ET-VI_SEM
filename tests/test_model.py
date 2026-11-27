import http.client
import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from model_server import ModelHandler
from shopfast.model import Recommender


ARTIFACTS = Path(__file__).resolve().parents[1] / "artifacts"


class RecommenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = Recommender.load(ARTIFACTS / "model.json")

    def test_only_unique_available_candidates_are_returned(self):
        result = self.model.predict("u001", ["p001", "p002", "p001", "p032", "unknown"])
        ids = [x["product_id"] for x in result["scores"]]
        self.assertCountEqual(ids, ["p001", "p002"])
        self.assertFalse(result["fallback"])
        self.assertEqual(result["model_version"], self.model.model_version)

    def test_cold_start_follows_popularity(self):
        candidates = list(reversed(self.model.popular_ids))
        result = self.model.predict("cliente-sin-historial", candidates)
        self.assertTrue(result["fallback"])
        self.assertEqual([x["product_id"] for x in result["scores"]], self.model.popular_ids)

    def test_known_users_receive_personalized_rankings(self):
        candidates = self.model.popular_ids
        u1 = self.model.predict("u001", candidates)["scores"]
        u2 = self.model.predict("u002", candidates)["scores"]
        self.assertNotEqual([x["product_id"] for x in u1[:5]], [x["product_id"] for x in u2[:5]])

    def test_invalid_candidates_rejected(self):
        for candidates in ["p001", [1], None, [None]]:
            with self.subTest(candidates=candidates), self.assertRaises(ValueError):
                self.model.predict("u001", candidates)

    def test_evaluation_cold_cohort_matches_popularity_and_counts_all_pairs(self):
        report = json.loads((ARTIFACTS / "evaluation.json").read_text(encoding="utf-8"))
        self.assertEqual(report["model_version"], self.model.model_version)
        for k in ("top5", "top10"):
            cold = report["test"][k]["cold"]
            self.assertGreater(cold["popularity"]["queries"], 0)
            self.assertEqual(cold["popularity"], cold["svd_with_fallback"])
            all_queries = report["test"][k]["all"]["svd_with_fallback"]
            self.assertEqual(sum(all_queries["confusion"].values()), all_queries["eligible_pairs"])


class ModelHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = Recommender.load(ARTIFACTS / "model.json")

    def request(self, method, path, data=None):
        payload = (data or "").encode()
        head = (f"{method} {path} HTTP/1.0\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n\r\n").encode()
        raw_response = io.BytesIO()
        connection = SimpleNamespace(makefile=lambda *args: io.BytesIO(head + payload),
                                     sendall=raw_response.write)
        ModelHandler(connection, ("127.0.0.1", 0), SimpleNamespace(model=self.model))
        headers, body = raw_response.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), json.loads(body)

    def test_ping_reports_loaded_model(self):
        status, body = self.request("GET", "/ping")
        self.assertEqual(status, 200)
        self.assertEqual(body["model_version"], self.model.model_version)

    def test_invocation_matches_loaded_model(self):
        query = {"user_id": "u001", "candidate_ids": ["p001", "p002"]}
        status, result = self.request("POST", "/invocations", json.dumps(query))
        self.assertEqual(status, 200)
        self.assertEqual(result, self.model.predict(**query))

    def test_invalid_invocation_returns_400(self):
        status, result = self.request("POST", "/invocations", '{"candidate_ids": ["p001"]}')
        self.assertEqual(status, 400)
        self.assertIn("error", result)

    def test_tcp_ping(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
            server.model = self.model
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = http.client.HTTPConnection(*server.server_address, timeout=3)
            try:
                try:
                    client.request("GET", "/ping")
                except PermissionError as exc:
                    self.skipTest(f"Conexión TCP local bloqueada por el entorno: {exc}")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["model_version"], self.model.model_version)
            finally:
                client.close()
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
