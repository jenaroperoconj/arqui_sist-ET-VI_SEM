"""Bounded loopback measurement of the real ShopFast HTTP recommendation API."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import math
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from wsgiref.util import setup_testing_defaults

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("u001", "u002", "u001", "new-user")
TIMEOUT = 5
PORT = 18770
MODEL_PORT = 18771
QUOTA = 2400


def get(path, token=None, *, port=PORT):
    headers = {"Authorization": "Bearer " + token} if token else {}
    connection = HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def request_one(index, tokens, read):
    # Each consecutive block of eight requests covers all profile/context combinations.
    profile = PROFILES[(index // 2) % len(PROFILES)]
    home = index % 2 == 0
    context = "home" if home else "product"
    query = "context=home" if home else "context=product&product_id=p001"
    start = time.perf_counter()
    try:
        status, body = read(f"/recommendations/{profile}?{query}", tokens[profile])
        if status != 200:
            outcome = f"http_{status}"
        else:
            ids = [item["id"] for item in body["items"]]
            valid = (0 < len(ids) <= (10 if home else 5) and len(ids) == len(set(ids))
                     and bool(body["model_version"]) and bool(body["request_id"])
                     and body["fallback"] is (profile == "new-user")
                     and (home or "p001" not in ids))
            outcome = "ok" if valid else "invalid_ranking"
    except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        outcome = type(exc).__name__
    return context, outcome, (time.perf_counter() - start) * 1000


def phase(seconds, rps, tokens, read):
    results = []
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=20) as pool:
        for index in range(seconds * rps):
            due = start + index / rps
            time.sleep(max(0, due - time.perf_counter()))
            results.append(pool.submit(request_one, index, tokens, read))
        samples = [future.result() for future in results]
    time.sleep(max(0, start + seconds - time.perf_counter()))
    return samples, time.perf_counter() - start


def summarize(samples, seconds):
    latencies = sorted(item[2] for item in samples)
    outcomes = Counter(item[1] for item in samples)
    errors = len(samples) - outcomes["ok"]
    def percentile(fraction):
        return round(latencies[math.ceil(len(latencies)*fraction) - 1], 3)
    return {"requests": len(samples), "errors": errors, "outcomes": dict(outcomes),
            "error_percent": round(100 * errors / len(samples), 3),
            "throughput_rps": round(len(samples) / seconds, 3),
            "latency_ms": {"p50": percentile(.50), "p95": percentile(.95),
                           "p99": percentile(.99)}}


def wsgi_reader():
    sys.path.insert(0, str(ROOT))
    from shopfast.api import create_app
    app = create_app()

    def read(path, token=None):
        env = {}
        setup_testing_defaults(env)
        url = urlsplit(path)
        env.update(PATH_INFO=url.path, QUERY_STRING=url.query, REMOTE_ADDR="127.0.0.1")
        if token:
            env["HTTP_AUTHORIZATION"] = "Bearer " + token
        result = {}
        def start_response(status, headers):
            result["status"] = int(status.split()[0])
        return_body = b"".join(app(env, start_response))
        return result["status"], json.loads(return_body)
    return read


def stop(process):
    if process.poll() is None:
        process.terminate()
    process.wait(timeout=10)


@contextmanager
def target(transport, artifact):
    with tempfile.TemporaryDirectory(prefix="shopfast-load-") as tmp, ExitStack() as stack:
        settings = {"SHOPFAST_DEMO_ENABLED": "1", "SHOPFAST_MODEL_PATH": str(artifact),
                    "SHOPFAST_RATE_LIMIT": str(QUOTA), "SHOPFAST_EVENT_MODE": "sqlite",
                    "SHOPFAST_SQLITE_PATH": str(Path(tmp) / "interactions.sqlite3"),
                    "SHOPFAST_JWT_SECRET": secrets.token_hex(32),
                    "SHOPFAST_MODEL_URL": "", "NO_PROXY": "localhost,127.0.0.1",
                    "SHOPFAST_MODEL_HOST": "127.0.0.1", "PORT": str(MODEL_PORT)}
        if transport == "wsgi":
            os.environ.update(settings)
            yield wsgi_reader()
            return
        settings["SHOPFAST_MODEL_URL"] = f"http://127.0.0.1:{MODEL_PORT}/invocations"
        env = {**os.environ, **settings}
        log = stack.enter_context(tempfile.TemporaryFile())
        model = subprocess.Popen([sys.executable, "model_server.py"], cwd=ROOT, env=env,
                                 stdout=log, stderr=log)
        stack.callback(stop, model)
        server = subprocess.Popen([sys.executable, "-m", "shopfast.api", "--port", str(PORT)],
                                  cwd=ROOT, env=env, stdout=log, stderr=log)
        stack.callback(stop, server)
        for _ in range(60):
            if server.poll() is not None or model.poll() is not None:
                raise RuntimeError("Fallo al iniciar API o modelo en los puertos de prueba.")
            try:
                if get("/ready")[0] == 200 and get("/ping", port=MODEL_PORT)[0] == 200:
                    break
            except (HTTPException, OSError):
                pass
            time.sleep(.2)
        else:
            raise RuntimeError("No fue posible contactar con la API local.")
        yield get


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=60, choices=range(1, 601),
                        metavar="1..600")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--transport", choices=("http", "wsgi"), default="http")
    args = parser.parse_args()
    artifact = ROOT / "artifacts/model.json"
    model = json.loads(artifact.read_text(encoding="utf-8"))
    with target(args.transport, artifact) as read:
        tokens = {uid: read("/api/session?profile=" + uid)[1]["token"] for uid in set(PROFILES)}
        warm, _ = phase(10, 5, tokens, read)
        if any(outcome != "ok" for _, outcome, _ in warm):
            raise RuntimeError("Falló el calentamiento: " + str(Counter(s[1] for s in warm)))
        started = datetime.now(timezone.utc).isoformat()
        measured, elapsed = phase(args.seconds, 20, tokens, read)
    overall = summarize(measured, elapsed)
    tcp = args.transport == "http"
    evidence = {"kind": "local_http_benchmark" if tcp else "local_wsgi_processing_benchmark",
                "tool": "Python stdlib http.client" if tcp else "Python stdlib WSGI test client",
                "started_utc": started, "platform": platform.system(),
                "python": platform.python_version(), "target": "127.0.0.1:18770" if tcp else "WSGI in-process",
                "server": "shopfast.api / threaded wsgiref" if tcp else "shopfast.api:create_app",
                "model_mode": "HTTP /invocations en 127.0.0.1:18771" if tcp else "modelo embebido",
                "includes_tcp": tcp,
                "model_version": model["model_version"],
                "model_sha256": sha256(artifact.read_bytes()).hexdigest(),
                "event_mode": "sqlite (sin escribir eventos, solo lectura de ranking)",
                "max_requests_per_subject_per_minute": QUOTA, "dataset": "sintético ShopFast",
                "warmup_excluded": {"duration_s": 10, "target_rps": 5, "requests": len(warm)},
                "profile": {"target_rps": 20, "scheduled_duration_s": args.seconds,
                            "measured_duration_s": round(elapsed, 3),
                            "profiles_per_cycle": list(PROFILES), "home_fraction": .5,
                            "product_fraction": .5, "percentile_method": "nearest rank"},
                "overall": overall,
                "by_context": {ctx:summarize([s for s in measured if s[0] == ctx], elapsed)
                               for ctx in ("home", "product")}}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(overall, ensure_ascii=False))
    return int(overall["latency_ms"]["p95"] >= 500 or overall["error_percent"] >= 1)


if __name__ == "__main__":
    sys.exit(main())
