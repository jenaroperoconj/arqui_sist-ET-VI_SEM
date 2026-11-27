"""Verifica la integración de ShopFast con Docker local y ejecuta la prueba de carga."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from performance.locust_local import local_engine

COMPOSE = ("docker", "compose")
STATE_FORMAT = r"table {{.Service}}\t{{.State}}\t{{.Health}}"
TRACE = re.compile(
    r"request_id=[a-f0-9]{32} method=(?:GET|POST) "
    r"path=(?:/ready|/openapi\.json|/api/session|/track-interaction|/recommendations/(?:u001|new-user)) "
    r"status=[0-9]{3} duration_us=[0-9]+"
)


def run(*command, env=None, capture=False, timeout=30):
    result = subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=timeout,
                            capture_output=capture, text=True, encoding="utf-8", errors="replace")
    return result.stdout


def record_state(env):
    state = run(*COMPOSE, "ps", "--all", "--format", STATE_FORMAT, env=env, capture=True)
    logs = run(*COMPOSE, "logs", "--no-color", "--no-log-prefix", "--tail", "60", "api",
               env=env, capture=True)
    lines = [datetime.now(timezone.utc).isoformat(), state.rstrip(), ""]
    lines.extend(entry.group() for entry in TRACE.finditer(logs))
    (ROOT / "evidence/estado_compose.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_test(env):
    interpreter = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not interpreter.is_file():
        run(sys.executable, "-m", "venv", ".venv", timeout=180)
    run(interpreter, "-m", "pip", "install", "--disable-pip-version-check", "--timeout", "20",
        "--retries", "2", "locust==2.31.8", timeout=600)
    print("Ejecutando 60 s de calentamiento y 600 s de medición con Locust...", flush=True)
    run(interpreter, "performance/locust_local.py", "--compose", "--output-dir",
        "evidence/locust-compose", env=env, timeout=1000)


def validate(integration_only):
    print("Comprobando el motor Docker local y Docker Compose...", flush=True)
    if not local_engine():
        raise ValueError("Selecciona un contexto Docker local para esta entrega.")
    run("docker", "version", "--format", "{{.Server.Version}}")
    run(*COMPOSE, "version")
    run(sys.executable, "deploy/init_env.py")
    trial = dict(os.environ, SHOPFAST_DEMO_ENABLED="1")
    if not integration_only:
        trial["SHOPFAST_RATE_LIMIT"] = "2400"
    run(*COMPOSE, "config", "--quiet", env=trial)
    print("Construyendo la pila y esperando a los servicios...", flush=True)
    started = False
    try:
        run(*COMPOSE, "up", "--build", "-d", "--wait", "--wait-timeout", "300",
            env=trial, timeout=1800)
        started = True
        run(*COMPOSE, "cp", "web:/trust/ca.pem", "shopfast-local-ca.pem", env=trial)
        run(sys.executable, "scripts/verificar_local.py", "--api", "https://localhost:8443",
            "--ca", "shopfast-local-ca.pem", "--compose", "--output",
            "evidence/verificacion_http_compose.json", env=trial, timeout=180)
        record_state(trial)
        print("Integración verificada. Resultados en evidence/verificacion_http_compose.json "
              "y evidence/estado_compose.txt.", flush=True)
        if not integration_only:
            load_test(trial)
    finally:
        prior_error = sys.exc_info()[0]
        try:
            # Compose can create the API before another service fails its health check.
            if started or run(*COMPOSE, "ps", "--all", "--quiet", "api", capture=True).strip():
                print("Restaurando la configuración habitual de la API...", flush=True)
                run(*COMPOSE, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "120", "api",
                    timeout=180)
                run(*COMPOSE, "ps", "--all", "--format", STATE_FORMAT)
        except (OSError, subprocess.SubprocessError) as exc:
            if prior_error is None:
                raise
            print(f"También falló la restauración de la API: {exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--solo-integracion", action="store_true",
                        help="Finalizar tras comprobar HTTPS, los contratos y la fila única en MySQL.")
    args = parser.parse_args()
    try:
        validate(args.solo_integracion)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Validación detenida: {exc}\n")


if __name__ == "__main__":
    main()
