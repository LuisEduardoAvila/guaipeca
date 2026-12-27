"""Domain assignment: the assigner, its wiring and its failure behaviour (T4).

The index-time half of guaipeca#257. What is proven here:

* a document the override file names carries the authored list on its chunks,
  and every other document is left unclassified with no key at all (the
  "cannot classify" path is driven, not assumed);
* a provider that raises does not abort the run (premises §3.5: a raise from the
  seam aborts all of ``index()``), because this provider catches its own failure
  and reports "no assignment";
* the seam is called exactly once per indexed document;
* a broken deployment file refuses the index run, leaves the live generation
  untouched and keeps the read routes working.

The record-level payload, zero-chunk documents and the reader surfaces are
added by T5/T6; this file grows with them.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np
import pytest

from guaipeca import domains, layout
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.domains import (
    DomainConfigError,
    load_assigner,
    merge_assignments,
    validate_payload,
)
from guaipeca.search import Searcher
from guaipeca.targets import DOC_HANDLE_KEY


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
    def __init__(self):
        self.fail = set()

    def convert(self, path):
        if str(path) in self.fail:
            raise RuntimeError(f"cannot convert {path}")
        return Path(path).read_text(encoding="utf-8")


TAXONOMY = """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:finance@1
  - id: dom:ops.procurement@1
    label: Procurement
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""

REPORT = "# Report\n\nintro paragraph\n\n## Budget\n\none thousand\n"
PLAIN = "# Plain\n\nno sections at all\n"


def deployment(tmp_path, files, overrides=None, taxonomy=TAXONOMY):
    """A corpus with the deployment files where production looks for them."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (docs / name).write_text(text, encoding="utf-8")

    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")

    data_dir = tmp_path / "data"
    corpus_dir = data_dir / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    if overrides is not None:
        (corpus_dir / "domains.override.yaml").write_text(
            overrides, encoding="utf-8"
        )

    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(data_dir)),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    return Searcher(config, embedding_service=StubEmbedder(), converter=StubConverter())


def overrides_for(*documents, version: int = 1) -> str:
    lines = [f"taxonomy_version: {version}", "documents:"]
    for path, ids in documents:
        lines.append(f'  "{path}":')
        lines.append(f"    domains: [{', '.join(json.dumps(i) for i in ids)}]")
    return "\n".join(lines) + "\n"


def metadata_records(index) -> list[dict]:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))


def registry(index) -> dict:
    return json.loads(
        layout.registry_path(index.index_dir).read_text(encoding="utf-8")
    )


def chunk_dicts(index, filename: str) -> list[dict]:
    return [
        record["metadata"]
        for record in metadata_records(index)
        if record["source_path"].endswith(filename)
    ]


def records(index) -> dict[str, dict]:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return json.loads(
        (gen_dir / "document_records.json").read_text(encoding="utf-8")
    )


def record_of(index, docs: Path, filename: str) -> dict:
    handle = registry(index)["paths"][str(docs / filename)]
    return records(index)[handle]


# ---------------------------------------------------------------------------
# Assignment through the seam, one call per document, zero/one/multiple labels
# ---------------------------------------------------------------------------


def test_a_document_named_in_the_override_file_carries_its_authored_ids(
    tmp_path,
):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"),
             ["dom:finance@1", "dom:ops.procurement@1"])
        ),
    )
    stats = searcher.index_corpus("alpha")
    assert stats["published"] is True
    assert stats["errors"] == []

    index = searcher.corpora["alpha"]
    assigned = chunk_dicts(index, "a.md")
    assert assigned
    for metadata in assigned:
        assert [entry["id"] for entry in metadata["domains"]] == [
            "dom:finance@1",
            "dom:ops.procurement@1",
        ]


def test_a_document_without_an_override_entry_gets_no_domains_key(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    handles = registry(index)["paths"]
    plain_chunks = [
        record
        for record in metadata_records(index)
        if record["source_path"].endswith("b.md")
    ]

    # The "cannot classify" path is driven: b.md has no override entry, so the
    # assigner returned None for it and the payload is exactly the handle.
    assert plain_chunks
    for record in plain_chunks:
        assert record["metadata"] == {
            DOC_HANDLE_KEY: handles[record["source_path"]]
        }


def test_the_assigner_is_asked_once_per_indexed_document(tmp_path, monkeypatch):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert isinstance(
        searcher.corpora["alpha"].chunk_metadata_provider,
        domains.DomainAssigner,
    )

    # The assigner is rebuilt before each run (T7), so the seam itself is
    # counted rather than one instance of it.
    calls: list[str] = []
    original = domains.DomainAssigner.__call__

    def counting(self, handle, source_path):
        calls.append(source_path)
        return original(self, handle, source_path)

    monkeypatch.setattr(domains.DomainAssigner, "__call__", counting)

    stats = searcher.index_corpus("alpha")

    assert stats["files_indexed"] == 2
    assert len(calls) == stats["files_indexed"] == 2


def test_an_override_for_an_unknown_path_is_a_no_match_not_a_failure(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"]),
                      (str(tmp_path / "docs" / "typo.md"), ["dom:finance@1"])),
    )
    stats = searcher.index_corpus("alpha")

    assert stats["published"] is True
    assert stats["errors"] == []


# ---------------------------------------------------------------------------
# The coverage warning: "matched" means scanned, not "the provider was called"
# ---------------------------------------------------------------------------


def domain_warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "guaipeca.domains"
    ]


def test_a_no_change_reindex_names_no_unmatched_override_path(tmp_path, caplog):
    """F1: a skipped document was scanned and matched, so it is not a typo."""
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"), ["dom:finance@1"]),
            (str(tmp_path / "docs" / "b.md"), ["dom:ops.procurement@1"]),
        ),
    )
    assert searcher.index_corpus("alpha")["published"] is True

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="guaipeca.domains"):
        stats = searcher.index_corpus("alpha")

    assert stats["files_indexed"] == 0
    assert stats["files_skipped"] == 2
    assert domain_warnings(caplog) == []

    # The mixed run was the worst shape: one document reindexed, its sibling
    # skipped, both named by the override file. Still silent.
    (tmp_path / "docs" / "a.md").write_text(REPORT + "\nmore\n", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="guaipeca.domains"):
        stats = searcher.index_corpus("alpha")

    assert stats["files_indexed"] == 1
    assert stats["files_skipped"] == 1
    assert domain_warnings(caplog) == []


def test_a_genuinely_wrong_override_path_still_warns(tmp_path, caplog):
    """F1: the typo signal the warning exists for survives the fix."""
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"), ["dom:finance@1"]),
            (str(tmp_path / "docs" / "typo.md"), ["dom:finance@1"]),
        ),
    )
    with caplog.at_level(logging.WARNING, logger="guaipeca.domains"):
        assert searcher.index_corpus("alpha")["published"] is True

    messages = domain_warnings(caplog)
    assert len(messages) == 1
    assert "no scanned document matched" in messages[0]
    assert "typo.md" in messages[0]
    assert str(tmp_path / "docs" / "a.md") not in messages[0]


# ---------------------------------------------------------------------------
# The provider must not raise (requirement 8's guard)
# ---------------------------------------------------------------------------


def test_a_raising_assigner_does_not_abort_the_index_run(tmp_path, monkeypatch):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )

    def explode(*args, **kwargs):
        raise RuntimeError("the classifier exploded")

    monkeypatch.setattr(domains, "merge_assignments", explode)

    stats = searcher.index_corpus("alpha")

    # The whole run still publishes and the document is left unclassified,
    # rather than the exception aborting index() (premises §3.5).
    assert stats["published"] is True
    assert stats["errors"] == []
    index = searcher.corpora["alpha"]
    assert metadata_records(index)
    for record in metadata_records(index):
        assert "domains" not in record["metadata"]


def test_a_raising_chunk_metadata_hook_does_not_abort_the_index_run(
    tmp_path, caplog
):
    """F4: the projection hook is contained like ``__call__``.

    A raise here used to abort the whole ``index()`` outside every per-file
    ``try``. It now publishes, leaves the document's chunks without a payload
    (the owning handle only) and reports the failure as a warning; the
    document's own record still carries the payload.
    """
    searcher = deployment(tmp_path, {"a.md": REPORT})
    (tmp_path / "domains.yaml").unlink()
    searcher = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    index = searcher.corpora["alpha"]

    class RaisingHook:
        def __call__(self, handle, path):
            return {
                "domains": [
                    {
                        "id": "dom:finance@1",
                        "provenance": "authored",
                        "confidence": None,
                        "taxonomy_version": 1,
                        "assigned_at_unix": 1797632100,
                    }
                ]
            }

        def chunk_metadata(self, payload, handle):
            raise RuntimeError("the projection exploded")

    index.chunk_metadata_provider = RaisingHook()

    with caplog.at_level(logging.WARNING, logger="guaipeca.index"):
        stats = index.index()

    assert stats["published"] is True
    assert stats["errors"] == []
    handle = registry(index)["paths"][str(tmp_path / "docs" / "a.md")]
    for metadata in chunk_dicts(index, "a.md"):
        assert metadata == {DOC_HANDLE_KEY: handle}
    record = record_of(index, tmp_path / "docs", "a.md")
    assert [entry["id"] for entry in record["domains"]] == ["dom:finance@1"]
    assert any(
        "Cannot project the chunk metadata" in message.getMessage()
        for message in caplog.records
    )


# ---------------------------------------------------------------------------
# load_assigner: the deployment-file gate
# ---------------------------------------------------------------------------


def test_no_taxonomy_means_no_assigner(tmp_path):
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    assert load_assigner(tmp_path / "guaipeca.yaml", tmp_path / "corpus") is None


def test_a_programmatic_config_with_no_path_gets_the_feature_off(tmp_path):
    assert load_assigner(None, tmp_path) is None


def test_a_taxonomy_without_an_override_file_is_an_empty_assignment_set(tmp_path):
    (tmp_path / "domains.yaml").write_text(TAXONOMY, encoding="utf-8")
    assigner = load_assigner(tmp_path / "domains.yaml", tmp_path)
    assert assigner is not None
    assert assigner.overrides.documents == {}
    assert assigner("doc-0123456789abcdef", str(tmp_path / "x.md")) is None


def test_an_override_file_without_a_taxonomy_is_refused(tmp_path):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "domains.override.yaml").write_text(
        overrides_for(("/x/a.md", ["dom:finance@1"])), encoding="utf-8"
    )
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")

    with pytest.raises(DomainConfigError, match="needs an active taxonomy"):
        load_assigner(tmp_path / "guaipeca.yaml", corpus_dir)


# ---------------------------------------------------------------------------
# A broken deployment file refuses the index run, not the read route
# ---------------------------------------------------------------------------


def test_a_broken_taxonomy_refuses_the_run_and_keeps_the_generation(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    live = layout.read_pointer(tmp_path / "data" / "corpora" / "alpha")
    assert live is not None

    # Break the taxonomy the way a hand edit does: an id outside the grammar.
    (tmp_path / "domains.yaml").write_text(
        TAXONOMY.replace("dom:finance@1", "NOT-A-DOMAIN-ID"), encoding="utf-8"
    )

    broken = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    stats = broken.index_corpus("alpha")

    assert stats["published"] is False
    assert "domain configuration refused" in stats["error"]
    assert "NOT-A-DOMAIN-ID" in stats["error"]
    assert str(tmp_path / "domains.yaml") in stats["error"]
    # F7: the refusal carries the shape every other publish refusal carries, so
    # "why nothing was published" is one key for a caller.
    assert stats["refused_reason"] == "domain_config"
    assert stats["generation"] is None
    assert stats["previous_generation"] == live
    assert set(stats) == {
        "corpus",
        "error",
        "refused_reason",
        "generation",
        "published",
        "previous_generation",
    }

    # Nothing was published: the live pointer still names the first generation.
    assert layout.read_pointer(broken.corpora["alpha"].index_dir) == live

    # And the read route on that same deployment still answers.
    result = broken.search("intro", top_k=1)
    assert result["results"], result


# ---------------------------------------------------------------------------
# T5 — the document record carries the payload; the chunk carries the inherited
# view; a zero-chunk document still has a place for its assignment (§7.6).
# ---------------------------------------------------------------------------


def test_the_document_record_carries_the_authored_list(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"),
             ["dom:finance@1", "dom:ops.procurement@1"])
        ),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    record = record_of(index, tmp_path / "docs", "a.md")
    assert [entry["id"] for entry in record["domains"]] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]
    for entry in record["domains"]:
        assert entry["provenance"] == "authored"
        assert entry["confidence"] is None
        assert "method" not in entry
        assert entry["taxonomy_version"] == 1
        assert isinstance(entry["assigned_at_unix"], int)


def test_chunk_entries_are_the_document_s_entries_inherited(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    document_entries = record_of(index, tmp_path / "docs", "a.md")["domains"]
    chunk_entries = chunk_dicts(index, "a.md")[0]["domains"]
    assert len(chunk_entries) == len(document_entries) == 1

    inherited_entry = chunk_entries[0]
    document_entry = document_entries[0]
    assert inherited_entry["provenance"] == "inherited"
    assert inherited_entry["confidence"] is None
    assert "method" not in inherited_entry
    assert inherited_entry["id"] == document_entry["id"]
    assert inherited_entry["taxonomy_version"] == document_entry["taxonomy_version"]
    assert inherited_entry["assigned_at_unix"] == document_entry["assigned_at_unix"]


def test_a_zero_chunk_document_still_gets_its_assignment_on_the_record(tmp_path):
    """§7.6's "classified but has no chunks yet": the record is now that place."""
    searcher = deployment(
        tmp_path,
        {"empty.md": ""},
        overrides_for((str(tmp_path / "docs" / "empty.md"), ["dom:finance@1"])),
    )
    stats = searcher.index_corpus("alpha")

    assert stats["published"] is True
    index = searcher.corpora["alpha"]
    record = record_of(index, tmp_path / "docs", "empty.md")
    assert record["chunk_count"] == 0
    assert [entry["id"] for entry in record["domains"]] == ["dom:finance@1"]


def test_an_unassigned_document_record_keeps_the_nine_keys(tmp_path):
    """No taxonomy deployed: the record is exactly what #259 wrote (C5)."""
    searcher = deployment(tmp_path, {"a.md": REPORT})
    (tmp_path / "domains.yaml").unlink()
    searcher = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    record = record_of(index, tmp_path / "docs", "a.md")
    assert sorted(record) == [
        "aliases",
        "char_count",
        "chunk_count",
        "handle",
        "indexed_at",
        "sha256",
        "source_path",
        "state",
        "text",
    ]


def test_an_unclassified_document_with_a_taxonomy_gets_no_domains_key(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    record = record_of(index, tmp_path / "docs", "b.md")
    assert "domains" not in record
    # The fingerprint is written because a provider is installed (T7); the
    # assignment itself is absent, which is what keeps b.md unclassified.
    assert "assignment_fingerprint" in record


# ---------------------------------------------------------------------------
# T6 — the two readers. Criterion 3's "retrievable" half, through existing
# calls: `read_document_record(<document target>)` and `get_chunk(<chunk id>)`.
# #252's D1 added exactly one tool (list_targets), so len(TOOLS) == 14;
# no target-resolving tool is added (D2).
# ---------------------------------------------------------------------------


def doc_target(index, docs: Path, filename: str) -> str:
    handle = registry(index)["paths"][str(docs / filename)]
    return f"gpc://{index.corpus.name}/document/{handle}"


def chunk_id_for(index, filename: str) -> str:
    record = next(
        record
        for record in metadata_records(index)
        if record["source_path"].endswith(filename)
    )
    return str(record["id"])


def test_the_record_reader_returns_the_stored_list(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"),
             ["dom:finance@1", "dom:ops.procurement@1"])
        ),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    read = index.read_document_record(doc_target(index, tmp_path / "docs", "a.md"))
    assert read["domains"] == record_of(index, tmp_path / "docs", "a.md")["domains"]
    assert [entry["id"] for entry in read["domains"]] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]
    assert [entry["provenance"] for entry in read["domains"]] == [
        "authored",
        "authored",
    ]


def test_the_record_reader_returns_an_empty_stored_list_as_empty(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), [])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    read = index.read_document_record(doc_target(index, tmp_path / "docs", "a.md"))
    assert read["domains"] == []


def test_the_record_reader_reports_the_default_for_an_unclassified_document(
    tmp_path,
):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    read = index.read_document_record(doc_target(index, tmp_path / "docs", "b.md"))
    assert read["domains"] == [
        {"id": "dom:unknown@1", "provenance": "default"}
    ]


def test_the_record_reader_with_no_taxonomy_returns_the_twelve_keys(tmp_path):
    searcher = deployment(tmp_path, {"a.md": REPORT})
    (tmp_path / "domains.yaml").unlink()
    searcher = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]
    assert index.domain_taxonomy_version is None

    read = index.read_document_record(doc_target(index, tmp_path / "docs", "a.md"))
    assert "domains" not in read
    assert sorted(read) == [
        "aliases",
        "char_count",
        "chunk_count",
        "corpus",
        "generation",
        "handle",
        "indexed_at",
        "sha256",
        "source_path",
        "state",
        "target_id",
        "text",
    ]


def test_get_chunk_returns_the_inherited_metadata(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    read = index.get_chunk(chunk_id_for(index, "a.md"))
    assert read is not None
    assert read["metadata"]["domains"][0]["provenance"] == "inherited"
    assert read["metadata"]["domains"][0]["id"] == "dom:finance@1"
    assert read["metadata"][DOC_HANDLE_KEY] == (
        registry(index)["paths"][str(tmp_path / "docs" / "a.md")]
    )


def test_get_chunk_hands_out_a_copy_a_caller_cannot_write_back(tmp_path):
    """F5: mutating the returned metadata must not reach the index's state."""
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"),
             ["dom:finance@1", "dom:ops.procurement@1"])
        ),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]
    chunk_id = chunk_id_for(index, "a.md")

    returned = index.get_chunk(chunk_id)
    returned["metadata"]["domains"].append({"id": "dom:injected@1"})
    returned["metadata"]["domains"][0]["provenance"] = "authored"

    # The nested list is shared by every chunk of the document, so a write-back
    # would have been visible here (and to every later caller).
    again = index.get_chunk(chunk_id)
    assert [entry["id"] for entry in again["metadata"]["domains"]] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]
    assert again["metadata"]["domains"][0]["provenance"] == "inherited"


def test_get_chunk_on_an_unclassified_document_is_just_the_handle(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    read = index.get_chunk(chunk_id_for(index, "b.md"))
    assert read is not None
    assert read["metadata"] == {
        DOC_HANDLE_KEY: registry(index)["paths"][str(tmp_path / "docs" / "b.md")]
    }


# ---------------------------------------------------------------------------
# T8 — cross-cutting invariants. C5 (no taxonomy, unchanged), C7 (no
# query-time classification), and C6's five named cases, one test each.
# ---------------------------------------------------------------------------


def test_c5_a_corpus_with_no_taxonomy_is_unchanged(tmp_path):
    """Criterion 5: existing documents without domain metadata work unchanged."""
    searcher = deployment(tmp_path, {"a.md": REPORT, "b.md": PLAIN})
    (tmp_path / "domains.yaml").unlink()
    searcher = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    handles = registry(index)["paths"]
    for record in metadata_records(index):
        assert record["metadata"] == {
            DOC_HANDLE_KEY: handles[record["source_path"]]
        }
    for record in records(index).values():
        assert "domains" not in record
        assert "assignment_fingerprint" not in record


def test_c7_query_time_makes_no_provider_calls_and_reads_the_payload(tmp_path):
    """Criterion 7: usable by retrieval without reprocessing text at query time."""
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True
    index = searcher.corpora["alpha"]

    calls: list[str] = []

    def counting(handle, source_path):
        calls.append(source_path)

    index.chunk_metadata_provider = counting

    hits = searcher.search("intro", top_k=1)["results"]
    assert hits
    chunk = index.get_chunk(chunk_id_for(index, "a.md"))
    document = index.get_document_text(str(tmp_path / "docs" / "a.md"))

    assert calls == []
    assert document is not None
    assert chunk["metadata"]["domains"][0]["id"] == "dom:finance@1"
    assert chunk["metadata"]["domains"][0]["provenance"] == "inherited"


def test_c6_mixed_domain_a_two_label_document(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"),
             ["dom:finance@1", "dom:ops.procurement@1"])
        ),
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    read = index.read_document_record(doc_target(index, tmp_path / "docs", "a.md"))
    assert [entry["id"] for entry in read["domains"]] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]
    assert validate_payload(read["domains"]) == []


def test_c6_ambiguous_equal_confidence_is_ordered_by_id():
    """Two candidates the classifier cannot separate: id ascending (D6)."""
    candidates = [
        {
            "id": domain_id,
            "provenance": "inferred",
            "confidence": 0.5,
            "method": "text-classifier-v0",
            "taxonomy_version": 1,
            "assigned_at_unix": 1,
        }
        for domain_id in ("dom:ops@1", "dom:finance@1")
    ]
    merged = merge_assignments([], candidates)

    assert [entry["id"] for entry in merged] == ["dom:finance@1", "dom:ops@1"]
    assert validate_payload(merged) == []


def test_c6_unknown_document_reports_the_default_id(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    read = index.read_document_record(doc_target(index, tmp_path / "docs", "b.md"))
    assert read["domains"] == [
        {"id": "dom:unknown@1", "provenance": "default"}
    ]


def test_c6_explicit_label_end_to_end(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    assert searcher.index_corpus("alpha")["published"] is True

    index = searcher.corpora["alpha"]
    entry = record_of(index, tmp_path / "docs", "a.md")["domains"][0]
    assert entry["provenance"] == "authored"
    assert entry["id"] == "dom:finance@1"
    assert validate_payload([entry]) == []


def test_c6_inferred_label_through_the_seam(tmp_path):
    """Ruling D1: v1 ships no classifier, so `inferred` is tested by injection.

    The seam accepts an inferred-shaped payload, the record keeps its provenance
    and confidence, §7.3's rules validate, and the chunk inherits the id without
    the confidence — an inference can never be read as authoritative.

    ``CorpusIndex.index()`` is called directly rather than through the
    ``Searcher``: the searcher re-reads the deployment files before a run (T7)
    and would replace the injected provider, which is the point of an injection
    test.
    """
    searcher = deployment(tmp_path, {"a.md": REPORT})
    (tmp_path / "domains.yaml").unlink()
    searcher = Searcher(
        searcher.config, embedding_service=StubEmbedder(), converter=StubConverter()
    )
    index = searcher.corpora["alpha"]
    assert index.chunk_metadata_provider is None

    class InferredProvider:
        """An inferred label, injected the way a classifier would supply it."""

        def __call__(self, handle, path):
            return {
                "domains": [
                    {
                        "id": "dom:finance.consolidation@1",
                        "provenance": "inferred",
                        "confidence": 0.72,
                        "method": "text-classifier-v0",
                        "taxonomy_version": 1,
                        "assigned_at_unix": 1797632100,
                    }
                ]
            }

        def chunk_metadata(self, payload, handle):
            view = dict(payload)
            view["domains"] = domains.chunk_view(payload["domains"])
            return view

    index.chunk_metadata_provider = InferredProvider()
    assert index.index()["published"] is True

    entry = record_of(index, tmp_path / "docs", "a.md")["domains"][0]
    assert entry["provenance"] == "inferred"
    assert entry["confidence"] == 0.72
    assert entry["method"] == "text-classifier-v0"
    assert validate_payload(record_of(index, tmp_path / "docs", "a.md")["domains"]) == []

    inherited_entry = chunk_dicts(index, "a.md")[0]["domains"][0]
    assert inherited_entry["id"] == "dom:finance.consolidation@1"
    assert inherited_entry["provenance"] == "inherited"
    assert inherited_entry["confidence"] is None
    assert "method" not in inherited_entry


# ---------------------------------------------------------------------------
# F3 — one taxonomy parse per run, not one per corpus. §7.5: "One version is
# active at a time — the one the index was built with."
# ---------------------------------------------------------------------------


def two_corpora(tmp_path) -> Searcher:
    """A deployment with one taxonomy and two corpora, one override each."""
    data_dir = tmp_path / "data"
    corpora = []
    for name, ids in (
        ("alpha", ["dom:finance@1"]),
        ("beta", ["dom:ops.procurement@1"]),
    ):
        docs = tmp_path / name
        docs.mkdir()
        (docs / "a.md").write_text(REPORT, encoding="utf-8")
        corpus_dir = data_dir / "corpora" / name
        corpus_dir.mkdir(parents=True)
        (corpus_dir / domains.OVERRIDE_FILENAME).write_text(
            overrides_for((str(docs / "a.md"), ids)), encoding="utf-8"
        )
        corpora.append(
            CorpusConfig(name=name, path=str(docs), extensions=[".md"])
        )

    (tmp_path / "domains.yaml").write_text(TAXONOMY, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    config = GuaipecaConfig(
        corpora=corpora,
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(data_dir)),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    return Searcher(
        config, embedding_service=StubEmbedder(), converter=StubConverter()
    )


def test_one_run_parses_the_deployment_taxonomy_once(tmp_path, monkeypatch):
    """F3: one ``index all`` reads each deployment file exactly once."""
    reads: list[str] = []
    original = Path.read_text

    def counting(self, *args, **kwargs):
        reads.append(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)

    searcher = two_corpora(tmp_path)
    reads.clear()  # construction reads the files once; count the run alone

    stats = searcher.index_corpus("all")

    assert [corpus["published"] for corpus in stats["corpora"]] == [True, True]
    assert reads.count(str(tmp_path / "domains.yaml")) == 1
    for name in ("alpha", "beta"):
        override = tmp_path / "data" / "corpora" / name
        assert reads.count(
            str(override / domains.OVERRIDE_FILENAME)
        ) == 1

    # Both corpora were classified under the same parsed taxonomy: one object,
    # so one run cannot hold two contents of the same version.
    alpha = searcher._domain_assigners["alpha"]
    beta = searcher._domain_assigners["beta"]
    assert alpha.taxonomy is beta.taxonomy
    assert alpha.taxonomy_version == beta.taxonomy_version == 1
    assert "dom:finance@1" in alpha.taxonomy.ids
