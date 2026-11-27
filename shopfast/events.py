"""Entrega de interacciones de ShopFast. Ejecute python -m shopfast.events --help."""

import argparse
import json
import logging
import os
import sqlite3
import ssl
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

LOGGER = logging.getLogger("shopfast.events")
QUEUE = "shopfast.interactions"
DEAD_QUEUE = "shopfast.interactions.dead"
MAX_ATTEMPTS = 5


class PublishUnavailable(RuntimeError):
    """The API could not confirm durable acceptance."""


def _encode(event):
    return json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _record(body):
    event = json.loads(body)
    if not isinstance(event, dict):
        raise ValueError("Se esperaba un objeto JSON.")
    for field in ("event_id", "user_id", "product_id"):
        value = event.get(field)
        if not isinstance(value, str) or not 1 <= len(value) <= 120:
            raise ValueError(f"Campo inválido: {field}.")
    if event.get("type") not in ("click", "purchase", "rating") or event.get("schema_version") != 1:
        raise ValueError("Tipo o versión de evento inválidos.")
    stamp = event.get("timestamp")
    if not isinstance(stamp, str):
        raise ValueError("Falta la fecha del evento.")
    instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("La fecha requiere zona horaria.")
    utc = instant.astimezone(timezone.utc).replace(tzinfo=None)
    return (event["event_id"], event["user_id"], event["product_id"], event["type"],
            utc.isoformat(sep=" ", timespec="microseconds"), _encode(event))


def _sqlite_path():
    return Path(os.environ.get("SHOPFAST_SQLITE_PATH", "var/events.sqlite3"))


def _sqlite(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS outbox (
                seq INTEGER PRIMARY KEY, body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS interactions (
                event_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, product_id TEXT NOT NULL,
                event_type TEXT NOT NULL, occurred_at TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dead_letters (
                seq INTEGER PRIMARY KEY, body TEXT NOT NULL, reason TEXT NOT NULL
            );
        """)
    except Exception:
        db.close()
        raise
    return db


class LocalPublisher:
    def __init__(self, path):
        self.path = path

    def publish(self, event):
        body = _encode(event)
        try:
            with closing(_sqlite(self.path)) as db, db:
                db.execute("INSERT INTO outbox (body) VALUES (?)", (body,))
        except (OSError, sqlite3.Error) as error:
            raise PublishUnavailable("No se confirmó el registro en la cola local.") from error


def _drain_one(db):
    # The local queue and sink share a transaction, including when workers overlap.
    with db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT seq, body FROM outbox ORDER BY seq LIMIT 1").fetchone()
        if not item:
            return False
        seq, body = item
        try:
            record = _record(body)
        except (ValueError, TypeError, OverflowError) as error:
            db.execute("INSERT INTO dead_letters (body,reason) VALUES (?,?)",
                       (body, type(error).__name__))
        else:
            db.execute("""INSERT INTO interactions
                       (event_id,user_id,product_id,event_type,occurred_at,payload)
                       VALUES (?,?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING""", record)
        db.execute("DELETE FROM outbox WHERE seq=?", (seq,))
    return True


def drain_local(path):
    count = 0
    with closing(_sqlite(path)) as db:
        while _drain_one(db):
            count += 1
    return count


def local_stats(path):
    with closing(_sqlite(path)) as db:
        return {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                for name in ("outbox", "interactions", "dead_letters")}


def _rabbit():
    import pika

    url = os.environ["SHOPFAST_AMQP_URL"]
    options = pika.URLParameters(url)
    options.socket_timeout = 5
    options.stack_timeout = 10
    options.blocked_connection_timeout = 8
    if urlsplit(url).scheme == "amqps":
        context = ssl.create_default_context(cafile=os.environ.get("SHOPFAST_AMQP_CA"))
        options.ssl_options = pika.SSLOptions(context, options.host)
    connection = pika.BlockingConnection(options)
    try:
        channel = connection.channel()
        channel.queue_declare(queue=QUEUE, durable=True)
        channel.queue_declare(queue=DEAD_QUEUE, durable=True)
        channel.confirm_delivery()
    except Exception:
        connection.close()
        raise
    return connection, channel


def _send(channel, queue, body, headers, message_id):
    import pika

    properties = pika.BasicProperties(
        content_type="application/json", delivery_mode=2, message_id=message_id,
        headers=headers,
    )
    channel.basic_publish(exchange="", routing_key=queue, body=body,
                          properties=properties, mandatory=True)


class RabbitPublisher:
    def publish(self, event):
        body = _encode(event).encode("utf-8")
        try:
            connection, channel = _rabbit()
            with closing(connection):
                _send(channel, QUEUE, body, {"attempt": 1}, event["event_id"])
        except Exception as error:
            LOGGER.warning("Publicación sin confirmar (%s)", type(error).__name__)
            raise PublishUnavailable("RabbitMQ no confirmó la publicación.") from error


def mode():
    selected = os.environ.get("SHOPFAST_EVENT_MODE", "sqlite").lower()
    if selected not in ("sqlite", "rabbitmq"):
        raise ValueError("SHOPFAST_EVENT_MODE debe ser sqlite o rabbitmq.")
    return selected


def get_publisher():
    return LocalPublisher(_sqlite_path()) if mode() == "sqlite" else RabbitPublisher()


class MySQLSink:
    def __init__(self):
        self.db = None

    def _connect(self):
        import pymysql

        ca = os.environ.get("SHOPFAST_MYSQL_SSL_CA")
        kwargs = {"ssl_ca": ca, "ssl_verify_cert": True, "ssl_verify_identity": True} if ca else {}
        connection = pymysql.connect(
            host=os.environ["SHOPFAST_MYSQL_HOST"],
            port=int(os.environ.get("SHOPFAST_MYSQL_PORT", "3306")),
            user=os.environ["SHOPFAST_MYSQL_USER"], password=os.environ["SHOPFAST_MYSQL_PASSWORD"],
            database=os.environ["SHOPFAST_MYSQL_DATABASE"], charset="utf8mb4",
            connect_timeout=4, read_timeout=5, write_timeout=5, **kwargs,
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute("""CREATE TABLE IF NOT EXISTS interactions (
                    event_id VARCHAR(120) PRIMARY KEY, user_id VARCHAR(120) NOT NULL,
                    product_id VARCHAR(120) NOT NULL, event_type VARCHAR(12) NOT NULL,
                    occurred_at DATETIME(6) NOT NULL, payload JSON NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""")
        except Exception:
            connection.close()
            raise
        self.db = connection

    def persist(self, record):
        try:
            if self.db is None:
                self._connect()
            with self.db.cursor() as cursor:
                cursor.execute("""INSERT INTO interactions
                    (event_id,user_id,product_id,event_type,occurred_at,payload)
                    VALUES (%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE event_id=event_id""", record)
            self.db.commit()
        except Exception:
            self.close()
            raise

    def close(self):
        if self.db:
            self.db.close()
            self.db = None


def _deliver(channel, method, properties, body, sink, send=_send):
    headers = properties.headers or {}
    try:
        attempt = max(1, int(headers.get("attempt", 1)))
    except (TypeError, ValueError, OverflowError):
        attempt = MAX_ATTEMPTS
    try:
        record = _record(body)
    except (ValueError, TypeError, OverflowError) as error:
        send(channel, DEAD_QUEUE, body, {"attempt": attempt, "reason": type(error).__name__},
             properties.message_id)
    else:
        try:
            sink.persist(record)
        except Exception as error:
            queue = QUEUE if attempt < MAX_ATTEMPTS else DEAD_QUEUE
            retry_headers = {"attempt": attempt + 1 if queue == QUEUE else attempt,
                             "reason": type(error).__name__}
            LOGGER.warning("Fallo de persistencia, intento %d (%s)", attempt, type(error).__name__)
            send(channel, queue, body, retry_headers, properties.message_id)
    # Acknowledge only after commit or a confirmed replacement. On publication failure,
    # the connection closes and RabbitMQ redelivers the original unacknowledged event.
    channel.basic_ack(delivery_tag=method.delivery_tag)


def _rabbit_worker():
    while True:
        sink = MySQLSink()
        try:
            connection, channel = _rabbit()
            with closing(connection):
                channel.basic_qos(prefetch_count=1)
                channel.basic_consume(
                    QUEUE, lambda ch, msg, props, body: _deliver(ch, msg, props, body, sink),
                    auto_ack=False,
                )
                channel.start_consuming()
        except (ImportError, KeyError):
            raise
        except Exception as error:
            LOGGER.warning("Reconexión del worker en 2 segundos (%s)", type(error).__name__)
            time.sleep(2)
        finally:
            sink.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("worker", "drain", "stats"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if mode() == "rabbitmq":
        if args.command != "worker":
            parser.error("drain y stats son comandos del modo sqlite.")
        _rabbit_worker()
    elif args.command == "drain":
        print(_encode({"processed": drain_local(_sqlite_path()), **local_stats(_sqlite_path())}))
    elif args.command == "stats":
        print(_encode(local_stats(_sqlite_path())))
    else:
        while True:
            if not drain_local(_sqlite_path()):
                time.sleep(0.25)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass

