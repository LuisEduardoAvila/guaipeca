"""Scope resolution: ids and domains to chunk positions, and its refusals (T6).

Everything here drives ``Searcher._resolve_scope`` against a real indexed
corpus, with the deployment files where production looks for them.  The claim
the counter asserts is the one ``premises`` measured: resolving a ``domains``
filter to chunk positions reads **no** source file, and naming a target reads
at most one file per named document (the state hash).
"""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import layout
from guaipeca import target_id as tid
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.converter import Converter
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TAXONOMY_PATH = PROJECT_ROOT / "tests" / "fixtures" / "scope-isolation-taxonomy.yaml"

A_DOC = "# Finance memo\n\nconsolidation close notes\n\n## Ledger\n\nledger detail\n"
B_DOC = "# Legal memo\n\nretention schedule notes\n\n## Clause\n\nclause detail\n"
C_DOC = "# Unfiled memo\n\nno classification here\n\n## Notes\n\nnotes detail\n"


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


class StubConverter:
    def convert(self, path):
        return Path(path).read_text(encoding="utf-8")


class Deployment:
    def __init__(self, searcher, docs, data_dir):
        self.searcher = searcher
        self.docs = docs
        self.data_dir = data_dir

    def snapshots(self, names=("alpha",)):
        snapshots = {}
        for name in names:
            index = self.searcher.corpora[name]
            with index._rwlock.read_lock():
                index._load()
                snapshots[name] = index._snapshot_state()
        return snapshots

    def resolve(self, targets=None, domains=None):
        names = list(self.searcher.corpora)
        return self.searcher._resolve_scope(
            "q", targets, domains, names, self.snapshots(names)
        )

    def positions_of(self, filename):
        index = self.searcher.corpora["alpha"]
        with index._rwlock.read_lock():
            index._load()
            chunks = list(index._chunks)
        return [pos for pos, chunk in enumerate(chunks)
                if chunk.source_path.endswith(filename)]


def make_deployment(tmp_path, files=None, overrides=True) -> Deployment:
    files = files or {"a.md": A_DOC, "b.md": B_DOC, "c.md": C_DOC}
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (docs / name).write_text(text, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(
        TAXONOMY_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    data_dir = tmp_path / "data"
    corpus_dir = data_dir / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    if overrides:
        (corpus_dir / "domains.override.yaml").write_text(
            "taxonomy_version: 1\ndocuments:\n"
            f'  "{docs / "a.md"}":\n    domains: ["dom:finance@1"]\n'
            f'  "{docs / "b.md"}":\n    domains: ["dom:legal@1"]\n',
            encoding="utf-8",
        )
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(data_dir)),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    searcher.index_corpus("alpha")
    return Deployment(searcher, docs, data_dir)


def document_target(deployment: Deployment, filename: str) -> str:
    index = deployment.searcher.corpora["alpha"]
    with index._rwlock.read_lock():
        index._load()
        chunk = next(c for c in index._chunks if c.source_path.endswith(filename))
    handle = chunk.metadata["document_target_id"]
    return tid.format_target_id("document", "alpha", handle)


# ---- T6 acceptance 1: the metadata-only chain ----------------------------


def test_domains_only_scope_opens_no_source_file(tmp_path, monkeypatch):
    deployment = make_deployment(tmp_path)
    opened: list[str] = []
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    converted: list[str] = []
    original_convert = deployment.searcher.converter.convert

    def counting_convert(path):
        converted.append(str(path))
        return original_convert(path)

    monkeypatch.setattr(builtins, "open", counting_open)
    monkeypatch.setattr(deployment.searcher.converter, "convert", counting_convert)

    scopes, error = deployment.resolve(domains=["dom:finance@1"])
    assert error is None
    assert scopes["alpha"].positions == tuple(deployment.positions_of("a.md"))
    source_opens = [
        path for path in opened if str(deployment.docs) in path
    ]
    assert source_opens == []
    assert converted == []


def test_targets_scope_opens_one_file_per_named_document(tmp_path, monkeypatch):
    deployment = make_deployment(tmp_path)
    target = document_target(deployment, "a.md")
    opened: list[str] = []
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)
    scopes, error = deployment.resolve(targets=[target])
    assert error is None
    assert scopes["alpha"].positions == tuple(deployment.positions_of("a.md"))
    source_opens = [path for path in opened if str(deployment.docs) in path]
    assert len(source_opens) == 1, source_opens
    assert source_opens[0].endswith("a.md")


# ---- T6 acceptance 2: the refusals --------------------------------------


def test_malformed_target_id_is_invalid_argument(tmp_path):
    deployment = make_deployment(tmp_path)
    scopes, error = deployment.resolve(targets=["alpha:notes.md"])
    assert scopes is None
    assert error["error"] == "target id must use the gpc:// scheme: 'alpha:notes.md'"
    assert error["error_code"] == "invalid_argument"
    assert error["error_details"] == {"target_id": "alpha:notes.md"}
    assert error["total"] == 0 and error["results"] == []


def test_unknown_handle_is_target_not_found(tmp_path):
    deployment = make_deployment(tmp_path)
    scopes, error = deployment.resolve(
        targets=["gpc://alpha/document/doc-0000000000000000"]
    )
    assert scopes is None
    assert error["error_code"] == "target_not_found"
    assert error["error_details"]["target_id"].endswith("doc-0000000000000000")


def test_stale_document_is_target_stale_with_its_state(tmp_path):
    deployment = make_deployment(tmp_path)
    target = document_target(deployment, "a.md")
    (deployment.docs / "a.md").write_text(A_DOC + "\nappended\n", encoding="utf-8")
    scopes, error = deployment.resolve(targets=[target])
    assert scopes is None
    assert error["error_code"] == "target_stale"
    assert error["error_details"] == {"target_id": target, "state": "stale"}
    assert error["error"].startswith("target is stale: ")


def test_domain_outside_the_taxonomy_is_domain_unknown(tmp_path):
    deployment = make_deployment(tmp_path)
    scopes, error = deployment.resolve(domains=["dom:ops@1"])
    assert scopes is None
    assert error["error_code"] == "domain_unknown"
    assert error["error_details"] == {"domain_id": "dom:ops@1"}


def test_domains_without_an_active_taxonomy_is_domain_unknown(tmp_path):
    deployment = make_deployment(tmp_path)
    (tmp_path / "domains.yaml").unlink()
    deployment.searcher.refresh_domain_assigners()
    scopes, error = deployment.resolve(domains=["dom:finance@1"])
    assert scopes is None
    assert error["error_code"] == "domain_unknown"


def test_a_target_outside_corpora_is_scope_conflict(tmp_path):
    deployment = make_deployment(tmp_path)
    target = document_target(deployment, "a.md")
    # The target's own corpus is searched: no conflict.
    scopes, error = deployment.searcher._resolve_scope(
        "q", [target], None, ["alpha"], deployment.snapshots()
    )
    assert error is None
    # A target naming a corpus the request does not search is a conflict, and
    # it is caught before any corpus is read.
    scopes, error = deployment.searcher._resolve_scope(
        "q", ["gpc://other/document/doc-0123456789abcdef"], None,
        ["alpha"], deployment.snapshots(),
    )
    assert scopes is None
    assert error["error_code"] == "scope_conflict"
    assert error["error_details"]["corpus"] == "other"


def test_the_raw_lists_are_capped_before_dedupe(tmp_path):
    deployment = make_deployment(tmp_path)
    scopes, error = deployment.resolve(
        targets=["gpc://alpha/document/doc-0123456789abcdef"] * 21
    )
    assert scopes is None
    assert error["error_code"] == "invalid_argument"
    assert "at most 20" in error["error"]

    scopes, error = deployment.resolve(domains=["dom:finance@1"] * 17)
    assert scopes is None
    assert error["error_code"] == "invalid_argument"
    assert "at most 16" in error["error"]


def test_a_non_string_entry_names_the_argument_and_index(tmp_path):
    deployment = make_deployment(tmp_path)
    scopes, error = deployment.resolve(targets=[None])
    assert scopes is None
    assert error["error_code"] == "invalid_argument"
    assert error["error"] == "targets[0] must be a string, got NoneType"
    scopes, error = deployment.resolve(domains=["dom:finance@1", 3])
    assert error["error"] == "domains[1] must be a string, got int"


# ---- T6 acceptance 3: section-target equivalence ------------------------


def test_a_section_target_resolves_like_its_section_filter(tmp_path):
    deployment = make_deployment(tmp_path)
    index = deployment.searcher.corpora["alpha"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._chunks)
    audit = [pos for pos, chunk in enumerate(chunks)
             if chunk.source_path.endswith("a.md") and chunk.heading == "Ledger"]
    assert audit
    section_id = chunks[audit[0]].section_id
    section_handle = "sec-" + section_id
    # The registry mints the handle from the document handle and the heading,
    # so read the real one rather than assuming its value.
    registry = index.target_snapshot()["registry"]
    section_handle = next(
        info["handle"]
        for entry in registry.documents.values()
        for heading, info in entry.get("sections", {}).items()
        if heading == "Ledger"
    )
    target = tid.format_target_id("section", "alpha", section_handle)
    scopes, error = deployment.resolve(targets=[target])
    assert error is None
    expected = index.resolve_section_positions(section_id, chunks)
    assert list(scopes["alpha"].positions) == expected
    assert audit == expected


# ---- T6 acceptance 4: union and dedupe ----------------------------------


RENAME_DOC = (
    "# Handbook\n\nintro text\n\n## Audit pack\n\naudit pack body detail\n"
)


def test_a_renamed_section_stays_live_and_searchable_through_the_alias(tmp_path):
    """F1: the alias chain that keeps a renamed section addressable (§3.2).

    ``resolve_target`` walks the chain; ``search`` asked only for a *current*
    handle, so the same id was ``live`` in one tool and ``target_not_found`` in
    the other — a renamed section silently became unreachable through search.
    """
    deployment = make_deployment(
        tmp_path, files={"pack.md": RENAME_DOC}, overrides=False
    )
    index = deployment.searcher.corpora["alpha"]
    registry = index.target_snapshot()["registry"]
    old_handle = next(
        info["handle"]
        for entry in registry.documents.values()
        for heading, info in entry.get("sections", {}).items()
        if heading == "Audit pack"
    )
    old_target = tid.format_target_id("section", "alpha", old_handle)
    assert index.resolve_target(old_target)["state"] == "live"

    # Rename the heading and keep the body byte-identical: that is the proof
    # the registry needs to alias the two section handles (targets.py:466-507).
    (deployment.docs / "pack.md").write_text(
        RENAME_DOC.replace("## Audit pack", "## Audit pack v2"),
        encoding="utf-8",
    )
    renamed = Searcher(
        deployment.searcher.config,
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )
    renamed.index_corpus("alpha", force=True)
    renamed_index = renamed.corpora["alpha"]
    canonical = renamed_index.target_snapshot()["registry"].canonical_section(
        old_handle
    )
    assert canonical is not None and canonical[1] == "alias"

    resolved = renamed_index.resolve_target(old_target)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "alias"

    through_alias = renamed.search(
        "audit pack", top_k=5, corpora=["alpha"], targets=[old_target]
    )
    assert not through_alias.get("error"), through_alias
    assert through_alias["results"]
    direct = renamed.search(
        "audit pack", top_k=5, corpora=["alpha"],
        targets=[tid.format_target_id("section", "alpha", canonical[0])],
    )
    assert not direct.get("error"), direct
    assert (
        [row["chunk_id"] for row in through_alias["results"]]
        == [row["chunk_id"] for row in direct["results"]]
    )


def test_an_unknown_section_filter_is_the_legacy_error_with_and_without_a_target(
    tmp_path,
):
    """F2: a scope that names something nonexistent is an error (note:351-352).

    Only a scope that *exists* and matches nothing is ``total: 0``. The scoped
    path answered an empty success once a target was present, and stopped
    echoing ``section_filter``; both are restored to the legacy envelope
    (``search.py:1799-1807``), text-only.
    """
    deployment = make_deployment(tmp_path)
    legacy = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"], section_filter="no such section"
    )
    scoped = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"],
        section_filter="no such section",
        targets=[document_target(deployment, "a.md")],
    )
    assert legacy["error"] == scoped["error"] == (
        "section not found: no such section"
    )
    assert scoped["results"] == [] and scoped["total"] == 0
    assert set(scoped) == set(legacy)
    assert "error_code" not in scoped and "error_details" not in scoped


def test_a_substring_heading_filter_selects_the_same_rows_on_both_paths(
    tmp_path,
):
    """F2/U2: the legacy matcher is a substring match ('udit' -> 'Audit pack').

    The scoped resolver required an equal heading or a prefix, so a filter the
    legacy path accepts selected nothing there (measured: legacy 1 row, scoped
    0). The scoped existence test now uses the legacy predicate verbatim.
    """
    deployment = make_deployment(
        tmp_path,
        files={
            "a.md": (
                "# Memo\n\nintro text\n\n## Audit pack\n\naudit pack detail\n"
            ),
            "b.md": B_DOC,
        },
        overrides=False,
    )
    legacy = deployment.searcher.search(
        "audit pack", top_k=10, corpora=["alpha"], section_filter="udit"
    )
    scoped = deployment.searcher.search(
        "audit pack", top_k=10, corpora=["alpha"],
        section_filter="udit",
        targets=[document_target(deployment, "a.md")],
    )
    assert not legacy.get("error"), legacy
    assert not scoped.get("error"), scoped
    assert legacy["results"] and scoped["results"]
    assert sorted(row["chunk_id"] for row in scoped["results"]) == sorted(
        row["chunk_id"] for row in legacy["results"]
    )


def test_a_section_that_exists_but_is_out_of_scope_is_an_empty_success(tmp_path):
    """note:351: an existing section that the scope cannot reach is `total: 0`."""
    deployment = make_deployment(tmp_path)
    result = deployment.searcher.search(
        "clause", top_k=5, corpora=["alpha"],
        section_filter="Clause",
        targets=[document_target(deployment, "a.md")],
    )
    assert not result.get("error"), result
    assert result["total"] == 0 and result["results"] == []
    assert result["section_filter"] == "Clause"


def test_repeated_and_nested_targets_are_one_deduplicated_scope(tmp_path):
    deployment = make_deployment(tmp_path)
    target = document_target(deployment, "a.md")
    corpus_target = tid.format_target_id("corpus", "alpha")
    scopes, error = deployment.resolve(targets=[target, target, corpus_target])
    assert error is None
    index = deployment.searcher.corpora["alpha"]
    with index._rwlock.read_lock():
        index._load()
        count = len(index._chunks)
    assert list(scopes["alpha"].positions) == list(range(count))


# ---- T6 acceptance 5: parser accept/refuse parity -----------------------

# §11's execution-derived sample, re-used here as its accept/refuse decisions.
ID_SAMPLES = [
    "gpc://alpha/document/doc-0123456789abcdef",
    "gpc://alpha/section/sec-0123456789abcdef",
    "gpc://alpha/corpus/alpha",
    "gpc://a%23b/document/doc-0123456789abcdef",
    "GPC://alpha/document/doc-0123456789abcdef",
    "gpc://alpha/document/doc-0123456789ABCDEF",
    "gpc://alpha/document/doc-0123456789abcde",
    "gpc://alpha/document/sec-0123456789abcdef",
    "gpc://alpha/document/doc-0123456789abcdef/",
    "gpc://alpha/document/",
    "gpc:///document/doc-0123456789abcdef",
    "gpc://alpha/thing/doc-0123456789abcdef",
    "gpc://alpha/document/doc-0123456789abcdef?x=1",
    "gpc://alpha/document/doc-0123456789abcdef#frag",
    "",
    "alpha:notes.md",
    "alpha:notes.md#0123456789abcdef",
    "gpc://alpha/document/doc-0123456789abcdef\n",
]


@pytest.mark.parametrize("sample", ID_SAMPLES)
def test_the_resolver_refuses_exactly_what_the_codec_refuses(tmp_path, sample):
    deployment = make_deployment(tmp_path)
    codec = tid.parse_target_id(sample)
    scopes, error = deployment.resolve(targets=[sample])
    if isinstance(codec, tid.CodecRefusal):
        assert scopes is None
        assert error["error_code"] == "invalid_argument"
        assert error["error"] == codec.message
    else:
        # Accepted by the codec: the resolution step may then answer
        # target_not_found or scope_conflict, but never invalid_argument.
        assert error is None or error["error_code"] != "invalid_argument"


# ---- T6 acceptance 6: an empty list selects nothing ---------------------


def test_empty_lists_select_nothing_without_an_error(tmp_path):
    deployment = make_deployment(tmp_path)
    for targets, domains in (([], None), (None, []), ([], [])):
        scopes, error = deployment.resolve(targets=targets, domains=domains)
        assert error is None
        assert scopes["alpha"].positions == ()


# ---- T8: the row fields in all three shapes -----------------------------


def _chunk_rows(deployment, **kwargs):
    result = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"], **kwargs
    )
    assert not result.get("error"), result
    return result


def test_chunk_rows_carry_the_two_fields_and_keep_the_twelve(tmp_path):
    deployment = make_deployment(tmp_path)
    result = _chunk_rows(deployment, hybrid=False)
    assert result["results"]
    for row in result["results"]:
        assert {"target_id", "domains"} <= set(row)
        assert len(row) == 14, sorted(row)
        assert row["target_id"].startswith("gpc://alpha/document/doc-")


def test_hybrid_chunk_rows_keep_rrf_and_gain_exactly_two_fields(tmp_path):
    deployment = make_deployment(tmp_path)
    result = _chunk_rows(deployment, hybrid=True)
    assert result["results"]
    for row in result["results"]:
        assert {"target_id", "domains", "rrf_score"} <= set(row)
        assert len(row) == 15, sorted(row)


def test_the_legacy_section_path_rows_carry_the_two_fields(tmp_path):
    """F6: §5.5:531 is unconditional — the legacy path carries them too.

    The parity matrix strips the two keys before comparing, so nothing asserted
    they were there. Deleting ``search.py:1816`` (the decoration on this path)
    must fail this test.
    """
    deployment = make_deployment(tmp_path)
    index = deployment.searcher.corpora["alpha"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._chunks)
    section_id = next(
        chunk.section_id for chunk in chunks
        if chunk.source_path.endswith("a.md") and chunk.heading == "Ledger"
    )
    result = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"],
        section_filter=section_id, hybrid=False,
    )
    assert not result.get("error"), result
    assert result["results"]
    for row in result["results"]:
        assert {"target_id", "domains"} <= set(row)
        assert row["target_id"] is not None
        assert row["target_id"].startswith("gpc://alpha/document/")


def test_the_scope_metadata_is_pinned_to_the_chunk_snapshot_generation(tmp_path):
    """F4/U5: the metadata the resolver reads belongs to the chunks it resolves.

    A rebuild that lands on disk after this reader loaded must not move the
    scope: the assignments a search is narrowed by are the ones the served
    generation's chunks were indexed under. Asserted on the pin — the metadata
    and the chunk list name one generation — not on a race.
    """
    deployment = make_deployment(tmp_path)
    config = deployment.searcher.config
    reader = Searcher(
        config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    assert reader.search("ledger", top_k=5, corpora=["alpha"])["results"]
    index = reader.corpora["alpha"]
    loaded = index._loaded_generation
    assert loaded is not None
    corpus_dir = deployment.data_dir / "corpora" / "alpha"
    assert layout.read_pointer(corpus_dir) == loaded.name

    # A second generation: the same documents, assigned to a different domain.
    (corpus_dir / "domains.override.yaml").write_text(
        "taxonomy_version: 1\ndocuments:\n"
        f'  "{deployment.docs / "a.md"}":\n    domains: ["dom:legal@1"]\n'
        f'  "{deployment.docs / "b.md"}":\n    domains: ["dom:legal@1"]\n',
        encoding="utf-8",
    )
    writer = Searcher(
        config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    writer.index_corpus("alpha", force=True)
    assert layout.read_pointer(corpus_dir) != loaded.name, (
        "the live pointer must have moved past the reader's generation"
    )

    # The reader still serves gen1's chunks, so it must answer from gen1's
    # records — which carry the finance assignment gen2 dropped.
    pinned = reader.search(
        "ledger", top_k=5, corpora=["alpha"], domains=["dom:finance@1"]
    )
    assert not pinned.get("error"), pinned
    assert pinned["results"]

    snapshot, metadata = index.pinned_scope_snapshot()
    assert metadata["generation"] == loaded.name
    assert [chunk.id for chunk in snapshot[0]] == [c.id for c in index._chunks]

    # A reader of gen2 answers total: 0 for the same filter: the pin is what
    # decided the two answers, not the query.
    fresh = writer.search(
        "ledger", top_k=5, corpora=["alpha"], domains=["dom:finance@1"]
    )
    assert fresh["results"] == [] and fresh["total"] == 0


def test_document_rows_carry_the_documents_own_assignments(tmp_path):
    deployment = make_deployment(tmp_path)
    target = document_target(deployment, "a.md")
    result = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"], return_mode="documents"
    )
    assert not result.get("error"), result
    row = next(r for r in result["results"] if r["source_path"].endswith("a.md"))
    assert row["target_id"] == target
    assert row["domains"] == [
        {
            "id": "dom:finance@1",
            "provenance": "authored",
            "confidence": None,
            "taxonomy_version": 1,
            "assigned_at_unix": row["domains"][0]["assigned_at_unix"],
        }
    ]


def test_section_rows_use_the_section_target_or_the_document_target(tmp_path, monkeypatch, embedder):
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
    result = searcher.search(
        "audit", top_k=10, corpora=["sec"], section_mode=True
    )
    assert result["section_mode"] is True
    by_heading = {row["heading"]: row for row in result["results"]}
    assert by_heading["Audit pack"]["target_id"].startswith("gpc://sec/section/sec-")
    assert by_heading["Actions"]["target_id"].startswith("gpc://sec/document/doc-")


def test_domain_match_marks_only_a_hit_kept_solely_by_an_inferred_assignment(
    tmp_path, monkeypatch
):
    """F3: the marker names the hits **only** the domain leg could have kept.

    It stands in for a producer guaipeca#257 has not shipped (D1): no classifier
    writes ``inferred`` entries yet, so the record is fabricated here. What the
    marker must never do is appear on a position a target already selected, or
    on an ``inherited`` match — neither was kept by an inferred assignment.
    """
    deployment = make_deployment(tmp_path)
    records_path = next((deployment.data_dir / "corpora" / "alpha").glob(
        "gen-*/document_records.json"
    ))
    records = json.loads(records_path.read_text(encoding="utf-8"))
    for record in records.values():
        source = record.get("source_path", "")
        if source.endswith("a.md"):
            entry = record["domains"][0]
            entry["provenance"] = "inferred"
            entry["method"] = "text-classifier-v0"
            entry["confidence"] = 0.72
        elif source.endswith("b.md"):
            # `inherited` is not `authored`, but it is not `inferred` either:
            # an inherited hit was not kept by an inferred assignment.
            record["domains"][0]["provenance"] = "inherited"
    records_path.write_text(json.dumps(records), encoding="utf-8")

    # A fresh searcher reads the edited records (a classifier's output landing
    # after the run is exactly the shape an inferred entry has).
    config = deployment.searcher.config
    fresh = Searcher(
        config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    result = fresh.search("ledger", top_k=5, corpora=["alpha"], domains=["dom:finance@1"])
    assert not result.get("error"), result
    rows = [row for row in result["results"] if row["source_path"].endswith("a.md")]
    assert rows
    for row in rows:
        assert row["domain_match"] == "inferred"

    # A target that already selects the document did not keep it *only* by the
    # domain leg: the intersection is a target hit, so there is no marker.
    target = document_target(deployment, "a.md")
    both = fresh.search(
        "ledger", top_k=5, corpora=["alpha"],
        targets=[target], domains=["dom:finance@1"],
    )
    assert not both.get("error"), both
    assert both["results"]
    for row in both["results"]:
        assert "domain_match" not in row, row

    # An inherited match carries no marker either: the marker is for
    # `inferred`, not for "not authored".
    inherited = fresh.search(
        "ledger", top_k=5, corpora=["alpha"], domains=["dom:legal@1"]
    )
    assert not inherited.get("error"), inherited
    assert inherited["results"]
    for row in inherited["results"]:
        assert "domain_match" not in row, row

    # An unscoped call never carries the marker, however the document is
    # classified: nothing was kept by a domain filter.
    for row in fresh.search("ledger", top_k=5, corpora=["alpha"])["results"]:
        assert "domain_match" not in row


def test_an_authored_match_does_not_carry_the_marker(tmp_path):
    deployment = make_deployment(tmp_path)
    result = deployment.searcher.search(
        "ledger", top_k=5, corpora=["alpha"], domains=["dom:finance@1"]
    )
    assert result["results"]
    for row in result["results"]:
        assert "domain_match" not in row


def test_a_registry_less_chunk_keeps_the_key_with_a_null_target(tmp_path, monkeypatch):
    """D1: a pre-#259 chunk, with no metadata handle and no registry entry."""
    from guaipeca.chunking import Chunk
    from guaipeca.search import Searcher, _RowFields
    from guaipeca.targets import TargetRegistry

    class NoRegistryCorpus:
        def _load_registry(self):
            return TargetRegistry()

    searcher = Searcher.__new__(Searcher)
    searcher.corpora = {"alpha": NoRegistryCorpus()}
    searcher._domain_assigners = {}

    chunk = Chunk(
        id="0" * 16, heading="H", text="t",
        source_path="docs/old.md", metadata={},
    )
    row = {"chunk_id": f"alpha:{chunk.id}", "corpus": "alpha",
           "source_path": "docs/old.md"}
    fields = _RowFields(searcher, ["alpha"], {"alpha": ([chunk], None, None)})
    fields.decorate_chunks([row])
    assert row["target_id"] is None
    assert row["domains"] == []
    assert set(row) == {"chunk_id", "corpus", "source_path", "target_id", "domains"}


def test_the_three_classification_states_render_distinctly(tmp_path):
    """D2: authored / explicit empty / no stored list (§7.2)."""
    deployment = make_deployment(
        tmp_path,
        files={
            "authored.md": "# A\n\nauthored body\n\n## One\n\none\n",
            "empty.md": "# E\n\nempty body\n\n## Two\n\ntwo\n",
            "unlisted.md": "# U\n\nunlisted body\n\n## Three\n\nthree\n",
        },
    )
    corpus_dir = deployment.data_dir / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    (corpus_dir / "domains.override.yaml").write_text(
        "taxonomy_version: 1\ndocuments:\n"
        f'  "{deployment.docs / "authored.md"}":\n    domains: ["dom:finance@1"]\n'
        f'  "{deployment.docs / "empty.md"}":\n    domains: []\n',
        encoding="utf-8",
    )
    deployment.searcher.refresh_domain_assigners()
    deployment.searcher.index_corpus("alpha", force=True)

    def domains_for(filename):
        rows = deployment.searcher.search(
            "body", top_k=10, corpora=["alpha"], hybrid=False
        )["results"]
        row = next(r for r in rows if r["source_path"].endswith(filename))
        return row["domains"]

    authored = domains_for("authored.md")
    assert [entry["id"] for entry in authored] == ["dom:finance@1"]
    assert domains_for("empty.md") == []
    unlisted = domains_for("unlisted.md")
    assert [entry["id"] for entry in unlisted] == ["dom:unknown@1"]
    assert unlisted[0]["provenance"] == "default"


def test_chunks_mode_without_parameters_reads_no_metadata_store(tmp_path, monkeypatch):
    deployment = make_deployment(tmp_path)
    opened: list[str] = []
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)
    deployment.searcher.search("ledger", top_k=5, corpora=["alpha"], hybrid=False)
    assert [p for p in opened if "document_records.json" in p] == []
    assert [p for p in opened if p.endswith("target_registry.json")] == []
