"""Multi-corpus weighted search.

Searches across all configured corpora, applies corpus weights, merges and sorts results.
Supports hybrid BM25 + FAISS dense search with Reciprocal Rank Fusion (RRF).
ToC-aware features: section aggregation, section filtering, keyword re-ranking.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from . import discovery, targets
from . import target_id as tid
from .config import GuaipecaConfig
from .domains import (
    DomainConfigError,
    labels_by_id,
    load_assigner,
    load_taxonomy,
    taxonomy_path_for,
)
from .embedding import EmbeddingService
from .index import CorpusIndex

logger = logging.getLogger(__name__)

# Maximum query length to prevent DoS via memory exhaustion
MAX_QUERY_LENGTH = 10_000
# Maximum section_filter length: a section id or heading prefix, not prose.
# Bounds the O(chunks x filter_len) scan in the section matcher.
MAX_SECTION_FILTER_LENGTH = 4096

# §5.5's bounds on the narrowing lists (§11: the handler caps the RAW list,
# before dedupe, so a repeated id cannot be used to smuggle in a longer one).
MAX_SCOPE_TARGETS = 20
MAX_SCOPE_DOMAINS = 16


@dataclass(frozen=True)
class CorpusScope:
    """One corpus's narrowed candidate set (guaipeca#253).

    ``positions`` are indices into the chunk list of the pinned generation —
    never paths or ids, which are path-sensitive and could be mislabelled by a
    reload between resolution and retrieval.  ``inferred`` holds the positions
    whose document was kept **only** by an inferred assignment, which is what
    puts ``domain_match: "inferred"`` on a row.
    """

    positions: tuple[int, ...]
    inferred: frozenset[int] = frozenset()


def _matches_section_filter(filter_lower: str, heading_path) -> bool:
    """The legacy section matcher, verbatim.

    A filter matches a chunk when its lower-cased value is a prefix of the
    joined heading path, a substring of it, or occurs in any single heading
    (the three clauses of the inline loop in
    :meth:`Searcher._search_with_section_filter`).  The substring clause is what
    lets ``'udit'`` select an ``Audit pack`` section; the scoped resolver used
    to carry a stricter copy (``==`` or ``startswith``), which is why one filter
    selected rows on the legacy path and nothing on the scoped one (F2, ruling
    U2).  Both paths call this, so there is one rule, not two that agree.
    """
    joined_lower = " ".join(heading_path).lower()
    return (
        joined_lower.startswith(filter_lower)
        or filter_lower in joined_lower
        or any(filter_lower in heading.lower() for heading in heading_path)
    )


def _section_positions(chunks, section_filter: str) -> set[int]:
    """Positions of every chunk in a section the legacy matcher accepts.

    The grouping is the legacy path's: chunks sharing a ``section_id`` form one
    section, a direct ``section_id`` equality wins, and otherwise one matching
    heading selects the whole section.  The scoped resolver uses this for both
    "does this filter name a section" and "which chunks does it select", so the
    existence test and the selection cannot disagree.
    """
    filter_lower = section_filter.lower()
    by_section: dict[str, list[int]] = {}
    for pos, chunk in enumerate(chunks):
        if chunk.section_id:
            by_section.setdefault(chunk.section_id, []).append(pos)
    selected: set[int] = set()
    for section_id, positions in by_section.items():
        if section_id == section_filter:
            selected.update(positions)
            continue
        for pos in positions:
            chunk = chunks[pos]
            if chunk.heading_path and _matches_section_filter(
                filter_lower, chunk.heading_path
            ):
                selected.update(positions)
                break
    return selected


class _RowFields:
    """§5.5's two unconditional row fields, plus the conditional match marker.

    Chunks mode with neither new parameter reads **no** ``registry.json`` and
    **no** ``document_records.json``: the owning handle and the inherited
    assignments are already on every chunk's metadata, written by the index
    producer (guaipeca#259).  The registry is read only for a chunk indexed
    before that producer existed, and the records only for document rows
    (whose ``domains`` are the document's own, with ``authored`` provenance).

    ``target_id`` on a registry miss is ``None`` **with the key present** (D1):
    §5.5 makes the field unconditional, so a row whose shape depended on the
    index's provenance would break any consumer reading ``row["target_id"]``.
    """

    def __init__(self, searcher: Searcher, corpora, snapshots, scopes=None):
        self.searcher = searcher
        self.corpora = list(corpora)
        self.snapshots = snapshots or {}
        self.scopes = scopes or {}
        # A caller that built a partial Searcher (a test double standing in for
        # a corpus) has no assigners: no taxonomy is active, so a record with
        # no stored list renders an empty array rather than the default report.
        taxonomy = (
            searcher._active_taxonomy()
            if getattr(searcher, "_domain_assigners", None) else None
        )
        self.taxonomy_version = taxonomy.version if taxonomy is not None else None
        self._chunk_lists: dict[str, list] = {}
        self._by_id: dict[str, dict] = {}
        self._pos_by_id: dict[str, dict] = {}
        self._registries: dict[str, object] = {}
        self._records: dict[str, dict] = {}

    # ---- per-corpus state, loaded only when a shape needs it ------------

    def _chunk_list(self, name: str) -> list:
        if name not in self._chunk_lists:
            snapshot = self.snapshots.get(name)
            if snapshot is None:
                index = self.searcher.corpora[name]
                with index._rwlock.read_lock():
                    index._load()
                    snapshot = index._snapshot_state()
            chunks = list(snapshot[0])
            self._chunk_lists[name] = chunks
            self._by_id[name] = {chunk.id: chunk for chunk in chunks}
            self._pos_by_id[name] = {
                chunk.id: pos for pos, chunk in enumerate(chunks)
            }
        return self._chunk_lists[name]

    def _registry(self, name: str):
        if name not in self._registries:
            index = self.searcher.corpora.get(name)
            loader = getattr(index, "_load_registry", None)
            self._registries[name] = loader() if loader is not None else None
        return self._registries[name]

    def _record_map(self, name: str) -> dict:
        if name not in self._records:
            index = self.searcher.corpora.get(name)
            loader = getattr(index, "_load_document_records", None)
            self._records[name] = loader() if loader is not None else {}
        return self._records[name]

    def _handle_for_path(self, name: str, source_path: str) -> str | None:
        registry = self._registry(name)
        return registry.handle_for_path(source_path) if registry is not None else None

    def _document_target(self, name: str, source_path: str) -> str | None:
        handle = self._handle_for_path(name, source_path)
        if handle is None:
            return None
        return tid.format_target_id("document", name, handle)

    # ---- chunk rows ------------------------------------------------------

    def decorate_chunks(self, rows: list[dict]) -> list[dict]:
        for row in rows:
            name = row.get("corpus", "")
            chunk_id = row.get("chunk_id", "")
            stable_id = chunk_id.split(":", 1)[1] if ":" in chunk_id else None
            if name and name not in self._chunk_lists:
                self._chunk_list(name)
            chunk = self._by_id.get(name, {}).get(stable_id) if name else None
            if chunk is None and name:
                # Not from the pinned snapshot (should not happen): the keys
                # are still unconditional, so state what is known.
                row["target_id"] = self._document_target(
                    name, row.get("source_path", "")
                )
                row["domains"] = discovery.row_domains(
                    None, self.taxonomy_version
                )
                continue
            if chunk is None:
                continue

            metadata = chunk.metadata or {}
            handle = metadata.get(targets.DOC_HANDLE_KEY)
            if handle is None:
                # A corpus indexed before #259: the path-keyed lookup is the
                # fallback, and it costs a registry read, not a scan.
                handle = self._handle_for_path(name, chunk.source_path)
            row["target_id"] = (
                tid.format_target_id("document", name, handle)
                if handle else None
            )
            # §7.2's three-way rule: a stored list (empty included) as stored,
            # a missing one as the reserved `default` report when a taxonomy
            # is active.  On a chunk the entries are the producer's projected
            # (`inherited`) view, which is exactly what the note asks for.
            row["domains"] = discovery.row_domains(metadata, self.taxonomy_version)

            pos = self._pos_by_id.get(name, {}).get(stable_id)
            scope = self.scopes.get(name)
            if scope is not None and pos is not None and pos in scope.inferred:
                row["domain_match"] = "inferred"
        return rows

    # ---- document rows ---------------------------------------------------

    def decorate_documents(self, rows: list[dict]) -> list[dict]:
        """The document's own assignments, with their authored provenance."""
        for row in rows:
            name = row.get("corpus", "")
            source_path = row.get("source_path", "")
            handle = self._handle_for_path(name, source_path) if name else None
            if handle is None:
                # Keep what the representative chunk row carried: a `None`
                # target and its inherited list are the honest answer.
                continue
            row["target_id"] = tid.format_target_id("document", name, handle)
            record = self._record_map(name).get(handle)
            row["domains"] = discovery.row_domains(
                record, self.taxonomy_version
            )
        return rows

    # ---- section rows ----------------------------------------------------

    def decorate_sections(self, rows: list[dict]) -> list[dict]:
        """The section target where the heading is unique, else the document's."""
        for row in rows:
            name = row.get("corpus", "")
            heading = row.get("heading", "")
            handle = self._handle_for_path(
                name, row.get("source_path", "")
            ) if name else None
            if handle is None:
                row["target_id"] = None
                continue
            registry = self._registry(name)
            entry = registry.document(handle) if registry is not None else None
            section = (
                entry.get("sections", {}).get(heading)
                if entry is not None and heading else None
            )
            if section is not None:
                row["target_id"] = tid.format_target_id(
                    "section", name, section["handle"]
                )
            else:
                # No section target: a repeated `##` heading, or the
                # pseudo-section of an unstructured document (§3.2).
                row["target_id"] = tid.format_target_id(
                    "document", name, handle
                )
        return rows


class Searcher:
    """Multi-corpus weighted search with optional hybrid BM25 fusion."""

    def __init__(
        self,
        config: GuaipecaConfig,
        embedding_service: EmbeddingService,
        converter=None,
    ):
        """
        Args:
            config: Full Guaipeca config.
            embedding_service: EmbeddingService for query embedding.
            converter: Document converter instance.
        """
        self.config = config
        self.embedder = embedding_service
        # Document converter for reading non-text sources (PDF, DOCX, ...).
        # Falls back to a default Converter so document reading works even
        # when the caller did not supply one.
        if converter is None:
            from . import services
            converter = services.build_default_converter()
        self.converter = converter

        # Build corpus indexes
        self.corpora: dict[str, CorpusIndex] = {}
        # Per-corpus index-time domain assignment (guaipeca#257). The taxonomy
        # is deployment-level, the overrides are per corpus. A broken deployment
        # file is recorded on the corpus itself, whose build then refuses to run;
        # every read route stays up, because a broken deployment file is not a
        # query error.
        self._domain_assigners: dict[str, object] = {}
        # The active taxonomy's labels, embedded once per refresh (guaipeca#252,
        # P8): ``(ids, id -> label, matrix)``.  Embedding a label per call, or a
        # document per candidate, is the latency bug the ranking must not have.
        self._label_index: tuple | None = None
        for corpus_cfg in config.corpora:
            self.corpora[corpus_cfg.name] = CorpusIndex(
                corpus=corpus_cfg,
                chunking=config.chunking,
                indexing=config.indexing,
                embedding_service=embedding_service,
                converter=converter,
            )
        self.refresh_domain_assigners()

    def search(
        self,
        query: str,
        top_k: int = 5,
        corpora: list[str] | None = None,
        hybrid: bool | None = None,
        return_mode: str = "chunks",
        max_chars: int | None = None,
        section_mode: bool = False,
        section_filter: str | None = None,
        dedup_sections: bool = False,
        max_distance: float | None = None,
        targets: list[str] | None = None,
        domains: list[str] | None = None,
    ) -> dict:
        """
        Search across corpora.

        Args:
            query: Search query text.
            top_k: Total results to return (across all corpora).
            corpora: Optional list of corpus names to search. None = all.
            hybrid: Enable BM25 hybrid search. None = use config default (search.hybrid).
            return_mode: Result granularity -- "chunks" (default), "documents", or "auto".
            max_chars: Threshold for auto mode. None = use config default (search.max_chars).
            section_mode: If True, group results by section and return full section text.
            section_filter: If specified, restrict search to chunks within the given section.
            dedup_sections: If True, collapse results sharing a section_id, keeping only
                the best-scoring chunk per section. Improves diversity by preventing
                near-duplicate chunks from the same section crowding the results.
            max_distance: Relevance floor for dense hits, as 1 - cosine similarity.
                None = use the corpus/search config value, if any. Dense hits are
                filtered BEFORE RRF fusion so off-topic chunks cannot pollute the
                per-set min-max normalisation. BM25-only hits are never filtered.
            targets: Target ids (``gpc://<corpus>/<kind>/<handle>``) to restrict the
                candidate set to. Omit = no target narrowing; an explicit ``[]``
                selects nothing (an empty success, like ``corpora: []``).
            domains: Domain ids to keep targets by, matched against the **stored**
                assignment. Same empty-list rule as ``targets``.

        The two narrowing inputs are applied *inside* retrieval (the dense and
        lexical candidate sets are restricted before ranking), never as a
        post-filter, and they do not change how a surviving candidate scores.

        Returns:
            Dict with results, total, query, return_mode. When a relevance floor was
            active and nothing survived it, an empty SUCCESS with
            ``max_distance_applied`` and ``filtered_by_distance``.
        """
        # Validate top_k
        if top_k < 1:
            return {"results": [], "total": 0, "query": query, "error": "top_k must be >= 1"}

        if not query.strip():
            return {"results": [], "total": 0, "query": query, "error": "query required"}

        # Validate query length
        if len(query) > MAX_QUERY_LENGTH:
            return {
                "results": [],
                "total": 0,
                "query": query[:100] + "...",
                "error": f"Query too long ({len(query)} chars, max {MAX_QUERY_LENGTH})",
            }

        # Validate return_mode
        if return_mode not in ("chunks", "documents", "auto"):
            return {
                "results": [],
                "total": 0,
                "query": query,
                "error": f"Invalid return_mode: {return_mode!r}. Must be 'chunks', 'documents', or 'auto'.",
            }

        # Validate section_filter: it is a section id or heading prefix, not
        # prose. Type, length and emptiness are checked here, before any
        # corpus access: a non-string raised TypeError before any corpus
        # access, and a falsy non-string ([] / {} / ()) silently ran an
        # unfiltered dense search. Length comes before strip() so an over-cap
        # value is rejected without being scanned. The accepted value is then
        # normalized once, because the matcher compares it verbatim. Enforced
        # once here, before any corpus access or embedding; the MCP handler
        # already turns result["error"] into an isError, so there is
        # deliberately no second check downstream. True is rejected by the
        # same isinstance test: bool is an int subclass, not a str.
        if section_filter is not None:
            if not isinstance(section_filter, str):
                return {
                    "results": [],
                    "total": 0,
                    "query": query,
                    "error": (
                        "section_filter must be a string, got "
                        f"{type(section_filter).__name__}"
                    ),
                }
            if len(section_filter) > MAX_SECTION_FILTER_LENGTH:
                return {
                    "results": [],
                    "total": 0,
                    "query": query,
                    "error": (
                        f"section_filter too long ({len(section_filter)} chars, "
                        f"max {MAX_SECTION_FILTER_LENGTH})"
                    ),
                }
            section_filter = section_filter.strip()
            if not section_filter:
                return {
                    "results": [],
                    "total": 0,
                    "query": query,
                    "error": "section_filter must not be empty",
                }

        # Determine max_chars threshold
        chars_threshold = max_chars if max_chars is not None else self.config.search.max_chars

        # Determine which corpora to search. None means all; an explicit empty
        # list means "search nothing" — an empty success, not the old falsy
        # fallthrough to every corpus, and not an error. Duplicates are
        # deduped in order: a name twice is a typo, not a request to pay for
        # the search twice. The MCP handler caps the RAW list before it gets
        # here, so dedupe cannot be used to smuggle in 1000 entries.
        if corpora is None:
            search_corpora = list(self.corpora.keys())
        elif not corpora:
            return {"results": [], "total": 0, "query": query}
        else:
            search_corpora = list(dict.fromkeys(corpora))
        for name in search_corpora:
            if name not in self.corpora:
                return {"results": [], "total": 0, "query": query, "error": f"corpus not found: {name}"}

        # Determine hybrid mode: explicit param overrides config
        use_hybrid = hybrid if hybrid is not None else self.config.search.hybrid

        # Pin one generation per corpus for the whole request (Q3): the
        # pre-flight reads, the BM25 refusal, and the dense+BM25 pair below
        # all read this snapshot, so a reload landing mid-request cannot mix
        # two generations in one RRF fusion.
        scope_requested = targets is not None or domains is not None
        snapshots = {}
        scope_stores: dict[str, dict] = {}
        total_indexed = 0
        for name in search_corpora:
            corpus_idx = self.corpora[name]
            # Access stats under read lock to check ntotal
            with corpus_idx._rwlock.read_lock():
                corpus_idx._load()
                # One snapshot: a reload may swap these between two reads (F10).
                if scope_requested:
                    # Chunk list and the metadata of its generation in one
                    # critical section (F4): a scope resolves positions inside
                    # one build, so the records it reads must be that build's.
                    snapshot, scope_stores[name] = (
                        corpus_idx.pinned_scope_snapshot()
                    )
                else:
                    snapshot = corpus_idx._snapshot_state()
            snapshots[name] = snapshot
            chunks, faiss_index, bm25 = snapshot
            if faiss_index and faiss_index.ntotal > 0:
                total_indexed += faiss_index.ntotal
            # A populated BM25 index also means the corpus has indexed
            # content: a corpus with chunks but zero FAISS vectors (e.g.
            # a partially written index) must not be reported as empty.
            if bm25 is not None:
                total_indexed += len(chunks)

        if total_indexed == 0:
            return {
                "results": [],
                "total": 0,
                "query": query,
                "error": "No indexed content found. Run 'guaipeca index' first.",
            }

        if use_hybrid:
            # Hybrid must not degrade silently (AC5). A corpus whose BM25
            # generation is missing — a killed publish, a bm25s-less install —
            # used to fuse dense hits with nothing and return them as if the
            # hybrid had run. Refusing here makes the loss visible and matches
            # the BM25-only path's envelope byte for byte.
            missing_error = self._missing_bm25_error(
                search_corpora, snapshots=snapshots
            )
            if missing_error is not None:
                return {
                    "results": [], "total": 0, "query": query,
                    "error": missing_error,
                }

        # Resolve a target/domain narrowing once, before retrieval. A scope is
        # a per-corpus set of chunk positions from the same pinned snapshot the
        # retrieval below scores (a position is only a position inside one
        # generation), plus the "kept only by an inferred assignment" marker.
        # No parameter = no resolution at all, which is what keeps an unscoped
        # chunks search at zero registry reads.
        scopes: dict[str, CorpusScope] | None = None
        if scope_requested:
            scopes, scope_error = self._resolve_scope(
                query, targets, domains, search_corpora, snapshots,
                section_filter=section_filter,
                scope_stores=scope_stores,
                hybrid=use_hybrid,
            )
            if scope_error is not None:
                return scope_error

        # If section_filter is specified, use section-restricted search. With
        # a target/domain scope the filter is applied as an intersection of
        # positions inside the shared pipeline instead, because the legacy
        # method bypasses dedup_sections, section_mode, return_mode/max_chars
        # and the return_mode envelope field (premises C9): routing a scoped
        # call there would fail C1 the moment `return_mode="documents"` was
        # used with a target.
        if section_filter and scopes is None:
            return self._search_with_section_filter(
                query, top_k=top_k,
                corpora=search_corpora, hybrid=use_hybrid,
                section_filter=section_filter,
                max_distance=max_distance,
                snapshots=snapshots,
            )

        # The scope keyword is passed **only** when one was resolved: an
        # unscoped call stays the existing call, argument for argument, which
        # is what lets a test double and every current caller keep its shape.
        scopes_by_name = scopes or {}

        # Embed query (always needed for dense search)
        query_vector = self.embedder.embed_query(query)

        # Search each corpus (get top_k from each, then merge)
        all_results = []
        per_corpus_k = top_k * 2  # over-fetch for better merge
        filtered_by_distance = 0
        floor_active = False

        if use_hybrid:
            # Hybrid mode: run both dense and BM25, fuse with RRF
            for name in search_corpora:
                corpus_idx = self.corpora[name]
                snapshot = snapshots[name]
                floor = self._resolve_max_distance(name, max_distance)
                if floor is not None:
                    # The floor compares against cosine similarity. On an index
                    # that does not rank by inner product that comparison is
                    # wrong in direction, not just imprecise, so refuse rather
                    # than mis-filter. Plain search stays available either way.
                    corpus_idx._check_dense_metric(
                        snapshot[1], require_floor=True
                    )
                narrowing = (
                    {"scope": scopes_by_name[name].positions}
                    if name in scopes_by_name else {}
                )
                dense_results = corpus_idx.search(
                    query_vector, top_k=per_corpus_k, snapshot=snapshot,
                    **narrowing,
                )
                if floor is not None:
                    floor_active = True
                    dense_results, dropped = self._filter_by_distance(dense_results, floor)
                    filtered_by_distance += dropped
                sparse_results = corpus_idx.search_bm25(
                    query, top_k=per_corpus_k, snapshot=snapshot,
                    **narrowing,
                )
                fused = self._rrf_fuse(
                    dense_results, sparse_results, top_k=per_corpus_k,
                    corpus_weight=corpus_idx.corpus.weight,
                )
                all_results.extend(fused)
        else:
            # Dense-only mode (original behavior)
            for name in search_corpora:
                corpus_idx = self.corpora[name]
                snapshot = snapshots[name]
                floor = self._resolve_max_distance(name, max_distance)
                if floor is not None:
                    corpus_idx._check_dense_metric(
                        snapshot[1], require_floor=True
                    )
                narrowing = (
                    {"scope": scopes_by_name[name].positions}
                    if name in scopes_by_name else {}
                )
                results = corpus_idx.search(
                    query_vector, top_k=per_corpus_k, snapshot=snapshot,
                    **narrowing,
                )
                if floor is not None:
                    floor_active = True
                    results, dropped = self._filter_by_distance(results, floor)
                    filtered_by_distance += dropped
                all_results.extend(results)

        # Sort by weighted score (descending)
        all_results.sort(key=lambda r: r["score"], reverse=True)

        # Apply ToC re-ranking if enabled (Phase 5)
        if getattr(self.config.search, 'toc_rerank', False):
            all_results = self._rerank_by_toc(all_results, query)
            all_results.sort(key=lambda r: r["score"], reverse=True)

        # Apply section de-duplication if requested
        if dedup_sections:
            all_results = self._dedup_by_section(all_results)

        # Trim to top_k
        final = all_results[:top_k]

        # §5.5: `target_id` and `domains` are unconditional on every result
        # shape.  Decorating the chunk rows here — before any shape is built
        # from them — is what keeps the fields on the `documents`, `auto` and
        # `section_mode` shapes without a second copy of the rule.
        fields = _RowFields(self, search_corpora, snapshots, scopes)
        fields.decorate_chunks(final)

        # The legacy path echoes `section_filter` on every envelope it returns
        # (`:1799-1836`); a scoped call that applied one does the same, so a
        # caller can tell a narrowed answer from an unnarrowed one (F2).
        section_keys = (
            {"section_filter": section_filter}
            if section_filter is not None else {}
        )

        # An all-filtered search is an empty SUCCESS: nothing passed the floor,
        # so there is no least-bad chunk to fall back to. The envelope says the
        # floor was active and how many hits it removed, so an empty result can
        # be attributed to filtering rather than to a broken index.
        if floor_active and not all_results:
            return {
                "results": [],
                "total": 0,
                "query": query,
                "max_distance_applied": True,
                "filtered_by_distance": filtered_by_distance,
                **section_keys,
            }

        # A partial filter is the common case, and it must be visible too: a
        # shrunk result set with no explanation is indistinguishable from a
        # query that simply matched less. Merged into every envelope below
        # when a floor was active, so `total` can be attributed to filtering.
        floor_keys = (
            {"max_distance_applied": True, "filtered_by_distance": filtered_by_distance}
            if floor_active
            else {}
        )

        # If section_mode is True, aggregate results by section (Phase 2)
        if section_mode:
            return {
                **self._aggregate_sections(
                    final, query, use_hybrid, fields=fields
                ),
                **section_keys,
            }

        # Apply return_mode
        if return_mode == "documents":
            final = self._collapse_to_documents(final)
            fields.decorate_documents(final)
            return {
                "results": final,
                "total": len(final),
                "query": query,
                "hybrid": use_hybrid,
                "return_mode": "documents",
                **floor_keys,
                **section_keys,
            }
        elif return_mode == "auto":
            chunks_size = self._estimate_chunks_size(final)
            if chunks_size < chars_threshold:
                return {
                    "results": final,
                    "total": len(final),
                    "query": query,
                    "hybrid": use_hybrid,
                    "return_mode": "chunks",
                    **floor_keys,
                    **section_keys,
                }
            else:
                final = self._collapse_to_documents(final)
                fields.decorate_documents(final)
                return {
                    "results": final,
                    "total": len(final),
                    "query": query,
                    "hybrid": use_hybrid,
                    "return_mode": "documents",
                    **floor_keys,
                    **section_keys,
                }
        else:
            # chunks mode (default)
            return {
                "results": final,
                "total": len(final),
                "query": query,
                "hybrid": use_hybrid,
                "return_mode": "chunks",
                **floor_keys,
                **section_keys,
            }

    def search_bm25(
        self,
        query: str,
        top_k: int = 5,
        corpora: list[str] | None = None,
    ) -> dict:
        """BM25-only search across selected corpora.

        Merges per-corpus results by score descending. Corpus weight is already
        applied inside ``CorpusIndex.search_bm25`` (index.py:494), so it must
        not be applied again here.

        Fails closed on scope: if any requested corpus has no BM25 index, the
        result is an error naming those corpora and no partial results. A
        corpus that never ran must not look like a corpus with no matches.
        ``corpora=None`` means every configured corpus, so it is subject to the
        same rule.
        """
        if top_k < 1:
            return {"results": [], "total": 0, "query": query, "error": "top_k must be >= 1"}

        if not query.strip():
            return {"results": [], "total": 0, "query": query, "error": "query required"}

        if len(query) > MAX_QUERY_LENGTH:
            return {
                "results": [],
                "total": 0,
                "query": query[:100] + "...",
                "error": f"Query too long ({len(query)} chars, max {MAX_QUERY_LENGTH})",
            }

        # None means all; an explicit [] means "search nothing" — the same
        # contract as search(). A name twice is a typo, not a request to pay
        # for the search twice. The MCP handler caps the raw list, so dedupe
        # cannot be used to smuggle in a longer one.
        if corpora is None:
            search_corpora = list(self.corpora.keys())
        elif not corpora:
            return {"results": [], "total": 0, "query": query}
        else:
            search_corpora = list(dict.fromkeys(corpora))
        for name in search_corpora:
            if name not in self.corpora:
                return {
                    "results": [], "total": 0, "query": query,
                    "error": f"corpus not found: {name}",
                }

        missing_error = self._missing_bm25_error(search_corpora)
        if missing_error is not None:
            return {"results": [], "total": 0, "query": query, "error": missing_error}

        all_results = []
        for name in search_corpora:
            corpus_idx = self.corpora[name]
            hits = corpus_idx.search_bm25(query, top_k=top_k * 2)
            all_results.extend(hits)

        all_results.sort(key=lambda r: r["score"], reverse=True)
        final = all_results[:top_k]
        return {
            "results": final,
            "total": len(final),
            "query": query,
            "mode": "bm25",
            "hybrid": False,
        }

    def _missing_bm25_error(
        self, corpora: list[str], snapshots: dict | None = None
    ) -> str | None:
        """The refusal string for a hybrid/BM25 request over unindexed corpora.

        One function owns this envelope so the BM25-only path, the hybrid path
        and the section-filtered hybrid path cannot word it differently
        (guaipeca#193, AC5): a caller that asks for BM25 gets the same refusal
        whichever entry point it used.

        Fail closed: a requested corpus with no BM25 index is missing scope,
        not an empty match set. Searching the rest and returning its hits would
        make "corpus b never ran" indistinguishable from "corpus b had no
        matches" — and after a killed publish it would silently drop BM25 from
        the fusion.
        """
        no_bm25_error = (
            "No BM25 index found. Re-run 'guaipeca index' with bm25s installed."
        )
        if not corpora:
            # corpora=None with no configured corpora: keep the old envelope.
            return no_bm25_error

        missing_bm25: list[str] = []
        for name in corpora:
            if snapshots is not None and name in snapshots:
                bm25 = snapshots[name][2]
            else:
                corpus_idx = self.corpora[name]
                with corpus_idx._rwlock.read_lock():
                    corpus_idx._load()
                    # Read the retriever from one snapshot (F10): a reload could
                    # otherwise clear it between the load and this check.
                    *_, bm25 = corpus_idx._snapshot_state()
            if bm25 is None:
                missing_bm25.append(name)

        if not missing_bm25:
            return None
        if len(missing_bm25) == len(corpora):
            return no_bm25_error
        names = ", ".join(f"'{name}'" for name in missing_bm25)
        noun = "corpus" if len(missing_bm25) == 1 else "corpora"
        return (
            f"No BM25 index for {noun} {names}. "
            "Re-run 'guaipeca index' with bm25s installed."
        )

    def _resolve_max_distance(self, corpus_name: str, requested: float | None) -> float | None:
        """Effective relevance floor for one corpus.

        Precedence: the corpus's own ``max_distance``, then the per-call value,
        then the global ``search.max_distance``. None everywhere means no floor.
        """
        corpus_cfg = self.config.get_corpus(corpus_name)
        if corpus_cfg is not None and corpus_cfg.max_distance is not None:
            return corpus_cfg.max_distance
        if requested is not None:
            return requested
        return self.config.search.max_distance

    @staticmethod
    def _filter_by_distance(
        dense_results: list[dict], max_distance: float
    ) -> tuple[list[dict], int]:
        """Drop dense hits below the relevance floor.

        Keep hits whose cosine similarity is at least ``1 - max_distance``.
        ``raw_score`` is the cosine similarity (inner product over unit
        vectors), so the comparison is exact. Hits with no ``raw_score`` are
        kept: they did not come from the dense index.

        Returns:
            (kept results, number dropped).
        """
        cutoff = 1.0 - max_distance
        kept = [r for r in dense_results if r.get("raw_score", 1.0) >= cutoff]
        return kept, len(dense_results) - len(kept)

    def _rrf_fuse(
        self,
        dense_results: list[dict],
        sparse_results: list[dict],
        top_k: int,
        corpus_weight: float = 1.0,
    ) -> list[dict]:
        """Fuse dense and sparse results using score-normalized RRF.

        Standard RRF (score = weight / (k + rank)) treats all rank-0
        results equally, regardless of their raw score magnitude. This
        means a strong exact-token BM25 hit (raw_score ~11) gets the same
        fusion boost as a weak dense match (raw_score ~0.001) if both
        are at rank 0.

        Score-normalized fusion combines rank position with normalized
        raw scores:

            fused = weight * (alpha * norm_raw + (1 - alpha) * rrf_rank)

        where norm_raw is the raw_score min-max normalized to [0, 1]
        within each result set, and rrf_rank = 1 / (k + rank + 1).

        This ensures a strong BM25 match outranks a weak dense match
        at the same rank position, without the problems of simply
        bumping bm25_weight (which would regress semantic queries where
        BM25 scores are naturally low).

        Args:
            dense_results: Results from FAISS dense search (already ranked).
            sparse_results: Results from BM25 sparse search (already ranked).
            top_k: Max results to return.

        Returns:
            Fused and ranked list of result dicts.
        """
        k = self.config.search.rrf_k
        dense_weight = self.config.search.dense_weight
        sparse_weight = self.config.search.bm25_weight

        # Score-normalization alpha: how much weight to give the raw score
        # vs the rank position. 0.3 means 30% score quality, 70% rank position.
        # This preserves RRF's robustness while letting strong matches rise.
        alpha = getattr(self.config.search, "fusion_alpha", 0.3)

        scores_map: dict[str, dict] = {}

        # Helper: min-max normalize raw_scores to [0, 1]
        def _normalize(results: list[dict]) -> list[float]:
            if not results:
                return []
            raws = [r.get("raw_score", 0.0) for r in results]
            lo, hi = min(raws), max(raws)
            rng = hi - lo
            if rng < 1e-9:
                return [1.0] * len(results)  # all same → all max
            return [(r - lo) / rng for r in raws]

        # Dense results (rank 0-based)
        dense_norm = _normalize(dense_results)
        for rank, r in enumerate(dense_results):
            cid = r["chunk_id"]
            rrf_rank = 1.0 / (k + rank + 1)
            norm_score = dense_norm[rank] if rank < len(dense_norm) else 0.0
            fused = dense_weight * (alpha * norm_score + (1 - alpha) * rrf_rank)
            if cid not in scores_map:
                scores_map[cid] = dict(r)
                scores_map[cid]["rrf_score"] = 0.0
            scores_map[cid]["rrf_score"] += fused

        # Sparse results (rank 0-based)
        sparse_norm = _normalize(sparse_results)
        for rank, r in enumerate(sparse_results):
            cid = r["chunk_id"]
            rrf_rank = 1.0 / (k + rank + 1)
            norm_score = sparse_norm[rank] if rank < len(sparse_norm) else 0.0
            fused = sparse_weight * (alpha * norm_score + (1 - alpha) * rrf_rank)
            if cid not in scores_map:
                scores_map[cid] = dict(r)
                scores_map[cid]["rrf_score"] = 0.0
            scores_map[cid]["rrf_score"] += fused

        # Sort by RRF score descending
        fused = sorted(
            scores_map.values(),
            key=lambda x: x["rrf_score"],
            reverse=True,
        )

        # Apply the corpus weight, matching the dense-only path where
        # ``index.py`` multiplies the score by ``corpus.weight``. Without
        # this, hybrid mode silently ignores per-corpus weights because
        # the RRF score is rebuilt from rank + normalized raw score.
        # Set score to rrf_score for consistent sorting in merge
        for r in fused:
            r["score"] = r["rrf_score"] * corpus_weight

        return fused[:top_k]

    def _collapse_to_documents(self, chunk_results: list[dict]) -> list[dict]:
        """Collapse chunk results into document-level results.

        Groups chunk results by source_path, reads the full document text
        from disk, and returns one result per unique source document.

        Every chunk dict here comes from ``CorpusIndex._result_dict``, which
        always sets ``source_path``; the transforms between producer and this
        method copy the dict or filter in place. A ``KeyError`` therefore means
        a producer was added that bypasses ``_result_dict``: fix the producer,
        and never re-derive identity from ``location``.

        Document score = best (highest) chunk score from that document.

        Args:
            chunk_results: Sorted list of chunk result dicts.

        Returns:
            List of document-level result dicts, sorted by score descending.
        """
        # Group chunks by the path the index recorded. `location` is a display
        # string (<source_path>#<heading>); it is not a machine-readable key.
        docs: dict[str, dict] = {}
        for chunk in chunk_results:
            source_path = chunk["source_path"]

            if not source_path:
                continue

            # Skip if file no longer exists
            if not os.path.exists(source_path):
                continue

            if source_path not in docs:
                docs[source_path] = {
                    "source_path": source_path,
                    "corpus": chunk.get("corpus", ""),
                    "topic": chunk.get("topic", ""),
                    "score": chunk["score"],
                    "matched_chunks": 1,
                    # The §5.5 fields the chunk row already carries; the
                    # document's own assignments replace ``domains`` in
                    # ``_RowFields.decorate_documents``, but a miss keeps
                    # these rather than dropping the keys.
                    "target_id": chunk.get("target_id"),
                    "domains": chunk.get("domains", []),
                    "domain_match": chunk.get("domain_match"),
                }
            else:
                # Update best score and count
                docs[source_path]["score"] = max(docs[source_path]["score"], chunk["score"])
                docs[source_path]["matched_chunks"] += 1

        # Read full document text for each
        doc_results = []
        for source_path, info in docs.items():
            text = self._read_document_text(source_path)
            if text is None:
                continue

            doc_results.append({
                "source_path": source_path,
                "filename": os.path.basename(source_path),
                "corpus": info["corpus"],
                "topic": info["topic"],
                "score": info["score"],
                "text": text,
                "char_count": len(text),
                "matched_chunks": info["matched_chunks"],
                "target_id": info["target_id"],
                "domains": info["domains"],
            })
            if info["domain_match"] is not None:
                doc_results[-1]["domain_match"] = info["domain_match"]

        # Sort by score descending
        doc_results.sort(key=lambda r: r["score"], reverse=True)
        return doc_results

    def _read_document_text(self, source_path: str) -> str | None:
        """Read a source document's full text, converting non-text formats.

        Plain-text formats (.md/.txt/.markdown) are read directly. All other
        supported formats (PDF, DOCX, PPTX, XLSX, HTML, ...) are routed through
        the converter so they are returned as markdown text rather than being
        mis-decoded as UTF-8 (which would drop the whole document).

        Returns:
            Document text, or None if it could not be read/converted.
        """
        ext = os.path.splitext(source_path)[1].lower()
        try:
            if ext in (".md", ".txt", ".markdown"):
                with open(source_path, "r", encoding="utf-8") as f:
                    return f.read()
            return self.converter.convert(source_path)
        except (OSError, UnicodeDecodeError) as e:
            logger.warning(f"Could not read document {source_path}: {e}")
            return None
        except Exception as e:
            logger.warning(f"Could not convert document {source_path}: {e}")
            return None

    def _dedup_by_section(self, results: list[dict]) -> list[dict]:
        """Collapse results sharing a section_id, keeping the best-scoring chunk per section.

        This improves result diversity by preventing multiple chunks from the
        same document section from crowding the top results. The best-scoring
        chunk from each section is kept; others are dropped.

        Results without a section_id (non-structured docs) are kept as-is.

        Args:
            results: Sorted list of chunk result dicts (descending by score).

        Returns:
            Filtered list with at most one chunk per section_id.
        """
        seen_sections: set[str] = set()
        deduped: list[dict] = []

        for r in results:
            sid = r.get("section_id", "")
            if not sid or sid.startswith("unstructured:"):
                # No section_id or unstructured doc — keep as-is (no dedup)
                deduped.append(r)
                continue
            if sid not in seen_sections:
                seen_sections.add(sid)
                deduped.append(r)

        return deduped

    def _estimate_chunks_size(self, chunk_results: list[dict]) -> int:
        """Estimate total character count of chunk result texts.

        Uses get_chunk to retrieve full text for each chunk result.

        Args:
            chunk_results: List of chunk result dicts.

        Returns:
            Total character count of all chunk texts.
        """
        total = 0
        for chunk in chunk_results:
            chunk_id = chunk.get("chunk_id", "")
            full_chunk = self.get_chunk(chunk_id)
            if full_chunk and "text" in full_chunk:
                total += len(full_chunk["text"])
            else:
                # Fallback: estimate from summary length
                total += len(chunk.get("summary", ""))
        return total

    def get_chunk(self, chunk_id: str) -> dict | None:
        """
        Get full chunk content by chunk_id.

        Args:
            chunk_id: Format "corpus_name:stable_id" (e.g. "epm-docs:a1b2c3d4e5f67890").

        Returns:
            Chunk dict or None if not found.
        """
        if ":" not in chunk_id:
            return None

        corpus_name, stable_id = chunk_id.rsplit(":", 1)
        if corpus_name not in self.corpora:
            return None

        return self.corpora[corpus_name].get_chunk(stable_id)

    def list_documents(self, corpus: str | None = None) -> dict:
        """
        List indexed documents across all corpora or a specific corpus.

        Args:
            corpus: Optional corpus name to filter. None = all corpora.

        Returns:
            Dict with 'documents' list and 'total' count.
        """
        documents = []

        if corpus is not None:
            if corpus not in self.corpora:
                return {"error": f"corpus not found: {corpus}"}
            documents = self.corpora[corpus].list_documents()
        else:
            for corpus_idx in self.corpora.values():
                documents.extend(corpus_idx.list_documents())

        return {
            "documents": documents,
            "total": len(documents),
        }

    def list_targets(
        self,
        corpus: str | None = None,
        kind: str | None = None,
        domains: list[str] | None = None,
        include_stale: bool | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        query: str | None = None,
        min_score: float | None = None,
    ) -> dict:
        """List target ids and metadata, optionally ranked by a query.

        The design note's §5.2 listing surface, extended with the optional
        ``query``, ``min_score`` and page cursor (guaipeca#252, D1/D2).  One
        registry read and one record read per corpus; no conversion; one
        embedding of the query and one cached batch of the taxonomy's labels.

        Args:
            corpus: One corpus name, or None for every configured corpus.
            kind: ``corpus``, ``document`` (default) or ``section``.
            domains: Domain ids to keep targets by; a stored id the active
                taxonomy does not hold is reported, a requested one that it
                does not hold is ``domain_unknown``.
            include_stale: Also list ``stale`` and ``missing`` targets.
            limit: Page size, 1-200 (default 50).
            cursor: Opaque position from a previous ``next_cursor``.
            query: Rank candidates by fastembed cosine on their domain labels;
                BM25 over the descriptor breaks a tie on the score.
            min_score: Caller-supplied floor on the score; requires ``query``.

        Returns:
            ``{targets, total, next_cursor, taxonomy_version, match}``.
        """
        filters = discovery.parse_filters(
            kind=kind,
            limit=limit,
            include_stale=include_stale,
            domains=domains,
            query=query,
            min_score=min_score,
            cursor=cursor,
        )
        if corpus is not None:
            if not isinstance(corpus, str):
                raise discovery.DiscoveryError(
                    "invalid_argument",
                    f"corpus must be a string, got {type(corpus).__name__}",
                )
            if corpus not in self.corpora:
                # The note's §5.6 sentence, kept exactly: an unknown corpus is
                # the one failure that predates this design and keeps its
                # legacy ``{"error": "corpus not found: <name>"}`` shape,
                # with no ``error_code``
                # (``docs/domain-target-model-design.md:587-589``).
                return {"error": f"corpus not found: {corpus}"}

        taxonomy = self._active_taxonomy()
        taxonomy_version = taxonomy.version if taxonomy is not None else None
        labels = labels_by_id(taxonomy)
        if filters.domains:
            for domain_id in filters.domains:
                if domain_id not in labels:
                    # A *requested* id that the active taxonomy does not hold is
                    # an error; a *stored* one is reported without a label (P2).
                    raise discovery.DiscoveryError(
                        "domain_unknown",
                        f"domain id is not in the active taxonomy: {domain_id}",
                        domain_id=domain_id,
                    )

        names = [corpus] if corpus is not None else list(self.corpora)
        if filters.kind == "corpus":
            candidates = self._corpus_candidates(names)
            generations: dict[str, str | None] = {}
        else:
            candidates, generations = self._target_candidates(
                names, filters, taxonomy_version
            )

        # The digest carries the identity of the call **and** of the data the
        # rows were read from: a position is only a position inside one result
        # order, so an index run or a label edit between two pages refuses the
        # cursor instead of skipping a new row or repeating a moved one (F1).
        digest = discovery.cursor_digest(
            corpus=corpus,
            kind=filters.kind,
            domains=filters.domains,
            include_stale=filters.include_stale,
            query=filters.query,
            min_score=filters.min_score,
            generations=generations,
            taxonomy=(
                None
                if taxonomy is None or filters.kind == "corpus"
                else (taxonomy.version, tuple(sorted(labels.items())))
            ),
        )
        ranked = filters.query is not None
        cursor_key = None
        if filters.cursor is not None:
            cursor_key = discovery.decode_cursor(
                filters.cursor, digest, ranked=ranked
            )

        if filters.domains:
            # The filter matches a **stored** assignment, never the rendered
            # row: a record with no stored list carries the reserved
            # ``default`` report, and a report is not an assignment (F2,
            # ``note:418``, §7.2).
            wanted = set(filters.domains)
            candidates = [
                candidate
                for candidate in candidates
                if wanted & {
                    entry.get("id")
                    for entry in candidate.stored_domains or []
                }
            ]

        if ranked:
            ids, labels, matrix = self._label_vectors()
            query_vector = self.embedder.embed_query(filters.query)
            for candidate in candidates:
                score, reasons = discovery.cosine_reasons(
                    query_vector, ids, labels, matrix, candidate.row["domains"]
                )
                candidate.attach_reasons(score, reasons)
                candidate.row["score"] = score
                candidate.row["reasons"] = reasons

        if filters.min_score is not None:
            candidates = [
                candidate for candidate in candidates
                if candidate.score >= filters.min_score
            ]

        # ``total`` counts what the filters kept, before the page: a caller
        # can page without re-deriving the size of its result set.
        total = len(candidates)
        ordered = discovery.order(candidates, query=filters.query)
        match = discovery.ambiguity(ordered, query=filters.query)
        match["no_match"] = total == 0

        page_candidates, next_cursor = discovery.page(
            ordered,
            digest=digest,
            limit=filters.limit,
            cursor_key=cursor_key,
            ranked=ranked,
        )
        return {
            "targets": [dict(candidate.row) for candidate in page_candidates],
            "total": total,
            "next_cursor": next_cursor,
            "taxonomy_version": taxonomy_version,
            "match": match,
        }

    def _active_taxonomy(self):
        """The taxonomy the assigners hold, or ``None`` when none is active.

        One taxonomy per deployment (§7.5): every assigner holds the same
        object, so the first is the answer.
        """
        for assigner in self._domain_assigners.values():
            return assigner.taxonomy
        return None

    def _label_vectors(self):
        """The label vocabulary and its matrix, embedded once per refresh.

        ``(ids, id -> label, matrix)``; ``matrix`` is ``None`` when no taxonomy
        is active.  Cached on the searcher, not on the embedder's own TTL cache,
        so the per-call cost stays one query embed regardless of how many
        labels the taxonomy holds.
        """
        if self._label_index is None:
            taxonomy = self._active_taxonomy()
            labels = labels_by_id(taxonomy)
            ids = tuple(labels)
            matrix = (
                self.embedder.embed([labels[domain_id] for domain_id in ids])
                if ids
                else None
            )
            self._label_index = (ids, labels, matrix)
        return self._label_index

    def _corpus_candidates(self, names: list[str]) -> list[discovery.Candidate]:
        """``kind: corpus`` rows, from ``Searcher.corpora`` and no registry."""
        candidates = []
        for name in names:
            stats = self.corpora[name].stats
            row = discovery.row(
                target_id=tid.format_target_id("corpus", name),
                kind="corpus",
                descriptor=name,
                state="live",
                chunk_count=stats.get("total_chunks", 0),
                last_indexed=None,
                domains_list=[],
            )
            candidates.append(discovery.Candidate(row, name))
        return candidates

    def _target_candidates(
        self, names: list[str], filters: discovery.Filters,
        taxonomy_version: int | None,
    ) -> tuple[list[discovery.Candidate], dict[str, str | None]]:
        """Document or section rows, from one snapshot per corpus.

        Returns the candidates and, per corpus, the generation the snapshot was
        read from — the data identity the page cursor is bound to (F1), and the
        value ``target_snapshot`` already computes (F8).
        """
        candidates = []
        generations: dict[str, str | None] = {}
        for name in names:
            snapshot = self.corpora[name].target_snapshot()
            generations[name] = snapshot["generation"]
            registry = snapshot["registry"]
            records = snapshot["records"]
            for handle, entry in snapshot["documents"].items():
                # The overlay is derived once per document; a section row
                # inherits its document's state rather than re-hashing.
                state = targets.document_state(registry, handle)
                if not filters.include_stale and state != "live":
                    continue
                record = records.get(handle)
                # What the record stores (``None`` when it stores nothing) and
                # what the row renders are different facts: the rendered array
                # synthesises the ``default`` report for a record with none, and
                # the ``domains`` filter matches only the stored one (F2).
                stored = record.get("domains") if isinstance(record, dict) else None
                stored_list = stored if isinstance(stored, list) else None
                rendered = discovery.row_domains(record, taxonomy_version)
                path = entry.get("path", "")
                if filters.kind == "document":
                    row = discovery.row(
                        target_id=tid.format_target_id(
                            "document", name, handle
                        ),
                        kind="document",
                        descriptor=f"{name}:{path}",
                        state=state,
                        chunk_count=(
                            record.get("chunk_count", 0) if record else 0
                        ),
                        last_indexed=(
                            record.get("indexed_at") if record else None
                        ),
                        domains_list=rendered,
                        source_path=path,
                    )
                    candidates.append(
                        discovery.Candidate(row, name, stored_list)
                    )
                    continue
                for info in entry.get("sections", {}).values():
                    section_handle = info["handle"]
                    row = discovery.row(
                        target_id=tid.format_target_id(
                            "section", name, section_handle
                        ),
                        kind="section",
                        descriptor=(
                            f"{name}:{path}#{section_handle[4:]}"
                        ),
                        state=state,
                        chunk_count=None,
                        last_indexed=(
                            record.get("indexed_at") if record else None
                        ),
                        domains_list=list(rendered),
                    )
                    candidates.append(
                        discovery.Candidate(row, name, stored_list)
                    )
        return candidates, generations

    def get_document(self, corpus: str, source_path: str) -> dict | None:
        """
        Get full converted text of a document by corpus and source_path.

        Args:
            corpus: Corpus name.
            source_path: Absolute path to the source file.

        Returns:
            Document dict with text and metadata, or None if not found.
        """
        if corpus not in self.corpora:
            return None

        return self.corpora[corpus].get_document_text(source_path)

    # ---- scoped retrieval (guaipeca#253) --------------------------------

    @staticmethod
    def _scope_list_problem(
        name: str, value, cap: int
    ) -> str | None:
        """The message for a malformed ``targets``/``domains`` list, or None.

        The raw list is checked before it is deduped, so ``[same id] * 21`` is
        refused exactly as 21 distinct ids are: dedupe must not be a way around
        the bound the schema advertises.
        """
        if isinstance(value, str):
            # A bare string would otherwise be iterated character by character,
            # the same slip ``corpora`` already coerces.
            return f"{name} must be a list, not a string"
        if not isinstance(value, list):
            return f"{name} must be a list, got {type(value).__name__}"
        if len(value) > cap:
            return f"{name} takes at most {cap} ids, got {len(value)}"
        for index, item in enumerate(value):
            if not isinstance(item, str):
                return (
                    f"{name}[{index}] must be a string, "
                    f"got {type(item).__name__}"
                )
        return None

    def _scope_positions_by_handle(
        self, chunks, registry
    ) -> dict[str, list[int]]:
        """``document handle -> chunk positions``, from memory only.

        The owning handle is on every chunk's metadata (the producer forces it,
        guaipeca#259), so this leg reads no document.  ``handle_for_path`` is
        the fallback for a chunk indexed before #259 and is a dict lookup, not a
        scan of the sources.
        """
        by_handle: dict[str, list[int]] = {}
        for pos, chunk in enumerate(chunks):
            metadata = chunk.metadata or {}
            handle = metadata.get(targets.DOC_HANDLE_KEY)
            if handle is None:
                handle = registry.handle_for_path(chunk.source_path)
            if handle:
                by_handle.setdefault(handle, []).append(pos)
        return by_handle

    def _resolve_scope(
        self,
        query: str,
        target_ids: list[str] | None,
        domains: list[str] | None,
        search_corpora: list[str],
        snapshots: dict,
        *,
        section_filter: str | None = None,
        scope_stores: dict[str, dict] | None = None,
        hybrid: bool = False,
    ) -> tuple[dict[str, CorpusScope] | None, dict | None]:
        """Turn ``targets``/``domains`` into a per-corpus position set.

        Reads metadata only: the registry, the generation's document records
        and the in-memory chunk list.  A ``targets`` entry naming a document
        costs one state check (the source hash, ≤ ``len(targets)`` ≤ 20 opens,
        which is the price of ``target_stale``); a ``domains``-only call opens
        no source at all.

        ``scope_stores`` is the per-corpus target metadata read **with** the
        chunk snapshot (``CorpusIndex.pinned_scope_snapshot``), so the registry
        and records belong to the generation whose positions are resolved (F4).
        Without it — a direct caller of this private helper — each corpus's
        pinned metadata is read here; the live pointer is never consulted.

        Returns ``(scopes, None)`` or ``(None, error_envelope)``.  A scope that
        selects nothing is a **success with ``total: 0``** (DQ6:351), so an
        empty list of ids is not an error.
        """

        def failure(code: str, message: str, **details) -> dict:
            return {
                "results": [],
                "total": 0,
                "query": query,
                "error": message,
                "error_code": code,
                "error_details": details,
            }

        for name, value, cap in (
            ("targets", target_ids, MAX_SCOPE_TARGETS),
            ("domains", domains, MAX_SCOPE_DOMAINS),
        ):
            if value is None:
                continue
            problem = self._scope_list_problem(name, value, cap)
            if problem is not None:
                return None, failure("invalid_argument", problem)

        # A requested domain id must be in the active taxonomy: that is a
        # statement about the caller's filter, never about a stored
        # assignment, which is reported on the row and does not fail a page
        # (§5.6).  `[]` selects nothing (D4) and needs no taxonomy.
        requested_domains = list(dict.fromkeys(domains or []))
        if scope_stores is None:
            scope_stores = {
                name: self.corpora[name].pinned_scope_snapshot()[1]
                for name in search_corpora
            }
        if requested_domains:
            taxonomy = self._active_taxonomy()
            labels = labels_by_id(taxonomy) if taxonomy is not None else {}
            for domain_id in requested_domains:
                if domain_id not in labels:
                    return None, failure(
                        "domain_unknown",
                        f"domain id is not in the active taxonomy: {domain_id}",
                        domain_id=domain_id,
                    )

        # Parse every id through the codec of #259: a malformed id is refused,
        # never silently treated as "no narrowing" (which would widen the
        # search while looking like a narrowing).
        parsed: list[tuple[object, str]] = []
        for raw in dict.fromkeys(target_ids or []):
            target = tid.parse_target_id(raw)
            if isinstance(target, tid.CodecRefusal):
                return None, failure(
                    target.code, target.message, target_id=raw
                )
            parsed.append((target, raw))

        for target, raw in parsed:
            if target.corpus not in search_corpora:
                return None, failure(
                    "scope_conflict",
                    f"corpus '{target.corpus}' is not searched: {raw}",
                    target_id=raw,
                    corpus=target.corpus,
                )

        scopes: dict[str, CorpusScope] = {}
        section_seen = False
        for name in search_corpora:
            chunks = list(snapshots[name][0])
            corpus_targets = [
                (target, raw) for target, raw in parsed
                if target.corpus == name
            ]

            # `domains` is the only leg that needs the records; a corpus with
            # neither is not in the resolved set at all. These are the stores of
            # the generation the chunk snapshot came from (F4), not the pointer's.
            pinned = scope_stores[name]
            registry = pinned["registry"] if (
                corpus_targets or requested_domains
            ) else None
            by_handle = (
                self._scope_positions_by_handle(chunks, registry)
                if registry is not None else {}
            )

            # The two narrowing inputs are separate selections that compose
            # by **intersection** when both are given (§5.5: both narrow the
            # same candidate set). ``None`` means "this input was omitted".
            target_selected: set[int] | None = (
                set() if target_ids is not None else None
            )
            domain_selected: set[int] | None = (
                set() if domains is not None else None
            )
            inferred: set[int] = set()

            for target, raw in corpus_targets:
                if target.kind == "corpus":
                    # D5: a target id names whatever it names, and a corpus id
                    # is the whole corpus (nested ids are a redundant union).
                    target_selected.update(range(len(chunks)))
                    continue
                if target.kind == "document":
                    entry = registry.document(target.handle)
                    document_handle = target.handle
                    section_handle = None
                else:
                    # A renamed section is addressable through its alias chain
                    # (§3.2): resolve the caller's handle to the canonical one
                    # and use it for both the document lookup and the heading
                    # match. `section_document` alone answers only current
                    # handles, so a pre-rename id was `live` for
                    # `resolve_target` and `target_not_found` here (F1).
                    canonical = registry.canonical_section(target.handle)
                    section_handle = (
                        canonical[0] if canonical is not None else None
                    )
                    document_handle = (
                        registry.section_document(section_handle)
                        if section_handle is not None else None
                    )
                    entry = (
                        registry.document(document_handle)
                        if document_handle is not None else None
                    )
                if entry is None:
                    return None, failure(
                        "target_not_found",
                        f"target not found: {raw}",
                        target_id=raw,
                    )
                # D3: staleness is checked for an id the caller named. A
                # `domains`-derived document is not named and pays no hash.
                state = targets.document_state(registry, document_handle)
                if state == "stale":
                    return None, failure(
                        "target_stale",
                        f"target is stale: {raw}",
                        target_id=raw,
                        state=state,
                    )
                if state == "missing":
                    return None, failure(
                        "target_not_found",
                        f"target not found: {raw}",
                        target_id=raw,
                        state=state,
                    )
                if target.kind == "document":
                    target_selected.update(by_handle.get(document_handle, ()))
                else:
                    heading = next(
                        (
                            heading
                            for heading, info in entry.get("sections", {}).items()
                            if info.get("handle") == section_handle
                        ),
                        None,
                    )
                    # A section's chunks are the document's chunks whose
                    # enclosing `##` heading is that section's heading — the
                    # same group `section_filter="<section_id>"` resolves to.
                    if heading is not None:
                        target_selected.update(
                            pos
                            for pos in by_handle.get(document_handle, ())
                            if chunks[pos].heading_path
                            and chunks[pos].heading_path[-1] == heading
                        )

            if requested_domains:
                wanted = set(requested_domains)
                records = pinned["records"]
                for handle, record in records.items():
                    stored = (
                        record.get("domains")
                        if isinstance(record, dict) else None
                    )
                    if not isinstance(stored, list):
                        # A record with no stored list carries the `default`
                        # report, and a report is not an assignment (§7.2).
                        continue
                    matches = [
                        entry for entry in stored
                        if isinstance(entry, dict)
                        and entry.get("id") in wanted
                    ]
                    if not matches:
                        continue
                    positions = by_handle.get(handle)
                    if not positions:
                        continue
                    domain_selected.update(positions)
                    # "Only" is the whole word. A position the target leg
                    # already selected survives without the domain leg; and a
                    # match is inferred only when **every** entry for the
                    # requested ids is an inferred assignment (`inherited` and
                    # `authored` are not). Otherwise the row was not kept by an
                    # inferred assignment and must not say it was (F3).
                    if all(
                        entry.get("provenance") == "inferred"
                        for entry in matches
                    ):
                        kept_only_by_domain = positions
                        if target_selected is not None:
                            kept_only_by_domain = [
                                pos for pos in positions
                                if pos not in target_selected
                            ]
                        inferred.update(kept_only_by_domain)

            if target_selected is not None and domain_selected is not None:
                selected = target_selected & domain_selected
            elif target_selected is not None:
                selected = target_selected
            else:
                selected = domain_selected or set()

            if section_filter is not None:
                # Composition with the existing narrowing path: the scoped
                # path applies a section filter as an intersection of
                # positions, through the same predicate the legacy path uses
                # (F2/U2). A non-empty selection here is also the existence
                # proof the error below is built from, so "exists but out of
                # scope" (`:351`) and "names nothing" (`:352`) cannot be
                # confused.
                allowed = _section_positions(chunks, section_filter)
                if allowed:
                    section_seen = True
                selected &= allowed
                inferred &= allowed

            positions = tuple(sorted(selected))
            scopes[name] = CorpusScope(
                positions=positions,
                inferred=frozenset(inferred & set(positions)),
            )

        if section_filter is not None and not section_seen:
            # A scope that names something nonexistent is an error (DQ6:352);
            # only a scope that exists and matches nothing is a success with
            # `total: 0` (:351). The legacy envelope, text-only (search.py:1799-1807).
            return None, {
                "results": [],
                "total": 0,
                "query": query,
                "hybrid": hybrid,
                "section_filter": section_filter,
                "error": f"section not found: {section_filter}",
            }

        return scopes, None

    # ---- ToC-Aware Feature Methods ----

    def _search_with_section_filter(
        self,
        query: str,
        top_k: int,
        corpora: list[str],
        hybrid: bool,
        section_filter: str,
        max_distance: float | None = None,
        snapshots: dict | None = None,
    ) -> dict:
        """Search restricted to a specific section (Phase 4).

        Args:
            query: Search query text.
            top_k: Number of results to return.
            corpora: List of corpus names to search.
            hybrid: Whether to use hybrid BM25+FAISS.
            section_filter: Section ID or heading_path prefix to filter by.
            max_distance: Relevance floor for dense hits (see :meth:`search`).

        Returns:
            Dict with results, total, query, section_filter.
        """
        query_vector = self.embedder.embed_query(query)

        # Lower the filter once per request: the matcher below compares it
        # against every chunk's heading path, so a per-chunk .lower() is
        # O(chunks) work on a value that never changes.
        filter_lower = section_filter.lower()

        if hybrid:
            # Same refusal as every other BM25-dependent path (AC5).
            missing_error = self._missing_bm25_error(corpora, snapshots=snapshots)
            if missing_error is not None:
                return {
                    "results": [],
                    "total": 0,
                    "query": query,
                    "hybrid": hybrid,
                    "section_filter": section_filter,
                    "error": missing_error,
                }

        all_results = []
        section_found = False
        filtered_by_distance = 0
        floor_active = False

        for name in corpora:
            corpus_idx = self.corpora[name]
            snapshot = snapshots.get(name) if snapshots is not None else None
            floor = self._resolve_max_distance(name, max_distance)
            results = corpus_idx.search_section(
                query_vector, section_filter, top_k=top_k,
                require_floor=floor is not None, snapshot=snapshot,
            )
            if floor is not None:
                floor_active = True
                results, dropped = self._filter_by_distance(results, floor)
                filtered_by_distance += dropped
            if results:
                section_found = True
            # Also try BM25 if hybrid
            if hybrid:
                # For BM25, get all results and filter by section
                bm25_results = corpus_idx.search_bm25(
                    query, top_k=top_k * 3, snapshot=snapshot
                )
                # Filter BM25 results to only those in the matching sections
                if snapshot is not None:
                    chunks_snapshot = list(snapshot[0])
                else:
                    with corpus_idx._rwlock.read_lock():
                        corpus_idx._load()
                        chunks_snapshot = list(corpus_idx._chunks)
                section_map: dict[str, list[str]] = {}
                stable_id_to_pos: dict[str, int] = {}
                for pos, chunk in enumerate(chunks_snapshot):
                    stable_id_to_pos[chunk.id] = pos
                    if chunk.section_id:
                        section_map.setdefault(chunk.section_id, []).append(chunk.id)
                section_chunk_ids = set()
                for sid, cids in section_map.items():
                    # Direct match
                    if sid == section_filter:
                        section_chunk_ids.update(cids)
                        section_found = True
                        continue
                    # Heading_path prefix match: check if any chunk in this section
                    # has a heading_path starting with the filter text
                    for cid in cids:
                        pos = stable_id_to_pos.get(cid)
                        if pos is not None and pos < len(chunks_snapshot):
                            chunk = chunks_snapshot[pos]
                            # Fuzzy match: check if filter is a substring of any heading in the path,
                            # or if the filter matches as a prefix of the joined heading_path.
                            # This handles headings with emojis, annotations, or extra text.
                            # filter_lower was computed once per request, above the
                            # corpora loop — not per chunk. The predicate is
                            # shared with the scoped resolver (F2).
                            if (chunk.heading_path
                                    and _matches_section_filter(
                                        filter_lower, chunk.heading_path)):
                                section_chunk_ids.update(cids)
                                section_found = True
                                break

                filtered_bm25 = [
                    r for r in bm25_results
                    if r["chunk_id"].split(":", 1)[1] in section_chunk_ids
                ]
                if filtered_bm25:
                    fused = self._rrf_fuse(
                        results, filtered_bm25, top_k=top_k,
                        corpus_weight=corpus_idx.corpus.weight,
                    )
                    all_results.extend(fused)
                else:
                    all_results.extend(results)
            else:
                all_results.extend(results)

        if not section_found:
            return {
                "results": [],
                "total": 0,
                "query": query,
                "hybrid": hybrid,
                "section_filter": section_filter,
                "error": f"section not found: {section_filter}",
            }

        all_results.sort(key=lambda r: r["score"], reverse=True)
        final = all_results[:top_k]

        # The two new row fields are unconditional (§5.5:531), so this legacy
        # path carries them too.  Its rows, order, scores, envelope keys, error
        # strings and bypasses are otherwise unchanged; the parity test strips
        # exactly these keys and requires zero other differences.
        _RowFields(self, corpora, snapshots).decorate_chunks(final)

        if floor_active and not all_results:
            return {
                "results": [],
                "total": 0,
                "query": query,
                "hybrid": hybrid,
                "section_filter": section_filter,
                "max_distance_applied": True,
                "filtered_by_distance": filtered_by_distance,
            }

        return {
            "results": final,
            "total": len(final),
            "query": query,
            "hybrid": hybrid,
            "section_filter": section_filter,
        }

    def _aggregate_sections(
        self, results: list[dict], query: str, hybrid: bool, fields=None
    ) -> dict:
        """Aggregate search results by section, returning full section text (Phase 2).

        For each unique section in results, fetch all chunks in that section,
        concatenate them (sorted by char_offset), and return the full section text.

        Non-structured documents (empty heading_path) have a single "unstructured:{hash}"
        section_id -- all their chunks are returned as one block.
        """
        section_results = []
        seen_sections = set()

        for r in results:
            section_id = r.get("section_id", "")
            if not section_id or section_id in seen_sections:
                continue
            seen_sections.add(section_id)

            # Determine which corpus this result is from
            corpus_name = r.get("corpus", "")
            if corpus_name not in self.corpora:
                continue

            corpus_idx = self.corpora[corpus_name]
            section_chunks = corpus_idx.get_section_chunks(section_id)

            if not section_chunks:
                continue

            # Sort by char_offset (already done in get_section_chunks, but ensure)
            section_chunks.sort(key=lambda c: c.char_offset)

            # Concatenate all chunk texts
            full_text = "\n\n".join(c.text for c in section_chunks)

            # Get heading info from first chunk
            first_chunk = section_chunks[0]
            heading_path = first_chunk.heading_path
            heading = first_chunk.heading

            section_results.append({
                "section_id": section_id,
                "heading": heading,
                "heading_path": heading_path,
                "text": full_text,
                "chunk_count": len(section_chunks),
                "corpus": corpus_name,
                "location": f"{first_chunk.source_path}#{heading}".rstrip("#"),
                "source_path": first_chunk.source_path,
                "filename": r.get("filename", ""),
                "score": r["score"],
                "summary": heading or " ".join(full_text[:200].split()),
                # The section's assignments are the representative chunk's;
                # `target_id` is refined below to the section target when the
                # heading has one (§5.5:532-536).
                "target_id": r.get("target_id"),
                "domains": r.get("domains", []),
                **(
                    {"domain_match": r["domain_match"]}
                    if "domain_match" in r else {}
                ),
            })

        if fields is not None:
            fields.decorate_sections(section_results)

        return {
            "results": section_results,
            "total": len(section_results),
            "query": query,
            "hybrid": hybrid,
            "section_mode": True,
        }

    def _rerank_by_toc(self, results: list[dict], query: str) -> list[dict]:
        """Re-rank results by keyword overlap between query and heading_path terms (Phase 5).

        For each result, compute the overlap between query terms and heading_path terms.
        Score adjustment = (overlapping_terms / total_query_terms) * toc_rerank_weight.
        Results with empty heading_path are not re-ranked (pass through unchanged).
        """
        weight = getattr(self.config.search, 'toc_rerank_weight', 0.3)
        query_terms = set(query.lower().split())
        if not query_terms:
            return results

        for r in results:
            heading_path = r.get("heading_path", [])
            if not heading_path:
                continue  # Non-structured doc: no re-ranking

            # Collect all terms from heading_path
            heading_terms = set()
            for h in heading_path:
                heading_terms.update(h.lower().split())

            # Compute overlap
            overlapping = query_terms & heading_terms
            overlap_ratio = len(overlapping) / len(query_terms) if query_terms else 0
            boost = overlap_ratio * weight

            r["score"] = r["score"] + boost

        return results

    def get_toc(self, corpus: str, document: str | None = None) -> dict:
        """Get table of contents for a corpus or specific document (Phase 3).

        Args:
            corpus: Corpus name.
            document: Optional source path of a specific document.

        Returns:
            ToC tree dict or error dict.
        """
        if corpus not in self.corpora:
            return {"error": f"corpus not found: {corpus}"}

        corpus_idx = self.corpora[corpus]
        tree = corpus_idx.get_toc_tree(source_path=document)
        if tree is None:
            return {
                "error": f"Document not found: {document} in corpus {corpus}"
            }
        return tree

    def refresh_domain_assigners(self) -> None:
        """Re-read the deployment files and install one assigner per corpus.

        Called at construction and again before every index run, because a
        long-lived ``Searcher`` that indexes on demand — a test, an embedder, a
        process that reuses one ``Searcher`` for several runs — would otherwise
        compare a change detected by T7's fingerprint against a stale in-memory
        override. Re-reading also lets a deployment file fixed since the last
        run stop refusing the index without a restart. (The MCP server does not
        index at all: its upload and delete run the file operation with
        ``do_index=False``, so it is not a caller of this.)

        The taxonomy is parsed **once per refresh** and the same object handed
        to every corpus: §7.5 makes one version active at a time, so a second
        read could only install a taxonomy the first corpus never saw
        (adjudication F3). The per-corpus override files are still read once
        each, because they are per-corpus data.
        """
        taxonomy = None
        taxonomy_error: DomainConfigError | None = None
        try:
            taxonomy_path = taxonomy_path_for(self.config.config_path)
            if taxonomy_path is not None and taxonomy_path.exists():
                taxonomy = load_taxonomy(taxonomy_path)
        except DomainConfigError as e:
            taxonomy_error = e

        for name, index in self.corpora.items():
            error = taxonomy_error
            assigner = None
            if error is None:
                try:
                    assigner = load_assigner(
                        self.config.config_path,
                        index.index_dir,
                        taxonomy=taxonomy,
                    )
                except DomainConfigError as e:
                    error = e
            if error is not None:
                if index.domain_config_error != str(error):
                    logger.error(
                        f"Domain metadata is off for corpus '{name}': {error}"
                    )
                index.domain_config_error = str(error)
            else:
                index.domain_config_error = None
            if assigner is None:
                index.chunk_metadata_provider = None
                index.domain_taxonomy_version = None
                self._domain_assigners.pop(name, None)
            else:
                index.chunk_metadata_provider = assigner
                index.domain_taxonomy_version = assigner.taxonomy_version
                self._domain_assigners[name] = assigner

        # A taxonomy edit (or its arrival) invalidates the cached label
        # vectors; the next ranked listing re-embeds the new label set once.
        self._label_index = None

    def index_corpus(self, corpus_name: str = "all", force: bool = False) -> dict:
        """
        Index or re-index one or all corpora.

        Args:
            corpus_name: "all" or specific corpus name.
            force: Force re-index even if unchanged.

        Returns:
            Stats dict or aggregated stats for "all".
        """
        # The deployment files are re-read here, not only at construction: an
        # override edited since this process started must be the one its
        # reclassification is compared against (T7, D5).
        self.refresh_domain_assigners()
        if corpus_name == "all":
            all_stats = []
            for name, corpus_idx in self.corpora.items():
                all_stats.append(corpus_idx.index(force=force))
                self._report_domain_coverage(name)
            return {"corpora": all_stats}
        else:
            if corpus_name not in self.corpora:
                return {"error": f"corpus not found: {corpus_name}"}
            stats = self.corpora[corpus_name].index(force=force)
            self._report_domain_coverage(corpus_name)
            return stats

    def _report_domain_coverage(self, corpus_name: str) -> None:
        """Name override paths the run that just finished did not scan."""
        assigner = self._domain_assigners.get(corpus_name)
        if assigner is None:
            return
        index = self.corpora[corpus_name]
        if index.domain_config_error is not None:
            # The build refused this run (a broken deployment file, or an
            # override whose keys the walk did not emit). The refusal names the
            # cause with examples; a second warning per unmatched key would
            # restate it as a log line, which is exactly what the key-form
            # guard exists to stop being the only signal.
            return
        scanned = self.corpora[corpus_name].scanned_paths
        if scanned is None:
            # The run never reached its scan (a refused deployment file or
            # lock): there is nothing to compare an override key against, and
            # naming every key would be a false statement.
            return
        assigner.report_unmatched(scanned)

    def refresh_if_changed(self) -> bool:
        """Reload every corpus whose live generation moved since it loaded.

        The long-running-process entry point (guaipeca#193, AC3): the MCP server
        calls it once per request, so a ``guaipeca index`` run becomes visible
        without a restart. Reuses ``CorpusIndex.refresh_if_changed`` — there is
        no second detector.

        The corpus read lock is not taken here: the reload swaps its state under
        ``CorpusIndex._reload_lock`` (not the write lock, F10) and then releases
        it; readers that pair several fields take ``_snapshot_state`` under the
        same lock. Readers already hold the read lock around each individual
        read, and serialisation of reloads is ``CorpusIndex._load_lock``.

        Returns True when at least one corpus was reloaded.
        """
        changed = False
        for corpus_idx in self.corpora.values():
            # Deliberately *not* wrapped in the corpus read lock: the reload's
            # swap takes ``_reload_lock`` (not the write lock, F10), reads
            # under it take ``_snapshot_state``, and the reload is serialised
            # by the corpus's ``_load_lock``. A read lock held here would be
            # held across the whole reload and would not add anything.
            if corpus_idx.refresh_if_changed():
                changed = True
        return changed

    @property
    def status(self) -> dict:
        """Status of all corpora.

        Includes the effective relevance floor per corpus so an empty search can
        be attributed to filtering rather than to a broken index.
        """
        return {
            "corpora": [
                {
                    **self.corpora[name].stats,
                    "max_distance": self._resolve_max_distance(name, None),
                }
                for name in self.corpora
            ],
            "embedding_model": self.embedder.model_name,
            "dimensions": self.embedder.dimensions,
            "hybrid_enabled": self.config.search.hybrid,
            "max_distance": self.config.search.max_distance,
        }