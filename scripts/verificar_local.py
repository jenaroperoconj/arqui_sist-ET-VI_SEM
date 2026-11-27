"""Verifica la demostración local por HTTP y su persistencia opcional en SQLite o MySQL."""
import argparse
import ipaddress
import json
import re
import sqlite3
import ssl
import subprocess
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class CheckFailed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def local_url(value):
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise ValueError
        if url.scheme not in {"http", "https"} or url.username or url.password:
            raise ValueError
        if url.path not in {"", "/"} or url.query or url.fragment or url.port == 0:
            raise ValueError
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Se requiere una URL base de loopback sin credenciales.") from exc
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def get_json(client, url, token=None, payload=None, expected=200):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    with client.open(Request(url, data=body, headers=headers), timeout=5) as reply:
        require(reply.status == expected, f"HTTP {reply.status}, se esperaba {expected}.")
        data = json.load(reply)
        require(isinstance(data, dict), "El cuerpo de respuesta debe ser un objeto JSON.")
        return data


def ranking(result, size, context, fallback, version, excluded=None):
    items = result["items"]
    require(isinstance(items, list) and len(items) == size, f"Se esperaban {size} productos.")
    ids = [item["id"] for item in items]
    require(all(isinstance(i, str) for i in ids) and len(set(ids)) == len(ids), "IDs inválidos o repetidos.")
    require(all(item["available"] is True for item in items), "Hay productos sin stock.")
    require(excluded not in ids, "La ficha incluye el producto visitado.")
    require(result["context"] == context and result["fallback"] is fallback, "Contexto o fallback inesperado.")
    require(result["model_version"] == version, "La versión del ranking difiere del modelo.")
    require(all((item.get("score") is None) if fallback else (type(item.get("score")) in (int, float))
                for item in items), "Los puntajes no corresponden al modo de inferencia.")
    return ids


def persisted(path, event, timeout=12):
    # mode=ro prevents an incorrect path from silently creating an empty database.
    uri = path.resolve().as_uri() + "?mode=ro"
    deadline = time.monotonic() + timeout
    while True:
        if path.is_file():
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
                db.execute("BEGIN")
                rows = db.execute(
                    "SELECT user_id,product_id,event_type FROM interactions WHERE event_id=?",
                    (event["event_id"],)).fetchall()
                pending = db.execute("SELECT COUNT(*) FROM outbox WHERE json_extract(body,'$.event_id')=?",
                                     (event["event_id"],)).fetchone()[0]
                dead = db.execute("SELECT COUNT(*) FROM dead_letters WHERE json_extract(body,'$.event_id')=?",
                                  (event["event_id"],)).fetchone()[0]
            require(dead == 0, "El evento terminó en la cola de errores.")
            if not pending and rows == [("u001", event["product_id"], "click")]:
                return
        if time.monotonic() >= deadline:
            raise CheckFailed("No se confirmó una fila única con la cola drenada. Revisa el worker y la ruta SQLite.")
        time.sleep(0.2)


# This probe runs in the worker container, which already has PyMySQL and the local CA.
# Only IDs cross the process boundary. Database credentials stay in the container.
MYSQL_PROBE = """
import os
import sys
import time
import pymysql

event_id, product_id = sys.argv[1:]
with pymysql.connect(
    host=os.environ["SHOPFAST_MYSQL_HOST"],
    port=int(os.environ.get("SHOPFAST_MYSQL_PORT", "3306")),
    user=os.environ["SHOPFAST_MYSQL_USER"],
    password=os.environ["SHOPFAST_MYSQL_PASSWORD"],
    database=os.environ["SHOPFAST_MYSQL_DATABASE"],
    ssl_ca=os.environ["SHOPFAST_MYSQL_SSL_CA"],
    ssl_verify_cert=True, ssl_verify_identity=True,
    connect_timeout=3, read_timeout=3, autocommit=True,
) as db, db.cursor() as cursor:
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        try:
            cursor.execute("SELECT user_id, product_id, event_type FROM interactions WHERE event_id=%s",
                           (event_id,))
            rows = cursor.fetchall()
        except pymysql.ProgrammingError as exc:
            if exc.args[0] != 1146:
                raise
            rows = ()
        if rows:
            matches = len(rows) == 1 and tuple(rows[0]) == ("u001", product_id, "click")
            sys.exit(0 if matches else 3)
        time.sleep(0.2)
sys.exit(2)
"""


def persisted_in_compose(event):
    command = ["docker", "compose", "exec", "-T", "worker", "python", "-",
               event["event_id"], event["product_id"]]
    try:
        run = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                             input=MYSQL_PROBE, text=True, capture_output=True, timeout=22)
    except FileNotFoundError as exc:
        raise CheckFailed("Docker no está disponible para verificar MySQL.") from exc
    except subprocess.TimeoutExpired as exc:
        raise CheckFailed("Se agotó el tiempo de verificación en el worker de Compose.") from exc
    if run.returncode == 2:
        raise CheckFailed("El clic confirmado por HTTP no apareció en MySQL dentro del plazo.")
    if run.returncode == 3:
        raise CheckFailed("La fila de MySQL no coincide con el usuario, producto y tipo esperados.")
    require(run.returncode == 0, "No se pudo consultar MySQL desde el worker. Revisa el estado de Compose y TLS.")


def verify(args, report, client):
    checks = report["checks"]
    def begin(name):
        checks.append({"check": name, "status": "running"})

    def passed(**details):
        checks[-1].update(status="passed", **details)

    begin("Modelo responde a GET /ping")
    ping = get_json(client, args.model + "/ping")
    version = ping.get("model_version")
    require(ping.get("status") == "ok" and isinstance(version, str) and
            re.fullmatch(r"[A-Za-z0-9_-]{1,100}", version), "El servicio no identificó un modelo válido.")
    passed(model_version=version)
    begin("API lista para invocar el modelo por HTTP")
    ready = get_json(client, args.api + "/ready")
    require(ready.get("status") == "ready" and ready.get("predictor") == "http" and
            ready.get("fallback_available") is True, "La API no está lista con inferencia HTTP y respaldo.")
    passed()
    begin("OpenAPI expone los contratos de lectura y registro")
    spec = get_json(client, args.api + "/openapi.json")
    require("get" in spec["paths"]["/recommendations/{user_id}"] and
            "post" in spec["paths"]["/track-interaction"], "Faltan operaciones en el contrato.")
    passed(openapi=spec["openapi"])
    begin("Sesiones de los perfiles de demostración")
    tokens = {}
    for subject in ("u001", "new-user"):
        session = get_json(client, args.api + "/api/session?" + urlencode({"profile": subject}))
        require(session.get("user_id") == subject and isinstance(session.get("token"), str) and
                bool(session["token"]), "La API no entregó la sesión esperada.")
        tokens[subject] = session["token"]
    passed(profiles=list(tokens))
    begin("Portada con Top 10 personalizado")
    home = get_json(client, args.api + "/recommendations/u001?context=home", tokens["u001"])
    ids = ranking(home, 10, "home", False, version)
    passed(items=len(ids), fallback=False)
    begin("Ficha con Top 5 y exclusión del producto visible")
    seen = ids[0]
    detail = get_json(client, args.api + "/recommendations/u001?" +
                      urlencode({"context": "product", "product_id": seen}), tokens["u001"])
    detail_ids = ranking(detail, 5, "product", False, version, seen)
    passed(items=len(detail_ids), excluded=seen, fallback=False)
    begin("Portada de cliente nuevo con respaldo")
    cold = get_json(client, args.api + "/recommendations/new-user?context=home", tokens["new-user"])
    cold_ids = ranking(cold, 10, "home", True, version)
    passed(items=len(cold_ids), fallback=True)
    event = {"event_id": str(uuid.uuid4()), "type": "click", "schema_version": 1, "product_id": seen,
             "timestamp": datetime.now(timezone.utc).isoformat()}
    begin("Dos envíos del mismo clic reciben HTTP 202")
    for _ in range(2):
        accepted = get_json(client, args.api + "/track-interaction", tokens["u001"], event, 202)
        require(accepted.get("event_id") == event["event_id"], "El ID confirmado no coincide con el enviado.")
    passed(event_id=event["event_id"], accepted_count=2)
    begin("Persistencia idempotente del evento")
    if args.sqlite is not None:
        persisted(args.sqlite, event)
        passed(sink="sqlite", persisted_rows=1, pending=0, dead_letters=0)
    elif args.compose:
        persisted_in_compose(event)
        passed(sink="mysql", persisted_rows=1, matched_event_id=event["event_id"])
    else:
        checks[-1].update(status="skipped", reason="Sin --sqlite ni --compose: solo se comprobó la aceptación HTTP. La persistencia no fue inspeccionada.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", type=local_url, default="http://127.0.0.1:8000")
    parser.add_argument("--model", type=local_url, default="http://127.0.0.1:8080")
    parser.add_argument("--ca", type=Path, help="CA local para verificar HTTPS si se usa Compose.")
    sink = parser.add_mutually_exclusive_group()
    sink.add_argument("--sqlite", type=Path, help="Ruta a la base del worker SQLite de run_local.py.")
    sink.add_argument("--compose", action="store_true", help="Verificar el clic en MySQL desde el worker de Docker Compose.")
    parser.add_argument("--output", type=Path, help="Guardar el JSON de esta ejecución en la ruta indicada.")
    args = parser.parse_args()
    report = {"started_utc": datetime.now(timezone.utc).isoformat(),
              "api": args.api, "model": args.model, "transport": urlsplit(args.api).scheme.upper() + " local",
              "checks": [], "status": "failed"}
    try:
        context = ssl.create_default_context(cafile=args.ca)
        client = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))
        verify(args, report, client)
        report["status"] = "passed"
    except (CheckFailed, HTTPError, URLError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        if report["checks"]:
            report["checks"][-1]["status"] = "failed"
        if isinstance(exc, HTTPError):
            message = f"HTTP {exc.code}"
        elif isinstance(exc, URLError):
            code = getattr(exc.reason, "winerror", None) or getattr(exc.reason, "errno", None)
            message = f"Conexión local fallida ({type(exc.reason).__name__}, código {code})."
        else:
            message = str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__
        report["error"] = message
    report["finished_utc"] = datetime.now(timezone.utc).isoformat()
    output = json.dumps(report, indent=2, ensure_ascii=False)
    print(output)
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"No se pudo guardar la evidencia ({type(exc).__name__}).", file=sys.stderr)
            return 1
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
