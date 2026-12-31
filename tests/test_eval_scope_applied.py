"""The applied-scope assertion and the reindex policy (#297, T3/T2).

The defect this file is built to catch: a scoped run scores from the
generation's stored assignment while the payload names the override file on
disk. When the file was edited or removed after the build, the payload's
``override.sha256`` is the *present* file — populated and byte-equal in the
edited case — so nothing in the 1.5/1.6 payload could tell a correct run from
a stale one. G4 refuses both, and the payload's ``membership`` block states
the claim it checked.

THE NEGATIVE CONTROL (TRAP-1). The red arms are built as
**build-with-override -> edit/delete -> run without --reindex**, never from an
empty data directory: a fresh dir with no override is caught by G3's
``mean 0.00`` refusal, which passes against an implementation that does
nothing. The red assertions therefore require the **G4 membership wording with
compared documents > 0** (see ``test_red_a_*`` and ``test_red_b_*``), not merely
a non-zero exit code.

COST (D6). The generation is built by the real ``Searcher``/``CorpusIndex``/
``DomainAssigner``/records/gates with a deterministic offline
``EmbeddingService`` injected through the same ``sys.modules`` seam
``_stub_deps`` uses. Five pages, ~0.2 s to build, ~0.01 s per reuse arm: no
marker, no environment skip, so CI runs it like every other test.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

from guaipeca import layout

DIM = 384
PAGES = {
    "a.md": "alpha body " * 40,
    "b.md": "alpha body " * 40,
    "e.md": "alpha body " * 40,
    "c.md": "beta body " * 40,
    "d.md": "beta body " * 40,
}
# a/b/e are alpha, c/d are beta. The query's scope keeps three documents, so G3
# does not fire and a single-member flip leaves two: the arms below turn on
# membership, not on the partition gate.
ASSIGNMENTS = {
    "a.md": "dom:alpha@1",
    "b.md": "dom:alpha@1",
    "e.md": "dom:alpha@1",
    "c.md": "dom:beta@1",
    "d.md": "dom:beta@1",
}
TAXONOMY = """taxonomy_version: 1
domains:
  - id: dom:alpha@1
    label: Alpha
  - id: dom:beta@1
    label: Beta
  - id: dom:unknown@1
    label: Unknown
    reserved: true
"""


class _FakeEmbedder:
    """Deterministic, offline, 384-d. The subject is the generation, not recall."""

    def __init__(self, model_name=None, cache_dir=None, dimensions=DIM,
                 preprocess=False, cache_ttl_seconds=0, cache_max_entries=0,
                 **kwargs):
        self.model_name = model_name or "fake-model"
        self.dimensions = dimensions
        self.preprocess = preprocess

    @staticmethod
    def _vec(text):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        vector = np.frombuffer((digest * 12)[:DIM], dtype=np.uint8).astype(
            np.float32
        ) + 1.0
        return vector / np.linalg.norm(vector)

    def embed(self, texts):
        return np.stack([self._vec(text) for text in texts])

    def embed_query(self, text):
        return self._vec(text)

    def clear_cache(self):
        pass


@pytest.fixture()
def fake_embedding():
    """The ``_stub_deps`` seam: only EmbeddingService is fake, the rest is real."""
    import guaipeca.embedding as real

    module = ModuleType("guaipeca.embedding")
    module.EmbeddingService = _FakeEmbedder
    for name in dir(real):
        if not name.startswith("__") and not hasattr(module, name):
            setattr(module, name, getattr(real, name))
    with patch.dict(sys.modules, {"guaipeca.embedding": module}):
        yield


def _deployment(tmp_path: Path) -> SimpleNamespace:
    pages = tmp_path / "pages"
    pages.mkdir()
    for name, body in PAGES.items():
        (pages / name).write_text(f"# {name}\n\n{body}\n", encoding="utf-8")

    data_dir = tmp_path / "data"
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "corpora": [
                    {
                        "name": "tiny",
                        "path": str(pages),
                        "extensions": [".md"],
                        "weight": 1.0,
                    }
                ],
                "embedding": {
                    "model": "fake-model",
                    "dimensions": DIM,
                    "cache_dir": str(tmp_path / "models"),
                    "preprocess": False,
                    "cache_ttl_seconds": 0,
                    "cache_max_entries": 0,
                },
                "chunking": {
                    "max_size": 2000,
                    "overlap": 200,
                    "table_aware": True,
                    "split_on_headings": True,
                },
                "indexing": {
                    "data_dir": str(data_dir),
                    "incremental": True,
                    "max_file_size": 52428800,
                    "exclude_dirs": ["node_modules", ".git", "venv", "__pycache__"],
                },
                "search": {
                    "hybrid": True,
                    "bm25_weight": 1.0,
                    "dense_weight": 1.0,
                    "rrf_k": 60,
                    "toc_rerank": False,
                    "max_chars": 8000,
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (tmp_path / "domains.yaml").write_text(TAXONOMY, encoding="utf-8")

    golden = tmp_path / "golden.yaml"
    golden.write_text(
        "queries:\n"
        '  - query: "alpha body"\n'
        "    corpus: tiny\n"
        '    expect: ["a.md"]\n'
        "    domains: [dom:alpha@1]\n",
        encoding="utf-8",
    )

    override = data_dir / "corpora" / "tiny" / "domains.override.yaml"
    override.parent.mkdir(parents=True)
    override.write_text(_override_text(pages, ASSIGNMENTS), encoding="utf-8")

    return SimpleNamespace(
        tmp_path=tmp_path,
        pages=pages,
        data_dir=data_dir,
        config=config,
        golden=golden,
        override=override,
    )


def _override_text(pages: Path, assignments: dict[str, str]) -> str:
    lines = ["taxonomy_version: 1", "documents:"]
    for name, member in assignments.items():
        lines.append(f'  "{pages / name}":')
        lines.append(f"    domains: [{member}]")
    return "\n".join(lines) + "\n"


def _run(dep: SimpleNamespace, *extra: str, out: Path | None = None) -> int:
    destination = out or dep.tmp_path / "payload.json"
    return er.main(
        [
            "--queries",
            str(dep.golden),
            "--config",
            str(dep.config),
            "--modes",
            "hybrid",
            "--json",
            str(destination),
            *extra,
        ]
    )


def _green_payload(dep: SimpleNamespace, fake_embedding) -> dict:
    """Build with the override, then run without --reindex: the GREEN arm."""
    assert _run(dep, "--reindex", out=dep.tmp_path / "build.json") == 0
    out = dep.tmp_path / "green.json"
    assert _run(dep, out=out) == 0
    return json.loads(out.read_text(encoding="utf-8"))


def _generation(dep: SimpleNamespace) -> Path:
    gen = layout.live_generation_dir(dep.data_dir / "corpora" / "tiny")
    assert gen is not None
    return gen


def _records(dep: SimpleNamespace) -> dict:
    return json.loads(
        (_generation(dep) / "document_records.json").read_text(encoding="utf-8")
    )


def _record_for(dep: SimpleNamespace, filename: str) -> dict:
    for record in _records(dep).values():
        if str(record.get("source_path", "")).endswith(filename):
            return record
    raise AssertionError(f"no record for {filename}")


# ---------------------------------------------------------------------------
# GREEN: the payload states the assignment it applied
# ---------------------------------------------------------------------------


def test_green_payload_is_1_7_and_the_applied_digest_equals_the_on_disk(
    tmp_path, fake_embedding
):
    dep = _deployment(tmp_path)
    payload = _green_payload(dep, fake_embedding)

    assert payload["schema_version"] == "1.7"
    corpus = payload["provenance"]["corpora"]["tiny"]
    membership = corpus["override"]["membership"]
    assert membership["applied_sha256"] == membership["on_disk_sha256"]
    assert membership["documents"] == len(PAGES) > 0
    assert membership["mismatched"] == 0
    # The applied digest is a digest of the stored records, recomputable from
    # the payload's own scope.documents map: same order, same ids.
    assert len(corpus["override"]["sha256"]) == 64


def test_a_matching_generation_runs_scoped_without_a_new_flag(
    tmp_path, fake_embedding, capsys
):
    """T2 criterion 5: steady state is unchanged; no --allow-stale exists."""
    dep = _deployment(tmp_path)
    assert _run(dep, "--reindex", out=dep.tmp_path / "build.json") == 0
    with pytest.raises(SystemExit) as excinfo:
        er.main(["--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "--reindex" in help_text
    assert "allow-stale" not in help_text
    assert _run(dep, out=dep.tmp_path / "again.json") == 0


# ---------------------------------------------------------------------------
# RED A: the override is deleted after the build, not reindexed
# ---------------------------------------------------------------------------


def test_red_a_deleted_override_refuses_and_names_the_disagreeing_pages(
    tmp_path, fake_embedding, capsys
):
    dep = _deployment(tmp_path)
    _green_payload(dep, fake_embedding)
    dep.override.unlink()
    capsys.readouterr()  # drop the build/green output

    out = dep.tmp_path / "red_a.json"
    assert _run(dep, out=out) == 1
    err = capsys.readouterr().err

    assert not out.exists(), "a refused run must leave no --json artifact"
    # TRAP-1: G4's membership wording, and the compared-document count is > 0.
    # An arm built from an empty data dir says "the scope keeps 0 documents"
    # (G3, mean 0.00) with nothing compared and fails this test.
    assert "G4 refuses this run" in err
    assert "the generation was built from a different domain override" in err
    assert re.search(
        r"\b5 of 5 stored document records disagree\b", err
    ), err
    assert "mean 0.00" not in err
    # The refusal names the disagreeing pages: the first three, plus the count
    # of the rest (the example cap is part of the message's budget).
    named_pages = [page for page in sorted(PAGES) if page in err]
    assert len(named_pages) == 3, err
    assert "and 2 more" in err
    assert "--reindex" in err


# ---------------------------------------------------------------------------
# RED B: one member flipped after the build, never applied
# ---------------------------------------------------------------------------


def test_red_b_flipped_member_refuses_even_though_the_digest_is_populated(
    tmp_path, fake_embedding, capsys
):
    dep = _deployment(tmp_path)
    green = _green_payload(dep, fake_embedding)
    records_before = (
        (_generation(dep) / "document_records.json").read_bytes()
    )
    assert _record_for(dep, "b.md")["domains"][0]["id"] == "dom:alpha@1"

    # Flip b.md's member; every key is unchanged, so nothing about the file's
    # shape is a hint that the generation predates it.
    flipped = dict(ASSIGNMENTS, **{"b.md": "dom:beta@1"})
    dep.override.write_text(_override_text(dep.pages, flipped), encoding="utf-8")
    edited_digest = hashlib.sha256(dep.override.read_bytes()).hexdigest()
    capsys.readouterr()

    out = dep.tmp_path / "red_b.json"
    assert _run(dep, out=out) == 1
    err = capsys.readouterr().err

    assert not out.exists(), "a refused run must leave no --json artifact"
    assert "G4 refuses this run" in err
    assert re.search(r"\b1 of 5 stored document records disagree\b", err), err
    assert "b.md" in err, "the refusal must name the flipped page"
    assert "dom:beta@1" in err
    # The point of the arm: `override.sha256` WOULD have been populated and
    # byte-equal to the edited file, so a `sha256 is None` fix ships this run.
    original = _override_text(dep.pages, ASSIGNMENTS).encode("utf-8")
    assert green["provenance"]["corpora"]["tiny"]["override"][
        "sha256"
    ] == hashlib.sha256(original).hexdigest()
    assert edited_digest != green["provenance"]["corpora"]["tiny"]["override"][
        "sha256"
    ]
    # And the stored record still holds the pre-edit member: the numbers the
    # run scored are the old assignment, which is why the payload would lie.
    assert (
        (_generation(dep) / "document_records.json").read_bytes()
        == records_before
    )
    assert _record_for(dep, "b.md")["domains"][0]["id"] == "dom:alpha@1"


# ---------------------------------------------------------------------------
# T2: the repair is --reindex, and no run rebuilds on its own
# ---------------------------------------------------------------------------


def test_a_mismatched_run_never_calls_index_corpus(
    tmp_path, fake_embedding, capsys, monkeypatch
):
    dep = _deployment(tmp_path)
    _green_payload(dep, fake_embedding)
    flipped = dict(ASSIGNMENTS, **{"b.md": "dom:beta@1"})
    dep.override.write_text(_override_text(dep.pages, flipped), encoding="utf-8")
    capsys.readouterr()

    from guaipeca import search as search_module

    calls = []
    real = search_module.Searcher.index_corpus

    def counted(self, *args, **kwargs):
        calls.append((args, kwargs))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(search_module.Searcher, "index_corpus", counted)
    out = dep.tmp_path / "no_rebuild.json"
    assert _run(dep, out=out) == 1
    assert calls == [], "a mismatched run must not rebuild the generation"
    assert not out.exists()


def test_reindex_repairs_an_edited_override(tmp_path, fake_embedding):
    dep = _deployment(tmp_path)
    _green_payload(dep, fake_embedding)
    flipped = dict(ASSIGNMENTS, **{"b.md": "dom:beta@1"})
    dep.override.write_text(_override_text(dep.pages, flipped), encoding="utf-8")

    out = dep.tmp_path / "repaired.json"
    assert _run(dep, "--reindex", out=out) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert payload["schema_version"] == "1.7"
    membership = payload["provenance"]["corpora"]["tiny"]["override"]
    assert membership["membership"]["applied_sha256"] == membership[
        "membership"
    ]["on_disk_sha256"]
    assert membership["membership"]["mismatched"] == 0
    stored = payload["provenance"]["scope"]["documents"]["tiny"]["b.md"]
    assert [entry["id"] for entry in stored["domains"]] == ["dom:beta@1"]


def test_reindex_turns_a_deletion_into_the_empty_scope_refusal(
    tmp_path, fake_embedding, capsys
):
    dep = _deployment(tmp_path)
    _green_payload(dep, fake_embedding)
    dep.override.unlink()
    capsys.readouterr()

    out = dep.tmp_path / "rebuilt_empty.json"
    assert _run(dep, "--reindex", out=out) == 1
    err = capsys.readouterr().err

    assert not out.exists()
    assert "G3 refuses this run" in err
    assert "the scope keeps 0 documents" in err
    assert "G4 refuses this run" not in err


def test_the_vanished_path_guard_leaves_the_generation_byte_identical(
    tmp_path, fake_embedding, capsys
):
    """The existing :2685-2701 guard protects a populated index on --reindex."""
    dep = _deployment(tmp_path)
    _green_payload(dep, fake_embedding)
    records = _generation(dep) / "document_records.json"
    before = hashlib.sha256(records.read_bytes()).hexdigest()
    moved = dep.pages.with_name("pages-moved")
    dep.pages.rename(moved)
    capsys.readouterr()

    with pytest.raises(
        SystemExit, match="path does not exist or is not a directory"
    ):
        _run(dep, "--reindex", out=dep.tmp_path / "never.json")

    assert hashlib.sha256(records.read_bytes()).hexdigest() == before
    assert not (dep.tmp_path / "never.json").exists()


# ---------------------------------------------------------------------------
# T3 criterion 6: scoped + must_not is pinned to 1.7 and carries both records
# ---------------------------------------------------------------------------


def test_scoped_plus_must_not_claims_1_7_and_carries_both_records(
    tmp_path, fake_embedding
):
    dep = _deployment(tmp_path)
    dep.golden.write_text(
        "queries:\n"
        '  - query: "alpha body"\n'
        "    corpus: tiny\n"
        '    expect: ["a.md"]\n'
        '    must_not: ["c.md"]\n'
        "    domains: [dom:alpha@1]\n",
        encoding="utf-8",
    )
    assert _run(dep, "--reindex", out=dep.tmp_path / "build.json") == 0
    out = dep.tmp_path / "both.json"
    assert _run(dep, out=out) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert payload["schema_version"] == "1.7"
    assert "must_not_violations" in payload["reports"][0]
    assert payload["provenance"]["corpora"]["tiny"]["override"]["membership"][
        "mismatched"
    ] == 0
