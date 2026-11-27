"""Local ShopFast HTTP inference service. Run: python model_server.py."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from shopfast.model import Recommender


class ModelHandler(BaseHTTPRequestHandler):
    def reply(self, status, obj):
        data = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/ping":
            self.reply(200, {"status": "ok", "model_version": self.server.model.model_version})
        else:
            self.reply(404, {"error": "Ruta desconocida"})

    def do_POST(self):
        if self.path != "/invocations":
            self.reply(404, {"error": "Ruta desconocida"})
            return
        if self.headers.get_content_type() != "application/json":
            self.reply(415, {"error": "Se requiere application/json"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1_000_000:
                self.reply(400 if size <= 0 else 413, {"error": "Tamaño de entrada inválido"})
                return
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("Se requiere un objeto JSON")
            result = self.server.model.predict(body.get("user_id"), body.get("candidate_ids"))
        except (ValueError, UnicodeError) as exc:
            self.reply(400, {"error": str(exc)})
            return
        self.reply(200, result)


def model_path():
    override = os.getenv("SHOPFAST_MODEL_PATH")
    if override:
        return Path(override)
    return Path(__file__).parent / "artifacts" / "model.json"


def main():
    port = int(os.getenv("PORT") or 8080)
    host = os.getenv("SHOPFAST_MODEL_HOST", "127.0.0.1")
    model = Recommender.load(model_path())
    with ThreadingHTTPServer((host, port), ModelHandler) as server:
        server.model = model
        server.serve_forever()


if __name__ == "__main__":
    main()
