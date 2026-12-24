"""The embedding models of this machine.

Search and the worker use whatever model an index version names. Around a change of model that is
two at once, and otherwise one, so a model is loaded when it is first needed.
"""

import logging
from collections.abc import Collection
from threading import Lock

from travelamulet_ai.embedding import MODELS, Embedder, OnnxEmbedder
from travelamulet_ai.models import folder_of

logger = logging.getLogger(__name__)


class LocalModels:
    def __init__(self, models_dir: str, threads: int | None = None) -> None:
        self._models_dir = models_dir
        self._threads = threads
        self._loaded: dict[str, Embedder | None] = {}
        self._loading = Lock()

    def find(self, name: str) -> Embedder | None:
        """Return a model, or None when this machine does not have it. The first call loads it."""
        # Without the lock first: a search must not wait while another model is loaded.
        if embedder := self._loaded.get(name):
            return embedder
        with self._loading:
            if name not in self._loaded:
                self._loaded[name] = self._load(name)
            return self._loaded[name]

    def keep(self, names: Collection[str]) -> None:
        """Forget the other models. A search that is using one finishes with it."""
        with self._loading:
            self._loaded = {name: self._loaded[name] for name in self._loaded if name in names}

    def _load(self, name: str) -> Embedder | None:
        path = folder_of(self._models_dir, name)
        if name not in MODELS or (path and not path.is_dir()):
            logger.error("an index version needs a model that is not here", extra={"model": name})
            return None
        embedder = OnnxEmbedder(MODELS[name], path=path, threads=self._threads)
        logger.info("model loaded", extra={"model": name})
        return embedder
