"""In-retrieval scope: dense (T4), lexical (T5), and the C2/C3 criteria (T11).

The shape under test is the one the issue's requirement 2 demands: the
candidate set is restricted **before** ranking, so a target chunk the global
window would never reach is still returned.  The fixture
``tests/fixtures/scope-isolation-corpus`` makes that falsifiable: its two
target documents sit at dense ranks 28-43 and BM25 ranks 34-43 of 54 chunks,
while a post-filter at ``top_k=3`` sees only 9 of them.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from guaipeca import target_id as tid
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.converter import Converter
from guaipeca.embedding import EmbeddingService
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ISOLATION_CORPUS = "tests/fixtures/scope-isolation-corpus"
QUERY = "tidal turbine blade inspection schedule"


@pytest.fixture(scope="module")
def embedder():
    return EmbeddingService(
        model_name="all-MiniLM-L6-v2",
        cache_dir=os.path.expanduser("~/.guaipeca/models"),
        dimensions=384,
    )


class IsolationCorpus:
    """The indexed fixture plus the lookups the assertions need."""

    def __init__(self, searcher, corpus_index, chunks):
        self.searcher = searcher
        self.index = corpus_index
        self.chunks = chunks

    def positions(self, filename: str) -> list[int]:
        return [
            pos for pos, chunk in enumerate(self.chunks)
            if chunk.source_path.endswith(filename)
        ]

    def chunk_ids(self, filename: str) -> set[str]:
        return {
            f"iso:{self.chunks[pos].id}" for pos in self.positions(filename)
        }

    def document_target(self, filename: str) -> str:
        pos = self.positions(filename)[0]
        handle = self.chunks[pos].metadata["document_target_id"]
        return tid.format_target_id("document", "iso", handle)


@pytest.fixture()
def isolation(tmp_path, monkeypatch, embedder) -> IsolationCorpus:
    """The 54-chunk corpus, indexed with an authored taxonomy assignment.

    The override is generated into the index dir with **repo-relative** keys,
    because the corpus path is relative and the scan records it verbatim: an
    absolute key would name no document (measured).  Nothing absolute is
    committed.
    """
    monkeypatch.chdir(PROJECT_ROOT)
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(
        (PROJECT_ROOT / "tests" / "fixtures" / "scope-isolation-taxonomy.yaml")
        .read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    corpus_dir = tmp_path / "data" / "corpora" / "iso"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "domains.override.yaml").write_text(
        "taxonomy_version: 1\ndocuments:\n"
        f'  "{ISOLATION_CORPUS}/b1.md":\n    domains: ["dom:finance@1"]\n'
        f'  "{ISOLATION_CORPUS}/b2.md":\n    domains: ["dom:finance@1"]\n',
        encoding="utf-8",
    )
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name="iso", path=ISOLATION_CORPUS, extensions=[".md"])
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=embedder, converter=Converter()
    )
    searcher.index_corpus("iso")
    index = searcher.corpora["iso"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._snapshot_state()[0])
    return IsolationCorpus(searcher, index, chunks)


# ---- T4: dense in-retrieval scope ----------------------------------------


def test_dense_scope_restricts_the_candidate_set(isolation, embedder):
    qvec = embedder.embed_query(QUERY)
    positions = isolation.positions("b1.md")
    scoped = isolation.index.search(qvec, top_k=10, scope=positions)
    assert scoped, "the scoped candidate set must not be empty"
    b1_ids = isolation.chunk_ids("b1.md")
    assert {row["chunk_id"] for row in scoped} <= b1_ids
    scores = [row["score"] for row in scoped]
    assert scores == sorted(scores, reverse=True)


def test_dense_scope_preserves_the_unscoped_scores(isolation, embedder):
    qvec = embedder.embed_query(QUERY)
    unscoped = {
        row["chunk_id"]: row
        for row in isolation.index.search(qvec, top_k=len(isolation.chunks))
    }
    for filename in ("b1.md", "b2.md"):
        scoped = isolation.index.search(
            qvec, top_k=10, scope=isolation.positions(filename)
        )
        assert scoped
        for row in scoped:
            assert row["chunk_id"] in unscoped
            assert abs(row["raw_score"] - unscoped[row["chunk_id"]]["raw_score"]) <= 1e-6
    # ... and on a subset of the decoys, which are the high-scoring rows.
    decoys = [pos for pos in range(len(isolation.chunks))
              if isolation.chunks[pos].source_path.endswith("d04.md")]
    for row in isolation.index.search(qvec, top_k=10, scope=decoys):
        assert abs(row["raw_score"] - unscoped[row["chunk_id"]]["raw_score"]) <= 1e-6


def test_dense_scope_reaches_a_chunk_the_global_window_cannot(isolation, embedder):
    """The starvation case: a target chunk at global rank 28-43 of 54.

    At ``top_k=2`` the unscoped call consults ``min(6, 54)`` candidates and
    returns none of the target's; the scoped call returns the target chunk.
    This is the property a post-filter cannot have, asserted rather than
    assumed.
    """
    qvec = embedder.embed_query(QUERY)
    unscoped = isolation.index.search(qvec, top_k=2)
    b1_ids = isolation.chunk_ids("b1.md") | isolation.chunk_ids("b2.md")
    assert not ({row["chunk_id"] for row in unscoped} & b1_ids)

    scoped = isolation.index.search(
        qvec, top_k=2, scope=isolation.positions("b1.md")
    )
    assert {row["chunk_id"] for row in scoped} <= isolation.chunk_ids("b1.md")
    assert {row["chunk_id"] for row in scoped}


def test_dense_scope_agrees_with_the_faiss_subset_selector(isolation, embedder):
    """Cross-check the reconstruct shape against FAISS's own selector.

    Independent of the choice the implementation made: if the installed faiss
    cannot take ``params=`` as a keyword, the check is skipped with the version
    named, never passed silently.
    """
    faiss = pytest.importorskip("faiss")
    import numpy as np

    qvec = embedder.embed_query(QUERY)
    positions = isolation.positions("b1.md")
    scoped = isolation.index.search(qvec, top_k=10, scope=positions)

    with isolation.index._rwlock.read_lock():
        isolation.index._load()
        faiss_index = isolation.index._faiss_index
    selector = faiss.IDSelectorBatch(np.array(positions, dtype=np.int64))
    try:
        scores, ids = faiss_index.search(
            qvec.reshape(1, -1).astype(np.float32),
            len(positions),
            params=faiss.SearchParameters(sel=selector),
        )
    except TypeError:
        pytest.skip(
            f"faiss {getattr(faiss, '__version__', '?')} does not accept "
            "params= as a keyword on IndexFlatIP.search"
        )

    selected = {
        f"iso:{isolation.chunks[int(pos)].id}": float(score)
        for pos, score in zip(ids[0], scores[0])
        if int(pos) >= 0
    }
    assert set(selected) == {row["chunk_id"] for row in scoped}
    for row in scoped:
        assert abs(row["raw_score"] - selected[row["chunk_id"]]) <= 1e-6


def test_resolve_section_positions_matches_the_inline_logic(tmp_path, monkeypatch, embedder):
    """The extracted resolver answers exactly what `search_section` answered."""
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(
                name="sec",
                path="tests/fixtures/search-baseline-sectioned",
                extensions=[".md"],
            )
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(config, embedding_service=embedder, converter=Converter())
    searcher.index_corpus("sec")
    index = searcher.corpora["sec"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._chunks)

    audit = [
        pos for pos, chunk in enumerate(chunks)
        if chunk.source_path.endswith("unique.md") and chunk.heading == "Audit pack"
    ]
    assert audit, "the fixture must carry a unique 'Audit pack' heading"
    section_id = chunks[audit[0]].section_id

    # Direct section_id match.
    assert index.resolve_section_positions(section_id, chunks) == audit
    # Heading-prefix fallback resolves the same section.
    assert index.resolve_section_positions("Audit pack", chunks) == audit
    # The resolver answers by heading path, not by registry section target:
    # a repeated heading still resolves through the prefix fallback.
    repeated = [
        pos for pos, chunk in enumerate(chunks)
        if chunk.source_path.endswith("repeated.md")
        and "Actions" in chunk.heading_path
    ]
    assert repeated
    assert index.resolve_section_positions("Actions", chunks) == repeated
    assert index.resolve_section_positions("no such section", chunks) == []
# ---- T5: lexical in-retrieval scope -------------------------------------


def test_lexical_scope_scores_the_subset_and_masks_the_rest(isolation):
    b1_ids = isolation.chunk_ids("b1.md")
    scoped = isolation.index.search_bm25(
        QUERY, top_k=10, scope=isolation.positions("b1.md")
    )
    unscoped = {
        row["chunk_id"]: row
        for row in isolation.index.search_bm25(QUERY, top_k=len(isolation.chunks))
    }
    assert scoped
    assert {row["chunk_id"] for row in scoped} <= b1_ids
    for row in scoped:
        assert row["chunk_id"] in unscoped
        assert row["raw_score"] == unscoped[row["chunk_id"]]["raw_score"], (
            "masking must not change an in-scope document's score"
        )
    # Outside the scope nothing is returned, however high its score.
    decoy = [pos for pos in range(len(isolation.chunks))
             if isolation.chunks[pos].source_path.endswith("d04.md")]
    outside = isolation.index.search_bm25(QUERY, top_k=10, scope=decoy)
    assert outside
    assert not ({row["chunk_id"] for row in outside} & b1_ids)


def test_lexical_scope_never_consults_the_global_window(isolation, monkeypatch):
    """A spy on ``retrieve`` records zero calls on the scoped path."""
    retriever = isolation.index._bm25_retriever
    assert retriever is not None
    calls = []
    original = type(retriever).retrieve

    def spy(self, *args, **kwargs):
        calls.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(retriever), "retrieve", spy)
    isolation.index.search_bm25(
        QUERY, top_k=3, scope=isolation.positions("b1.md")
    )
    assert calls == [], "the scoped path must not call the global retrieve"


def test_lexical_scope_returns_a_chunk_the_global_window_cuts(isolation):
    """T5 starvation: the target chunk is BM25 rank 28-43 of 54.

    ``search_bm25(top_k=1)`` consults only the first ``min(3, 54)`` rows and
    returns none of the target's; the scoped call returns it with its positive
    score.  The fused half of the same shape (an ``rrf_score`` on the row) is
    asserted in ``test_scoped_hybrid_fuses_the_starved_lexical_hit`` below,
    where the Searcher-level pipeline exists.
    """
    unscoped = isolation.index.search_bm25(QUERY, top_k=1)
    b1_ids = isolation.chunk_ids("b1.md")
    assert not ({row["chunk_id"] for row in unscoped} & b1_ids)

    scoped = isolation.index.search_bm25(
        QUERY, top_k=1, scope=isolation.positions("b1.md")
    )
    assert len(scoped) == 1
    assert scoped[0]["chunk_id"] in b1_ids
    assert scoped[0]["raw_score"] > 0.0


def test_lexical_scope_drops_a_zero_score_in_scope_document(isolation):
    """A zero BM25 score is absence, not a weak match (`index.py` parity).

    "turbine" is in the corpus vocabulary but not in b1's opening chunk, so
    that chunk is in scope and scores 0.0: it must be dropped, not returned.
    """
    intro = [
        pos for pos, chunk in enumerate(isolation.chunks)
        if chunk.source_path.endswith("b1.md") and chunk.heading == ""
    ]
    assert intro
    assert isolation.index.search_bm25("turbine", top_k=5, scope=intro) == []


def test_a_genuinely_empty_in_scope_lexical_set_is_not_a_degrade(isolation):
    """The correct reading of an empty in-scope lexical result.

    When the scope holds no lexical match, the scoped path returns an empty
    sparse list.  That is *the scope has no lexical match* — not the silent
    degrade of the legacy ``section_filter`` path, where a global window that
    happened to miss the section's chunks dropped BM25 from a call whose
    envelope still said ``hybrid: true`` (premises C8).  There is no window
    here to empty, so the two are structurally different; a later reader must
    not read this result as C8 returning.
    """
    intro = [
        pos for pos, chunk in enumerate(isolation.chunks)
        if chunk.source_path.endswith("b1.md") and chunk.heading == ""
    ]
    assert isolation.index.search_bm25("turbine", top_k=5, scope=intro) == []
    # The same query unscoped *does* have lexical matches somewhere: the
    # emptiness is the scope's, not the corpus's.
    assert isolation.index.search_bm25("turbine", top_k=5)


# ---- T7: the shape — one copy of the tail -------------------------------


def test_scoped_documents_mode_keeps_the_collapse(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target],
        return_mode="documents",
    )
    assert not result.get("error"), result
    assert result["return_mode"] == "documents"
    assert result["results"]
    for row in result["results"]:
        assert {"text", "matched_chunks", "source_path"} <= set(row)
        assert row["source_path"].endswith("b1.md")


def test_scoped_auto_resolves_both_ways(isolation):
    target = isolation.document_target("b1.md")
    small = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target],
        return_mode="auto", max_chars=1,
    )
    large = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target],
        return_mode="auto", max_chars=1_000_000,
    )
    assert small["return_mode"] == "documents"
    assert large["return_mode"] == "chunks"
    assert {"text", "matched_chunks"} <= set(small["results"][0])
    assert "chunk_id" in large["results"][0]


def test_scoped_section_mode_still_groups(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target], section_mode=True
    )
    assert result["section_mode"] is True
    assert result["results"]
    for row in result["results"]:
        assert {"section_id", "heading", "text", "chunk_count"} <= set(row)


def test_scoped_dedup_sections_still_collapses(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=10, corpora=["iso"], targets=[target],
        dedup_sections=True,
    )
    section_ids = [row["section_id"] for row in result["results"]]
    assert len(section_ids) == len(set(section_ids))


def test_scoped_floor_keeps_the_empty_success_envelope(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target],
        hybrid=False, max_distance=0.0,
    )
    assert result["results"] == []
    assert result["total"] == 0
    assert result["max_distance_applied"] is True
    assert result["filtered_by_distance"] > 0
    assert "error" not in result


def test_the_legacy_section_path_keeps_its_bypasses(tmp_path, monkeypatch, embedder):
    """`section_filter` without the new parameters still enters the old method."""
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[CorpusConfig(
            name="sec", path="tests/fixtures/search-baseline-sectioned",
            extensions=[".md"],
        )],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(config, embedding_service=embedder, converter=Converter())
    searcher.index_corpus("sec")
    section_id = next(
        row["section_id"]
        for row in searcher.search("audit pack", top_k=3, corpora=["sec"])["results"]
        if row["heading_path"] and row["heading_path"][-1] == "Audit pack"
    )

    plain_docs = searcher.search("audit", top_k=3, corpora=["sec"], return_mode="documents")
    sf_docs = searcher.search(
        "audit", top_k=3, corpora=["sec"], return_mode="documents",
        section_filter=section_id,
    )
    sf_section = searcher.search(
        "audit", top_k=3, corpora=["sec"], section_mode=True,
        section_filter=section_id,
    )
    assert set(plain_docs) == {"hybrid", "query", "results", "return_mode", "total"}
    assert set(sf_docs) == {"hybrid", "query", "results", "section_filter", "total"}
    assert set(sf_section) == {"hybrid", "query", "results", "section_filter", "total"}
    assert "chunk_id" in sf_docs["results"][0]
    assert "text" not in sf_docs["results"][0]


def test_target_intersects_a_disjoint_section_filter_to_nothing(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target],
        section_filter="Annex",
    )
    assert "error" not in result
    assert result["total"] == 0
    assert result["results"] == []


def test_target_and_domains_intersect(isolation):
    target = isolation.document_target("b1.md")
    keep = isolation.searcher.search(
        QUERY, top_k=10, corpora=["iso"], targets=[target],
        domains=["dom:finance@1"],
    )
    drop = isolation.searcher.search(
        QUERY, top_k=10, corpora=["iso"], targets=[target],
        domains=["dom:legal@1"],
    )
    assert keep["results"]
    assert {Path(row["source_path"]).name for row in keep["results"]} == {"b1.md"}
    assert "error" not in drop
    assert drop["total"] == 0


def test_a_target_outside_corpora_is_refused_through_search(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["nonexistent"], targets=[target]
    )
    # The corpus name is checked first: "corpus not found" predates the design.
    assert result["error"] == "corpus not found: nonexistent"
    assert "error_code" not in result

    # With a real corpus that does not hold the target's corpus:
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=["gpc://other/document/doc-0123456789abcdef"]
    )
    assert result["error_code"] == "scope_conflict"


def test_scoped_hybrid_returns_only_scope_rows_with_a_fused_score(isolation):
    target = isolation.document_target("b1.md")
    result = isolation.searcher.search(
        QUERY, top_k=5, corpora=["iso"], targets=[target], hybrid=True
    )
    assert result["hybrid"] is True
    assert result["results"]
    b1_ids = isolation.chunk_ids("b1.md")
    for row in result["results"]:
        assert row["chunk_id"] in b1_ids
        assert row["source_path"].endswith("b1.md")
        assert "rrf_score" in row


def test_scoped_hybrid_fuses_the_starved_lexical_hit(isolation):
    """T5 AC3's fused half: the BM25-starved target chunk carries an rrf_score.

    Unscoped ``search_bm25(top_k=1)`` returns none of the target's chunks; the
    scoped hybrid call returns one of them with a real fused (lexical +
    dense) score, not the silent dense-only result the legacy path produces
    when its window misses the section.
    """
    target = isolation.document_target("b1.md")
    unscoped = isolation.index.search_bm25(QUERY, top_k=1)
    assert not ({row["chunk_id"] for row in unscoped} & isolation.chunk_ids("b1.md"))

    result = isolation.searcher.search(
        QUERY, top_k=1, corpora=["iso"], targets=[target], hybrid=True
    )
    assert len(result["results"]) == 1
    row = result["results"][0]
    assert row["chunk_id"] in isolation.chunk_ids("b1.md")
    assert row["rrf_score"] > 0.0
