"""Run the documented warm-up and measurement from the project root."""
import itertools
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from locust import HttpUser, constant_throughput, events, task
from locust.exception import StopUser


# Keep only ranking samples. Authentication has a separate row in Locust's CSV.
_rankings = []
_timer = None
_started = None


@events.test_start.add_listener
def begin_measurement(environment, **kwargs):
    global _timer, _started
    _rankings.clear()
    _started = datetime.now(timezone.utc).isoformat()
    _timer = time.monotonic()


@events.request.add_listener
def collect_ranking(name, response_time, exception, **kwargs):
    if os.getenv("SHOPFAST_LOCUST_REPORT") and name in {"ranking/home", "ranking/product"}:
        _rankings.append((name, float(response_time), exception is not None))


def ranking_metrics(samples, elapsed):
    if not samples:
        return {"requests": 0, "errors": 0}
    times = sorted(sample[1] for sample in samples)
    errors = sum(sample[2] for sample in samples)
    return {"requests": len(samples), "errors": errors, "error_percent": 100 * errors / len(samples),
            "throughput_rps": len(samples) / elapsed,
            "latency_ms": {f"p{p}": times[math.ceil(p * len(times) / 100) - 1] for p in (50, 95, 99)}}


@events.test_stop.add_listener
def save_measurement(environment, **kwargs):
    destination = os.getenv("SHOPFAST_LOCUST_REPORT")
    if destination and _timer is not None:
        elapsed = time.monotonic() - _timer
        report = {"started_utc": _started, "finished_utc": datetime.now(timezone.utc).isoformat(),
                  "elapsed_s": elapsed, "percentile_method": "nearest rank, individual Locust HTTP responses",
                  "overall": ranking_metrics(_rankings, elapsed),
                  "by_context": {name: ranking_metrics([r for r in _rankings if r[0] == name], elapsed)
                                 for name in ("ranking/home", "ranking/product")}}
        Path(destination).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


class ShopFastClient(HttpUser):
    host = "http://127.0.0.1:8000"
    wait_time = constant_throughput(1)
    users = itertools.count()

    def on_start(self):
        parsed = urlsplit(self.host)
        if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use la API local o un túnel local al entorno del proyecto.")
        index = next(self.users)
        self.turn = index % 2
        token = os.getenv("SHOPFAST_LOAD_TOKEN")
        self.demo_session = not token
        if token:
            self.user_id = os.environ["SHOPFAST_LOAD_USER"]
        else:
            self.user_id = ("u001", "u002", "u001", "new-user")[index % 4]
            response = self.client.get("/api/session", params={"profile": self.user_id},
                                       name="preparacion/sesion", timeout=5, allow_redirects=False)
            if response.status_code != 200:
                raise StopUser
            token = response.json()["token"]
        self.client.headers.update({"Authorization": "Bearer " + token})

    @task
    def recommendations(self):
        self.turn += 1
        context = "home" if self.turn % 2 else "product"
        params = {"context": context}
        if context == "product":
            params["product_id"] = "p001"
        with self.client.get("/recommendations/" + quote(self.user_id, safe=""),
                             params=params, name="ranking/" + context, timeout=5,
                             catch_response=True, allow_redirects=False) as response:
            if response.status_code != 200:
                response.failure("Respuesta HTTP distinta de 200")
                return
            try:
                body = response.json()
                ids = [item["id"] for item in body["items"]]
                limit = 10 if context == "home" else 5
                length_ok = len(ids) == limit if self.demo_session else 0 < len(ids) <= limit
                if not (length_ok and len(set(ids)) == len(ids)
                        and body["model_version"] and body["request_id"]
                        and (context != "product" or "p001" not in ids)
                        and (not self.demo_session or
                             body["fallback"] is (self.user_id == "new-user"))):
                    response.failure("Respuesta incompatible con el contrato del ranking")
            except (KeyError, TypeError, ValueError):
                response.failure("Cuerpo de respuesta inválido")


@events.quitting.add_listener
def verify_sample(environment, **kwargs):
    for route in ("ranking/home", "ranking/product"):
        stats = environment.stats.get(route, "GET")
        if (not stats.num_requests or stats.fail_ratio >= .01
                or (stats.get_response_time_percentile(.95) or 0) >= 500):
            environment.process_exit_code = 1
