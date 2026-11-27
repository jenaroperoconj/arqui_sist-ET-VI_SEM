"""Run the local ShopFast demo with a separate model, API and SQLite worker."""
import argparse
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="Iniciar la demostración local de ShopFast.")
    parser.add_argument("--port", type=int, default=8000, help="Puerto del dashboard y la API")
    parser.add_argument("--model-port", type=int, default=8080, help="Puerto del servicio de inferencia")
    args = parser.parse_args()
    if args.port == args.model_port or any(not 1 <= n <= 65535 for n in (args.port, args.model_port)):
        parser.error("Se requieren dos puertos distintos entre 1 y 65535.")
    artifact = ROOT / "artifacts" / "model.json"
    if not artifact.is_file():
        parser.exit(1, "Falta el modelo. Ejecuta python -m training.train desde el proyecto.\n")

    env = os.environ.copy()
    env.update({
        "SHOPFAST_EVENT_MODE": "sqlite",
        "SHOPFAST_MODEL_PATH": str(artifact),
        "SHOPFAST_MODEL_HOST": "127.0.0.1",
        "SHOPFAST_MODEL_URL": f"http://127.0.0.1:{args.model_port}/invocations",
        "SHOPFAST_DEMO_ENABLED": "1",
        "PORT": str(args.model_port),
    })
    env.setdefault("SHOPFAST_JWT_SECRET", secrets.token_hex(32))
    env.setdefault("SHOPFAST_SQLITE_PATH", str(ROOT / "var" / "events.sqlite3"))
    commands = [
        ("Modelo", ["model_server.py"]),
        ("API", ["-m", "shopfast.api", "--host", "127.0.0.1", "--port", str(args.port)]),
        ("Consumidor", ["-m", "shopfast.events", "worker"]),
    ]
    children = []
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        for name, command in commands:
            process = subprocess.Popen([sys.executable, "-u", *command], cwd=ROOT, env=env)
            children.append((name, process))
        print(f"Dashboard y API: http://127.0.0.1:{args.port}/\n"
              f"Estado del modelo: http://127.0.0.1:{args.model_port}/ping\n"
              "Datos sintéticos de demostración. Presiona Ctrl+C para detener los tres procesos.", flush=True)
        while True:
            for name, process in children:
                if process.poll() is not None:
                    print(f"{name} terminó con código {process.returncode}. Revisa el mensaje anterior.", file=sys.stderr)
                    return process.returncode or 1
            time.sleep(0.4)
    except KeyboardInterrupt:
        return 0
    finally:
        for _, process in children:
            if process.poll() is None:
                process.terminate()
        for _, process in children:
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
