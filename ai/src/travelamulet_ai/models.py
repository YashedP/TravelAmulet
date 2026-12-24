"""Fetch the models search needs: python -m travelamulet_ai.models FOLDER

The image build runs this, so a pod starts without the internet. The revisions are pinned: a
question must be embedded by the same file as the passages.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from travelamulet_ai.embedding import DEFAULT_MODEL
from travelamulet_ai.search.rerank import RERANKER


@dataclass(frozen=True, slots=True)
class Source:
    repository: str
    revision: str
    model_file: str


SOURCES = {
    DEFAULT_MODEL: Source(
        "Qdrant/bge-small-en-v1.5-onnx-Q",
        "aa8f8b060edb00e03bfdd08813a2949946c8ba55",
        "model_optimized.onnx",
    ),
    # The second model of docs/model-switch.md. A version is useless without its model.
    "snowflake/snowflake-arctic-embed-s": Source(
        "Snowflake/snowflake-arctic-embed-s",
        "e596f507467533e48a2e17c007f0e1dacc837b33",
        "onnx/model.onnx",
    ),
    RERANKER: Source(
        "Xenova/ms-marco-MiniLM-L-6-v2",
        "a09144355adeed5f58c8ed011d209bf8ee5a1fec",
        "onnx/model.onnx",
    ),
}
_TOKENIZER_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)


def folder_of(models_dir: str, model: str) -> Path | None:
    return Path(models_dir) / model.rsplit("/", 1)[-1] if models_dir else None


def download(models_dir: Path) -> None:
    from huggingface_hub import snapshot_download

    for model, source in SOURCES.items():
        folder = folder_of(str(models_dir), model)
        snapshot_download(
            source.repository,
            revision=source.revision,
            allow_patterns=[source.model_file, *_TOKENIZER_FILES],
            local_dir=folder,
        )
        sys.stdout.write(f"{model} is in {folder}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m travelamulet_ai.models", description=__doc__)
    parser.add_argument("folder", type=Path)
    download(parser.parse_args().folder)
