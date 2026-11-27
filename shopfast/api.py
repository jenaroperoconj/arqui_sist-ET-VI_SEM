"""ShopFast WSGI API. Run from the repository with python -m shopfast.api."""
import argparse
import json
import logging
import math
import os
import secrets
import threading
import time
import uuid
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs
from urllib.request import Request, urlopen
from wsgiref.simple_server import WSGIServer, make_server

from .auth import InvalidToken, Tokens

ROOT = Path(__file__).resolve().parent.parent
PROFILES = {"u001": "Cliente 1", "u002": "Cliente 2", "new-user": "Cliente nuevo"}
FILES = {
    "/": (ROOT / "dashboard" / "index.html", "text/html; charset=utf-8"),
    "/static/app.js": (ROOT / "dashboard" / "app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": (ROOT / "dashboard" / "style.css", "text/css; charset=utf-8"),
    "/openapi.json": (ROOT / "shopfast" / "openapi.json", "application/json; charset=utf-8"),
}
LOG = logging.getLogger("shopfast.api")


class APIError(Exception):
    def __init__(self, status, code, message, headers=()):
        super().__init__(message)
        self.status = status
        self.code = code
        self.headers = headers


def error(status, code, message):
    raise APIError(status, code, message)


def read_json(env):
    if env.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
        error(415, "content_type", "Se requiere Content-Type application/json.")
    try:
        length = int(env.get("CONTENT_LENGTH") or 0)
        if not 0 < length <= 16384:
            error(413 if length > 16384 else 400, "invalid_body", "Tamaño de solicitud inválido.")
        body = json.loads(env["wsgi.input"].read(length))
        if not isinstance(body, dict):
            raise ValueError
        return body
    except (ValueError, RecursionError) as exc:
        raise APIError(400, "invalid_json", "Se requiere un objeto JSON válido.") from exc


class RateLimit:
    def __init__(self, limit):
        if limit <= 0:
            raise ValueError("SHOPFAST_RATE_LIMIT must be positive")
        self.limit = limit
        self.window = -1
        self.counts = {}
        self.lock = threading.Lock()

    def check(self, subject):
        now = int(time.time())
        with self.lock:
            if now // 60 != self.window:
                self.counts.clear()
                self.window = now // 60
            count = self.counts.get(subject, 0)
            if count >= self.limit:
                raise APIError(429, "rate_limited", "Cuota de solicitudes agotada.",
                               [("Retry-After", str(60 - now % 60))])
            self.counts[subject] = count + 1


class HTTPPredictor:
    def __init__(self, url):
        self.url = url

    def predict(self, user_id, candidate_ids):
        payload = json.dumps({"user_id": user_id, "candidate_ids": candidate_ids}).encode()
        request = Request(self.url, data=payload, method="POST",
                          headers={"Content-Type": "application/json", "Accept": "application/json"})
        with urlopen(request, timeout=2) as response:
            return json.load(response)


class ShopFast:
    def __init__(self, model=None, publisher=None, predictor=None):
        self.model = model
        self.model_path = Path(os.getenv("SHOPFAST_MODEL_PATH", str(ROOT / "artifacts" / "model.json")))
        self.model_lock = threading.Lock()
        self.publisher = publisher
        self.predictor = predictor
        endpoint = os.getenv("SHOPFAST_MODEL_URL")
        if self.predictor is None and endpoint:
            self.predictor = HTTPPredictor(endpoint)
        self.demo = os.getenv("SHOPFAST_DEMO_ENABLED", "0") == "1"
        secret = os.getenv("SHOPFAST_JWT_SECRET", "")
        if self.demo and not secret:
            secret = secrets.token_urlsafe(32)
        self.tokens = Tokens(secret, os.getenv("SHOPFAST_JWT_ISSUER", "shopfast"),
                             os.getenv("SHOPFAST_JWT_AUDIENCE", "shopfast-api"))
        self.quota = RateLimit(int(os.getenv("SHOPFAST_RATE_LIMIT", "180")))
        self.session_quota = RateLimit(60)

    def load_model(self):
        if self.model is None:
            with self.model_lock:
                if self.model is None:
                    try:
                        from .model import Recommender
                        self.model = Recommender.load(self.model_path)
                    except (OSError, ValueError, KeyError) as exc:
                        raise APIError(503, "model_unavailable", "Artefacto de modelo no disponible.") from exc
        return self.model

    def recommend(self, user_id, query):
        context = query.get("context", ["home"])[0]
        if context not in ("home", "product"):
            error(400, "invalid_context", "Contexto no válido.")
        model = self.load_model()
        catalog = {p["id"]: p for p in model.catalog}
        current = query.get("product_id", [""])[0] if context == "product" else ""
        if context == "product" and current not in catalog:
            error(400, "invalid_product", "Se requiere un producto conocido para la ficha.")
        candidates = {key: p for key, p in catalog.items() if key != current and p["available"]}
        take = 5 if context == "product" else 10
        fallback = True
        scores = {}
        model_version = getattr(model, "model_version", "popularidad-local")
        try:
            prediction = (self.predictor or model).predict(user_id, list(candidates))
            if not isinstance(prediction.get("model_version"), str) or type(prediction.get("fallback")) is not bool:
                raise ValueError("Unexpected inference envelope")
            for entry in prediction["scores"]:
                key, score = entry["product_id"], entry["score"]
                if key in candidates and type(score) in (int, float) and math.isfinite(score):
                    scores[key] = score
            fallback = prediction["fallback"] or not scores
            if not fallback:
                model_version = prediction["model_version"]
        except Exception as exc:
            LOG.warning("inference_fallback error_type=%s", type(exc).__name__)
        ranked = model.popular_ids if fallback else sorted(scores, key=lambda key: (-scores[key], key))
        items = []
        included = set()
        for key in ranked:
            if key in candidates and key not in included:
                item = dict(candidates[key])
                item["score"] = None if fallback else scores[key]
                items.append(item)
                included.add(key)
            if len(items) == take:
                break
        if not items and candidates:
            error(503, "ranking_unavailable", "No hay ranking ni respaldo válido.")
        return {"context": context, "items": items, "model_version": model_version, "fallback": fallback}

    def track(self, env, claims):
        data = read_json(env)
        try:
            event_id = str(uuid.UUID(data["event_id"]))
            stamp = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
            if type(data["schema_version"]) is not int or data["schema_version"] != 1:
                raise ValueError
            event_type = data["type"]
            if event_type not in ("click", "rating", "purchase"):
                raise ValueError
            product_id = data["product_id"]
            if not isinstance(product_id, str) or product_id not in {p["id"] for p in self.load_model().catalog}:
                raise ValueError
            event = {"event_id": event_id, "timestamp": stamp.isoformat(), "schema_version": 1,
                     "user_id": claims["sub"], "type": event_type, "product_id": product_id}
            if event_type == "rating":
                rating = data["rating"]
                if type(rating) is not int or not 1 <= rating <= 5:
                    raise ValueError
                event["rating"] = rating
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise APIError(400, "invalid_event", "Evento inválido. Revisa el contrato OpenAPI.") from exc
        if event_type == "purchase" and "purchases:write" not in claims.get("scope", "").split():
            error(403, "forbidden", "La compra requiere confirmación del servicio de ventas.")
        from .events import PublishUnavailable, get_publisher
        try:
            (self.publisher or get_publisher()).publish(event)
        except (PublishUnavailable, ValueError) as exc:
            raise APIError(503, "publisher_unavailable", "No se pudo confirmar el registro del evento.") from exc
        return {"event_id": event_id}

    def route(self, env):
        path = env["PATH_INFO"]
        method = env["REQUEST_METHOD"]
        try:
            query = parse_qs(env.get("QUERY_STRING", ""), max_num_fields=12, keep_blank_values=True)
        except ValueError as exc:
            raise APIError(400, "invalid_query", "Parámetros de consulta inválidos.") from exc
        if path == "/track-interaction":
            allowed = "POST"
        elif path in FILES or path in {"/ready", "/health", "/api/session", "/api/catalog"} or path.startswith("/recommendations/"):
            allowed = "GET"
        else:
            error(404, "not_found", "Ruta desconocida.")
        if method != allowed:
            raise APIError(405, "method_not_allowed", "Método no admitido.", [("Allow", allowed)])
        if path in FILES:
            filename, mime = FILES[path]
            if not filename.is_file():
                error(404, "not_found", "Recurso no disponible.")
            return 200, filename.read_bytes(), mime
        if path == "/health":
            return 200, {"status": "ok"}, None
        if path == "/ready":
            self.load_model()
            if not self.tokens.configured:
                error(503, "auth_unavailable", "Falta configurar la identidad de la API.")
            return 200, {"status": "ready", "predictor": "http" if self.predictor else "embedded",
                         "fallback_available": bool(self.model.popular_ids)}, None
        if path == "/api/session":
            if not self.demo:
                error(404, "not_found", "Ruta desconocida.")
            self.session_quota.check(env.get("REMOTE_ADDR") or "local")
            profile = query.get("profile", ["u001"])[0]
            if profile not in PROFILES:
                error(400, "invalid_profile", "Perfil de demostración desconocido.")
            if not self.tokens.configured:
                error(503, "auth_unavailable", "Configuración de identidad inválida.")
            return 200, {"user_id": profile, "token": self.tokens.issue_demo(profile),
                         "profiles": [{"id": key, "label": label} for key, label in PROFILES.items()],
                         "expires_in": 900}, None
        try:
            claims = self.tokens.verify(env.get("HTTP_AUTHORIZATION", ""))
        except InvalidToken as exc:
            raise APIError(401, "unauthorized", "Credenciales inválidas o vencidas.",
                           [("WWW-Authenticate", "Bearer")]) from exc
        self.quota.check(claims["sub"])
        if path == "/api/catalog":
            return 200, {"items": self.load_model().catalog}, None
        if path == "/track-interaction":
            return 202, self.track(env, claims), None
        requested = path.removeprefix("/recommendations/")
        if requested != claims["sub"]:
            error(403, "forbidden", "El usuario solicitado no corresponde a esta sesión.")
        return 200, self.recommend(requested, query), None

    def __call__(self, env, start_response):
        request_id = uuid.uuid4().hex
        started = time.monotonic()
        headers = [("X-Request-ID", request_id), ("X-Content-Type-Options", "nosniff"),
                   ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")]
        try:
            status, data, mime = self.route(env)
        except APIError as exc:
            status, data, mime = exc.status, {"code": exc.code, "message": str(exc)}, None
            headers.extend(exc.headers)
        except Exception as exc:
            LOG.error("request_failed request_id=%s error_type=%s", request_id, type(exc).__name__)
            status, data, mime = 500, {"code": "internal_error", "message": "Error interno."}, None
        if mime is None:
            data["request_id"] = request_id
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            mime = "application/json; charset=utf-8"
        else:
            body = data
        headers.extend([("Content-Type", mime), ("Content-Length", str(len(body)))])
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        LOG.info("request_id=%s status=%s duration_ms=%.2f", request_id, status,
                 (time.monotonic() - started) * 1000)
        return [body]


def create_app(**kwargs):
    return ShopFast(**kwargs)


app = create_app()


class ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Servidor local ShopFast")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with make_server(args.host, args.port, app, server_class=ThreadedServer) as server:
        server.serve_forever()
