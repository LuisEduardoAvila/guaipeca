"""The committed domain fixture (#269 T1/T2).

The taxonomy is deployment data authored for this experiment, and the
rationale file is the reviewable partition: one entry per corpus document,
keyed by corpus-relative path, with the domain, the reason, the query-side cue
and the defensible alternative. This test keeps the two files and the scoped
golden set joined; without it the partition is prose and the oracle fixture can
drift silently.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

from guaipeca.domains import load_taxonomy

FIXTURE = ROOT / "benchmarks" / "fixture"
TAXONOMY = FIXTURE / "domains.yaml"
RATIONALE = FIXTURE / "domains.rationale.yaml"
CORPUS = FIXTURE / "corpus"
GOLDEN = FIXTURE / "golden.yaml"
SCOPED_GOLDEN = FIXTURE / "golden-domains.yaml"


def _raw_taxonomy() -> dict:
    return yaml.safe_load(TAXONOMY.read_text(encoding="utf-8"))


def _rationale() -> dict:
    return yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))


def test_taxonomy_is_accepted_and_has_one_reserved_unknown():
    taxonomy = load_taxonomy(TAXONOMY)
    assert taxonomy.version == 1
    assert taxonomy.unknown_id == "dom:unknown@1"
    reserved = [entry for entry in taxonomy.entries if entry.reserved]
    assert [entry.id for entry in reserved] == ["dom:unknown@1"]

    members = [entry for entry in taxonomy.entries if not entry.reserved]
    assert 2 <= len(members) <= 3
    raw = {entry["id"]: entry for entry in _raw_taxonomy()["domains"]}
    for member in members:
        assert member.label.strip()
        description = raw[member.id].get("description", "").strip()
        assert description, f"{member.id} has no membership rule"
        assert not description.lower().startswith("everything else")


def test_rationale_covers_the_corpus_once():
    documents = _rationale()["documents"]
    corpus_files = sorted(
        path.name for path in CORPUS.iterdir() if path.is_file()
    )
    assert sorted(documents) == corpus_files
    assert len(documents) == 8
    for name in documents:
        assert not Path(name).is_absolute(), f"{name} must be corpus-relative"
        assert Path(name).parts[0] != "..", f"{name} escapes the corpus"
    assert len(set(documents)) == len(documents)


def test_rationale_ids_are_closed_members_and_every_member_is_used():
    taxonomy = load_taxonomy(TAXONOMY)
    documents = _rationale()["documents"]
    used: set[str] = set()
    for name, entry in documents.items():
        ids = entry.get("domains")
        assert isinstance(ids, list) and ids, f"{name} has no domain"
        assert len(set(ids)) == len(ids), f"{name} repeats a domain"
        for domain_id in ids:
            assert domain_id in taxonomy.ids, f"{name}: {domain_id} not in taxonomy"
            assert domain_id != taxonomy.unknown_id, (
                f"{name} names the reserved default"
            )
        used.update(ids)

        assert entry.get("reason", "").strip(), f"{name} has no reason"
        assert entry.get("cue", "").strip(), f"{name} has no query-side cue"
        assert entry.get("rejected_because", "").strip(), (
            f"{name} has no rejected_because"
        )

        alternative = entry.get("alternative")
        if alternative is None:
            # Premises §2.2: retention_policy.md is the one forced assignment.
            assert name == "retention_policy.md"
        else:
            assert alternative in taxonomy.ids
            assert alternative != taxonomy.unknown_id
            assert alternative not in ids

    assert used == {entry.id for entry in taxonomy.entries if not entry.reserved}


def test_rationale_schema_names_its_taxonomy():
    schema = _rationale()["schema"]
    taxonomy = load_taxonomy(TAXONOMY)
    assert schema["taxonomy_version"] == taxonomy.version
    assert schema["corpus"] == "benchmark-docs"


def test_scoped_golden_rows_match_the_partition():
    documents = _rationale()["documents"]
    queries = er.load_golden_set(str(SCOPED_GOLDEN))
    assert len(queries) == 25
    for query in queries:
        assert query["domains"], f"{query['query']!r} has no domains"
        assert len(query["expect"]) == 1
        expected = query["expect"][0]
        assert set(query["domains"]) == set(documents[expected]["domains"]), (
            f"{query['query']!r} scopes {query['domains']} but "
            f"{expected} is assigned {documents[expected]['domains']}"
        )


def test_unscoped_golden_has_no_row_scope():
    queries = er.load_golden_set(str(GOLDEN))
    assert len(queries) == 25
    assert all(query["domains"] is None for query in queries), (
        "golden.yaml is the unscoped arm; per-row scope belongs to "
        "golden-domains.yaml"
    )


def test_rationale_and_taxonomy_are_committed_beside_the_config():
    # T1's feature-flip: taxonomy_path_for(config.yaml) is the repository
    # fixture, so the taxonomy is active for runs that use it.
    from guaipeca.domains import taxonomy_path_for

    assert taxonomy_path_for(FIXTURE / "config.yaml") == TAXONOMY.resolve()
