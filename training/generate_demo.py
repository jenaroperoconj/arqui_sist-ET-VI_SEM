"""Regenerate the explicitly synthetic ShopFast catalog and event log."""
import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
SEED = 1102
CATALOG = {
    "Audio": [("Audífonos Bluetooth", 39990), ("Parlante portátil", 29990), ("Barra de sonido", 89990), ("Micrófono USB", 44990)],
    "Computación": [("Teclado mecánico", 59990), ("Mouse inalámbrico", 19990), ("Monitor 24 pulgadas", 129990), ("Hub USB-C", 24990)],
    "Fotografía": [("Trípode de viaje", 29990), ("Luz LED", 34990), ("Cámara compacta", 249990), ("Tarjeta SD", 19990)],
    "Hogar conectado": [("Enchufe inteligente", 14990), ("Lámpara Wi-Fi", 11990), ("Sensor de puerta", 16990), ("Timbre con cámara", 59990)],
    "Telefonía": [("Cargador USB-C", 21990), ("Batería externa", 29990), ("Soporte de escritorio", 9990), ("Cable trenzado", 7990)],
    "Videojuegos": [("Control inalámbrico", 49990), ("Mousepad extendido", 14990), ("Volante de carreras", 149990), ("Base de carga", 24990)],
    "Redes": [("Router Wi-Fi", 59990), ("Extensor de red", 29990), ("Switch gigabit", 24990), ("Adaptador Ethernet", 16990)],
    "Almacenamiento": [("SSD portátil", 74990), ("Disco externo", 64990), ("Pendrive USB", 9990), ("Lector de tarjetas", 12990)],
}


def write_csv(name, columns, rows):
    with (DATA / name).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    DATA.mkdir(exist_ok=True)
    rng = random.Random(SEED)
    catalog = []
    for category, products in CATALOG.items():
        for name, price in products:
            pid = f"p{len(catalog)+1:03}"
            catalog.append(dict(id=pid, name=name, category=category, price_clp=price,
                                available=int(pid != "p032")))
    write_csv("catalog.csv", ["id", "name", "category", "price_clp", "available"], catalog)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = []

    def event(uid, product_id, kind, day, rating="", context_product_id=""):
        when = start + timedelta(days=day, seconds=rng.randrange(86400))
        events.append(dict(user_id=uid, product_id=product_id, type=kind, rating=rating,
                           timestamp=when.isoformat(), context_product_id=context_product_id))

    categories = list(CATALOG)
    eligible = [p for p in catalog if p["available"]]
    for i in range(80):
        uid = f"u{i+1:03}"
        primary = categories[i % len(categories)]
        secondary = categories[(i+1+i//8%6) % len(categories)]
        if i < 72:
            for p in rng.sample(eligible, 22):
                center = 4.8 if p["category"] == primary else 3.9 if p["category"] == secondary else 2.0
                rating = min(5, max(1, round(rng.gauss(center, 0.55))))
                event(uid, p["id"], "rating", rng.randrange(28), rating)
                if rng.random() < (0.63 if rating >= 4 else 0.07):
                    event(uid, p["id"], "purchase", rng.randrange(28))
        for day in (32, 63):
            # Product viewed before the purchase; it is a query context, never a label.
            view = rng.choice(eligible)["id"]
            pool = [p for p in eligible if p["id"] != view]
            for _ in range(2):
                weights = [10 if p["category"] == primary else 3 if p["category"] == secondary else 0.18 for p in pool]
                chosen = rng.choices(pool, weights=weights)[0]
                event(uid, chosen["id"], "purchase", day + rng.randrange(14), context_product_id=view)
                pool.remove(chosen)
    events.sort(key=lambda e: (e["timestamp"], e["user_id"], e["product_id"]))
    for i, e in enumerate(events, start=1):
        e["event_id"] = f"e{i:06}"
    write_csv("events.csv", ["event_id", "timestamp", "user_id", "product_id", "type", "rating", "context_product_id"], events)


if __name__ == "__main__":
    main()
