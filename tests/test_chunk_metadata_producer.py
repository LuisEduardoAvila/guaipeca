"""Chunk-metadata producer (guaipeca#259, T-8, R3#1–R3#3).

The slot stops being empty: every chunk the indexer builds carries its owning
document handle, and a payload supplied through the producer comes back
identical after a reload.  The loader is not the producer, and the payload's
keys stay #257's — this file only round-trips a stand-in.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex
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
    def convert(self, path):
        return Path(path).read_text(encoding="utf-8")


REPORT = "# Report\n\nintro\n\n## Budget\n\none thousand\n\n## Travel\n\ntwo thousand\n"


def build(tmp_path: Path, files: dict[str, str] | None = None) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for filename, text in (files or {"a.md": REPORT}).items():
        path = docs / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def fresh_view(tmp_path: Path) -> CorpusIndex:
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(tmp_path / "docs"), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def metadata_records(index: CorpusIndex) -> list[dict]:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))


def registry(index: CorpusIndex) -> dict:
    return json.loads(layout.registry_path(index.index_dir).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# R3#1 — every chunk carries a non-empty metadata dict with its handle
# ---------------------------------------------------------------------------


def test_every_chunk_carries_its_owning_document_handle(tmp_path):
    index = build(tmp_path)
    index.index()

    records = metadata_records(index)
    assert records
    handles = registry(index)["paths"]

    for record in records:
        assert record["metadata"] != {}
        handle = record["metadata"][DOC_HANDLE_KEY]
        assert handle == handles[record["source_path"]]
        assert re.fullmatch(r"doc-[0-9a-f]{16}", handle)


def test_a_document_with_no_payload_configured_still_gets_the_handle(tmp_path):
    index = build(tmp_path, {"plain.md": "# Plain\n\nno payload anywhere\n"})
    assert index.chunk_metadata_provider is None

    index.index()

    records = metadata_records(index)
    assert [record["metadata"] for record in records] == [
        {DOC_HANDLE_KEY: registry(index)["paths"][records[0]["source_path"]]}
    ]


# ---------------------------------------------------------------------------
# R3#2 — a stand-in payload round-trips unchanged through the slot
# ---------------------------------------------------------------------------


def test_a_stand_in_payload_round_trips_unchanged(tmp_path):
    index = build(tmp_path)
    payloads: dict[str, dict] = {}

    def provider(handle: str, source_path: str) -> dict:
        payload = {
            DOC_HANDLE_KEY: handle,
            "domains": [{"id": "dom:finance@1", "provenance": "inherited"}],
            "sentinel": "kept-opaque",
            "nested": {"n": 3, "ok": True},
        }
        payloads[source_path] = payload
        return payload

    index.chunk_metadata_provider = provider
    index.index()

    reloaded = fresh_view(tmp_path)
    reloaded.list_documents()  # force the load
    assert reloaded._chunks
    for chunk in reloaded._chunks:
        assert chunk.metadata == payloads[chunk.source_path]

    # And the persisted records agree with what the producer returned.
    for record in metadata_records(index):
        assert record["metadata"] == payloads[record["source_path"]]


def test_a_provider_cannot_reassign_the_owning_document_handle(tmp_path):
    """The handle is the producer's fact, not the payload's (guaipeca#257, T3).

    #259 used ``setdefault``, so a provider that returned
    ``document_target_id`` overwrote the handle the registry minted for the
    file and the chunk came back attributed to a document it does not belong
    to.  A payload may add keys; it may not rename the owner.
    """
    index = build(tmp_path)
    index.chunk_metadata_provider = lambda handle, path: {
        DOC_HANDLE_KEY: "doc-0000000000000000"
    }
    index.index()

    handles = registry(index)["paths"]
    records = metadata_records(index)
    assert records
    for record in records:
        assert record["metadata"][DOC_HANDLE_KEY] == handles[record["source_path"]]


def test_the_producer_adds_the_handle_when_the_payload_omits_it(tmp_path):
    index = build(tmp_path)
    index.chunk_metadata_provider = lambda handle, path: {"sentinel": "x"}
    index.index()

    for record in metadata_records(index):
        assert record["metadata"]["sentinel"] == "x"
        assert re.fullmatch(r"doc-[0-9a-f]{16}", record["metadata"][DOC_HANDLE_KEY])


# ---------------------------------------------------------------------------
# R3#3 — the producer is not the loader
# ---------------------------------------------------------------------------


def test_the_loader_is_the_only_metadata_keyword_site_in_src():
    hits = []
    for path in sorted(Path("src").rglob("*.py")):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if "metadata=" in line:
                hits.append((path.as_posix(), number, line.strip()))
    assert len(hits) == 1, hits
    path, _, line = hits[0]
    assert path == "src/guaipeca/index.py"
    # The single hit is the loader's read, not a write or a constructor call.
    assert 'metadata=c.get("metadata", {})' in line


def test_the_diff_contains_a_write_site_in_the_chunk_construction_path():
    source = Path("src/guaipeca/index.py").read_text(encoding="utf-8")
    # The producer assigns onto the chunks chunk_file returned, which is a write
    # site distinct from the loader.
    assert "chunk.metadata = dict(chunk_metadata)" in source
    assert source.count("chunk.metadata = dict(chunk_metadata)") == 1
