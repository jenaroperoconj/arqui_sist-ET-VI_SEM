"""Train biased SVD and evaluate two ranking sizes on fixed temporal holdouts."""
import csv
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from shopfast.model import Recommender

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ARTIFACTS = ROOT / "artifacts"
VALIDATION_START = "2026-02-01"
TEST_START = "2026-03-01"
PARAMETERS = {"factors": 50, "epochs": 20, "learning_rate": 0.015,
              "regularization": 0.02, "seed": 1102}


def read_csv(name):
    with (DATA / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def load_data():
    catalog = read_csv("catalog.csv")
    for p in catalog:
        p["price_clp"] = int(p["price_clp"])
        p["available"] = bool(int(p["available"]))
    return catalog, read_csv("events.csv")


def fit(catalog, history):
    ratings = [(e["user_id"], e["product_id"], int(e["rating"]))
               for e in history if e["type"] == "rating"]
    if not ratings:
        raise ValueError("Faltan valoraciones en el período de entrenamiento")
    rng = random.Random(PARAMETERS["seed"])
    users = sorted({u for u, _, _ in ratings})
    products = sorted({p for _, p, _ in ratings})
    factors = PARAMETERS["factors"]

    def vectors(ids):
        return {ident: [rng.gauss(0.0, 0.1) for _ in range(factors)] for ident in ids}

    user_vectors, item_vectors = vectors(users), vectors(products)
    user_bias, item_bias = dict.fromkeys(users, 0.0), dict.fromkeys(products, 0.0)
    average = mean(r for _, _, r in ratings)
    lr, reg = PARAMETERS["learning_rate"], PARAMETERS["regularization"]
    for _ in range(PARAMETERS["epochs"]):
        rng.shuffle(ratings)
        for u, p, rating in ratings:
            left, right = user_vectors[u], item_vectors[p]
            estimate = average + user_bias[u] + item_bias[p] + sum(x*y for x, y in zip(left, right))
            error = rating - estimate
            user_bias[u] += lr * (error - reg * user_bias[u])
            item_bias[p] += lr * (error - reg * item_bias[p])
            for k in range(factors):
                x, y = left[k], right[k]
                left[k] += lr * (error*y - reg*x)
                right[k] += lr * (error*x - reg*y)
    purchases = Counter(e["product_id"] for e in history if e["type"] == "purchase")
    ids = sorted((p["id"] for p in catalog if p["available"]), key=lambda pid: (-purchases[pid], pid))
    raw = dict(format_version=1, algorithm="Biased matrix factorization (Funk SVD), SGD",
               implementation="Python standard library", parameters=PARAMETERS,
               train_before_utc=VALIDATION_START, catalog=catalog, mean_rating=average,
               user_bias=user_bias, item_bias=item_bias, user_factors=user_vectors,
               item_factors=item_vectors, popular_ids=ids)
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
    return {**raw, "model_version": f"svd-{digest[:12]}"}


def ratio(a, b):
    return a / b if b else 0.0


def measure(queries, k, model, baseline):
    catalog = model.available
    candidates_seen, recommended = set(), set()
    tp = fp = fn = tn = 0
    precisions, recalls = [], []
    for (user_id, viewed), purchases in queries.items():
        eligible = catalog.difference([viewed]) if k == 5 else catalog
        relevant = purchases & eligible
        if baseline:
            ranking = [pid for pid in model.popular_ids if pid in eligible]
        else:
            result = model.predict(user_id, sorted(eligible))
            ranking = [scored["product_id"] for scored in result["scores"]]
        positive = set(ranking[:k])
        hits = len(positive & relevant)
        tp += hits
        fp += len(positive - relevant)
        fn += len(relevant - positive)
        tn += len(eligible - (relevant | positive))
        precisions.append(ratio(hits, len(positive)))
        recalls.append(ratio(hits, len(relevant)))
        recommended.update(positive)
        candidates_seen.update(eligible)
    pairs = tp + tn + fp + fn
    def metric(v):
        return round(v, 6)
    return {"queries": len(queries), "eligible_pairs": pairs,
            "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
            "accuracy": metric(ratio(tp + tn, pairs)), "precision": metric(ratio(tp, tp + fp)),
            "recall": metric(ratio(tp, tp + fn)), "f1": metric(ratio(2*tp, 2*tp + fp + fn)),
            "macro_precision_at_k": metric(mean(precisions)) if precisions else None,
            "macro_recall_at_k": metric(mean(recalls)) if recalls else None,
            "catalog_coverage": metric(ratio(len(recommended), len(candidates_seen)))}


def evaluate(model, events):
    results = {}
    for k in (10, 5):
        queries = defaultdict(set)
        for event in events:
            if event["type"] == "purchase":
                view = event["context_product_id"] if k == 5 else ""
                queries[(event["user_id"], view)].add(event["product_id"])
        cohorts = {"all": queries,
                   "known": {q: v for q, v in queries.items() if q[0] in model.user_factors},
                   "cold": {q: v for q, v in queries.items() if q[0] not in model.user_factors}}
        results[f"top{k}"] = {
            cohort: {name: measure(subset, k, model, baseline)
                     for name, baseline in (("svd_with_fallback", False), ("popularity", True))}
            for cohort, subset in cohorts.items()
        }
    return results


def main():
    catalog, events = load_data()
    train = [e for e in events if e["timestamp"][:10] < VALIDATION_START]
    validation = [e for e in events if VALIDATION_START <= e["timestamp"][:10] < TEST_START]
    test = [e for e in events if e["timestamp"][:10] >= TEST_START]
    raw = fit(catalog, train)
    model = Recommender(raw)
    report = {"dataset": "ShopFast synthetic electronics v1", "synthetic": True,
              "model_version": model.model_version, "implementation": raw["implementation"],
              "parameters": PARAMETERS, "validation_from_utc": VALIDATION_START, "test_from_utc": TEST_START,
              "catalog_products": len(catalog), "eligible_products": len(model.available),
              "train_users": len(model.user_factors), "train_ratings": sum(e["type"] == "rating" for e in train),
              "train_purchases": sum(e["type"] == "purchase" for e in train),
              "validation_purchases": len(validation), "test_purchases": len(test),
              "dataset_sha256": {n: hashlib.sha256((DATA / n).read_bytes()).hexdigest()
                                 for n in ("catalog.csv", "events.csv")},
              "zero_denominator": "0 for ratios; null for macro means without queries",
              "ground_truth": "Purchased in the holdout window. Unobserved eligible pairs count as negatives.",
              "validation": evaluate(model, validation), "test": evaluate(model, test)}
    ARTIFACTS.mkdir(exist_ok=True)
    (ARTIFACTS / "model.json").write_text(json.dumps(raw, ensure_ascii=False, separators=(",", ":")) + "\n",
                                          encoding="utf-8", newline="\n")
    (ARTIFACTS / "evaluation.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                               encoding="utf-8", newline="\n")
    print(f"{model.model_version}: {report['train_ratings']} ratings, {len(test)} test purchases")
    for k in (10, 5):
        metrics = report["test"][f"top{k}"]["all"]
        print(f"Top {k}: F1={metrics['svd_with_fallback']['f1']}, "
              f"popularity F1={metrics['popularity']['f1']}")


if __name__ == "__main__":
    main()
