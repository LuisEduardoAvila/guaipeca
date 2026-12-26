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
from guaipeca.domains import DomainConfigError, load_assigner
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


def test_the_assigner_is_asked_once_per_indexed_document(tmp_path):
    searcher = deployment(
        tmp_path,
        {"a.md": REPORT, "b.md": PLAIN},
        overrides_for((str(tmp_path / "docs" / "a.md"), ["dom:finance@1"])),
    )
    index = searcher.corpora["alpha"]
    assigner = index.chunk_metadata_provider
    assert isinstance(assigner, domains.DomainAssigner)

    calls: list[str] = []

    def counting(handle, source_path):
        calls.append(source_path)
        return assigner(handle, source_path)

    counting.fingerprint = assigner.fingerprint
    index.chunk_metadata_provider = counting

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

    # Nothing was published: the live pointer still names the first generation.
    assert layout.read_pointer(broken.corpora["alpha"].index_dir) == live

    # And the read route on that same deployment still answers.
    result = broken.search("intro", top_k=1)
    assert result["results"], result
