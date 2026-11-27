"""Generate independent private credentials for this local Compose project."""
import os
import secrets
from pathlib import Path


def main():
    path = Path(__file__).resolve().parents[1] / ".env"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        print("Se conserva el .env existente.")
        return
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as target:
        for name in ("SHOPFAST_JWT_SECRET", "RABBITMQ_PASSWORD", "MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD"):
            target.write(f"{name}={secrets.token_hex(32)}\n")
        target.write("SHOPFAST_DEMO_ENABLED=1\n")
    print("Configuración privada creada en .env.")


if __name__ == "__main__":
    main()
