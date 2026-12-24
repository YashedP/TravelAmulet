"""Embedding models, run with ONNX."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
from tokenizers import Tokenizer

from travelamulet_ai.wikivoyage.split import TokenCounter

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
# The bge v1.5 models share this vocabulary. Pinned, because the split depends on its counts.
_TOKENIZER_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
_BGE_QUERY = "Represent this sentence for searching relevant passages: "


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    dimensions: int
    # What the model was trained to see in front of a question. A passage gets nothing.
    query_instruction: str = ""


MODELS = {
    model.name: model
    for model in (
        Model("BAAI/bge-small-en-v1.5", 384, _BGE_QUERY),
        Model("BAAI/bge-base-en-v1.5", 768, _BGE_QUERY),
        Model("BAAI/bge-large-en-v1.5", 1024, _BGE_QUERY),
        # The same vocabulary, size, and instruction as bge-small.
        Model("snowflake/snowflake-arctic-embed-s", 384, _BGE_QUERY),
    )
}


class Embedder(Protocol):
    """Turns text into unit vectors, in order."""

    model: Model

    def embed(self, texts: Sequence[str]) -> Iterator[np.ndarray]: ...


class OnnxEmbedder:
    """The same library for questions and for bulk work, so their vectors always agree.

    With coreml=True an Apple GPU does the work. It suits a long run on a Mac, not a server.
    """

    def __init__(
        self,
        model: Model,
        *,
        coreml: bool = False,
        path: Path | None = None,
        threads: int | None = None,
    ) -> None:
        # Loading ONNX Runtime takes a moment, and only this class needs it.
        from fastembed import TextEmbedding

        self.model = model
        self._runtime = TextEmbedding(
            model.name,
            providers=["CoreMLExecutionProvider"] if coreml else None,
            threads=threads,
            specific_model_path=str(path) if path else None,
            # Not used then, but the library insists on a folder it can find.
            cache_dir=str(path) if path else None,
        )

    def embed(self, texts: Sequence[str]) -> Iterator[np.ndarray]:
        yield from self._runtime.embed(texts, batch_size=32)


def embed_query(embedder: Embedder, text: str) -> np.ndarray:
    """Embed a question the way its model expects one, which differs from a passage."""
    return next(iter(embedder.embed([embedder.model.query_instruction + text])))


def load_vocabulary() -> str:
    """Return the bge tokenizer as JSON. The first call on a machine downloads it."""
    return Tokenizer.from_pretrained(DEFAULT_MODEL, revision=_TOKENIZER_REVISION).to_str()


def token_counter(vocabulary: str) -> TokenCounter:
    """Count tokens as the bge models do."""
    tokenizer = Tokenizer.from_str(vocabulary)
    tokenizer.no_truncation()
    tokenizer.no_padding()

    def count(texts: list[str]) -> list[int]:
        return [len(e.ids) for e in tokenizer.encode_batch_fast(texts, add_special_tokens=False)]

    return count
