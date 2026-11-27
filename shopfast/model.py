"""Inference for the ShopFast biased matrix factorization artifact (JSON)."""
import json
from pathlib import Path


class Recommender:
    def __init__(self, artifact):
        if artifact["format_version"] != 1:
            raise ValueError("Versión de artefacto incompatible")
        self.model_version = artifact["model_version"]
        self.catalog = artifact["catalog"]
        self.popular_ids = artifact["popular_ids"]
        self.user_factors = artifact["user_factors"]
        self.item_factors = artifact["item_factors"]
        self.user_bias = artifact["user_bias"]
        self.item_bias = artifact["item_bias"]
        self.mean_rating = artifact["mean_rating"]
        self.available = {p["id"] for p in self.catalog if p["available"]}
        self.popularity_rank = {pid: rank for rank, pid in enumerate(self.popular_ids)}

    @classmethod
    def load(cls, path):
        with Path(path).open(encoding="utf-8") as stream:
            return cls(json.load(stream))

    def predict(self, user_id, candidate_ids):
        if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
            raise ValueError("user_id debe ser texto de 1 a 128 caracteres")
        if not isinstance(candidate_ids, list) or len(candidate_ids) > 5000:
            raise ValueError("candidate_ids debe ser una lista de hasta 5000 IDs")
        if any(not isinstance(pid, str) or not pid for pid in candidate_ids):
            raise ValueError("Cada candidato debe ser un ID de producto")
        candidates = self.available.intersection(candidate_ids)
        cold_start = user_id not in self.user_factors
        if cold_start:
            # An ordinal popularity score is meaningful only within this fallback list.
            scores = [(pid, float(len(self.popular_ids) - self.popularity_rank[pid]))
                      for pid in candidates]
        else:
            factors = self.user_factors[user_id]
            bias = self.mean_rating + self.user_bias[user_id]
            scores = []
            for pid in candidates:
                item = self.item_factors.get(pid)
                score = bias + self.item_bias.get(pid, 0)
                if item is not None:
                    score += sum(a*b for a, b in zip(factors, item))
                scores.append((pid, score))
        scores.sort(key=lambda pair: (-pair[1], pair[0]))
        return {"scores": [{"product_id": pid, "score": round(score, 5)}
                           for pid, score in scores],
                "fallback": cold_start, "model_version": self.model_version}
