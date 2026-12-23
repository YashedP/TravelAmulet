"""Re-ranking: a small model reads the question and a passage together."""

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

RERANKER = "Xenova/ms-marco-MiniLM-L-6-v2"


class Reranker(Protocol):
    def score(self, question: str, texts: Sequence[str]) -> list[float]: ...


class CrossEncoder:
    def __init__(self, path: Path | None = None, *, threads: int | None = None) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self._runtime = TextCrossEncoder(
            RERANKER,
            threads=threads,
            specific_model_path=str(path) if path else None,
            cache_dir=str(path) if path else None,
        )

    def score(self, question: str, texts: Sequence[str]) -> list[float]:
        """A probability per text, in the same order.

        The library sorts by length itself. Small batches then keep padding, and memory, low.
        """
        logits = self._runtime.rerank(question, texts, batch_size=8)
        return [1 / (1 + math.exp(-logit)) for logit in logits]
