"""Searcher lifecycle for the read-only browser UI.

The UI never writes an index. It keeps one Searcher and replaces it when the
on-disk index signature changes, which is how an external ``guaipeca index``
run becomes visible without restarting the UI. The replacement is gated: a
candidate is only adopted when its signature was identical before and after
it loaded, so a half-written snapshot is not served.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from ..config import GuaipecaConfig
from ..index import _STABLE_ATTEMPTS

logger = logging.getLogger(__name__)

# ``_STABLE_ATTEMPTS`` — how many times a load that saw the signature change is
# retried before the previous consistent snapshot is kept — lives in the core
# (``guaipeca.index``) and is imported above, so the UI and the MCP request path
# cannot drift to different patience (guaipeca#193).


class IndexUnavailable(Exception):
    """No consistent index snapshot is available to serve."""


class UiState:
    """Owns the embedder, converter and current Searcher for the UI process."""

    def __init__(
        self,
        config: GuaipecaConfig,
        *,
        embedder=None,
        converter=None,
        searcher_factory=None,
    ):
        self.config = config
        self._lock = threading.Lock()
        self._embedder = embedder if embedder is not None else self._build_embedder()
        self._converter = converter if converter is not None else self._build_converter()
        self._searcher_factory = searcher_factory or self._build_searcher
        self._searcher = None
        self._signatures: dict[str, object] | None = None

    # ---- service construction (same parameters as cli._create_services) ----

    def _build_embedder(self):
        from ..embedding import EmbeddingService

        return EmbeddingService(
            model_name=self.config.embedding.model,
            cache_dir=self.config.embedding.cache_dir,
            dimensions=self.config.embedding.dimensions,
            preprocess=self.config.embedding.preprocess,
            cache_ttl_seconds=self.config.embedding.cache_ttl_seconds,
            cache_max_entries=self.config.embedding.cache_max_entries,
        )

    def _build_converter(self):
        from ..converter import Converter

        return Converter(
            cache_dir=str(Path(self.config.indexing.data_dir) / "converted")
        )

    def _build_searcher(self):
        from ..search import Searcher

        return Searcher(
            config=self.config,
            embedding_service=self._embedder,
            converter=self._converter,
        )

    # ---- freshness -------------------------------------------------------

    def signatures_for(self, searcher) -> dict[str, object]:
        """Per-corpus index signatures for *searcher*; missing corpora are None."""
        return {
            name: corpus.index_signature()
            for name, corpus in searcher.corpora.items()
        }

    def get_searcher(self):
        """Return the current consistent Searcher, rebuilding it if needed."""
        searcher = self._searcher
        if searcher is not None and self.signatures_for(searcher) == self._signatures:
            return searcher

        with self._lock:
            searcher = self._searcher
            if searcher is not None and self.signatures_for(searcher) == self._signatures:
                return searcher
            candidate, signatures = self._build_stable()
            self._searcher = candidate
            self._signatures = signatures
            return candidate

    def _build_stable(self):
        """Build and load a candidate only when its files hold still."""
        for attempt in range(1, _STABLE_ATTEMPTS + 1):
            candidate = self._searcher_factory()
            before = self.signatures_for(candidate)
            # ``status`` loads every corpus (metadata, FAISS, hashes, BM25).
            _ = candidate.status
            after = self.signatures_for(candidate)
            if before == after:
                return candidate, after
            logger.warning(
                "index signature changed while loading (attempt %d/%d); "
                "retrying",
                attempt,
                _STABLE_ATTEMPTS,
            )

        if self._searcher is not None:
            logger.warning(
                "index did not stabilise; serving the previous consistent snapshot"
            )
            return self._searcher, self._signatures
        raise IndexUnavailable(
            "the index is being rebuilt; no consistent snapshot is available yet"
        )
