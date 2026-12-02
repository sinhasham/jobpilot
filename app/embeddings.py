"""Embedding helper (free local model, 384 dims)."""
from functools import lru_cache

import numpy as np

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(MODEL_NAME)


def embed(texts: list[str]) -> np.ndarray:
    """Return L2-normalised embeddings, shape (len(texts), 384)."""
    return _model().encode(texts, normalize_embeddings=True, show_progress_bar=False)


def embed_one(text: str) -> np.ndarray:
    return embed([text])[0]
