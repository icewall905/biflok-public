"""In-process multilingual nearest-neighbor search over safe exemplars."""

import asyncio
from functools import lru_cache, partial
from pathlib import Path

from .catalog import RoutingConfig, defaults

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class NearestNeighbors:
    def __init__(self, cache: Path, *, local_only: bool = True) -> None:
        import numpy as np
        import onnxruntime
        from fastembed import TextEmbedding

        onnxruntime.disable_telemetry_events()
        self.np = np
        self.model = TextEmbedding(MODEL, cache_dir=str(cache), threads=2, local_files_only=local_only)
        self.slots = asyncio.Semaphore(2)
        self.default_rows = self.rows(defaults(None))
        self.index(self.default_rows)

    @staticmethod
    def rows(config: RoutingConfig) -> tuple[tuple[str, str], ...]:
        return tuple((name, example) for name, cap in sorted(config.capabilities.items()) for example in cap.examples)

    @lru_cache(maxsize=4)
    def index(self, rows: tuple[tuple[str, str], ...]):
        vectors = self.np.stack(list(self.model.embed([example for _, example in rows])))
        vectors = vectors / self.np.maximum(self.np.linalg.norm(vectors, axis=1, keepdims=True), 1e-10)
        return vectors

    def search(self, text: str, rows: tuple[tuple[str, str], ...]) -> dict[str, float]:
        if not rows:
            return {}
        vectors = self.index(rows)
        vector = next(iter(self.model.embed([text])))
        vector /= max(self.np.linalg.norm(vector), 1e-10)
        similarities = vectors @ vector
        scores: dict[str, float] = {}
        for (key, _), value in zip(rows, similarities):
            scores[key] = max(scores.get(key, 0), float(value))
        return scores

    def for_config(self, config: RoutingConfig):
        return partial(self, rows=self.rows(config))

    async def __call__(self, text: str, *, rows=None) -> dict[str, float]:
        async with self.slots:
            return await asyncio.to_thread(self.search, text, self.default_rows if rows is None else rows)
