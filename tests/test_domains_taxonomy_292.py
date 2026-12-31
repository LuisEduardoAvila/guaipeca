"""The DevDocs taxonomy, its per-page rationale, and the projection (#292).

Three claims are proven here, and nothing else:

* the taxonomy **generated** by `tools/generate_domains_taxonomy.py` loads by
  ``load_taxonomy``'s own rules (R1-R7), has exactly two non-reserved members
  with positive rules, and carries **no** ``parent:`` — the family split needs
  no hierarchy, and a ``parent`` would imply a member is a sub-case of another;
  and its bytes still match the ``taxonomy_sha256`` pin in the rationale, so a
  generator edit without a pin update is a red;
* `domains.rationale.yaml` covers the corpus **exactly once**, keyed by the
  ``doc_id`` each page's heading carries, every member used, every entry
  justified against its alternative, and its 340-page assignment still matches
  the ``partition_sha256`` pin, so a silent rebalance is a red;
* `tools/project_domains.py` maps 340/340 ``doc_id``s to the 340 scanned paths,
  derives the walked key form, and its output passes the index's own
  ``check_override_keys(..., require_complete=True)``.

The taxonomy is **not committed** (a taxonomy beside ``config.yaml`` flips the
corpus and the unscoped ``probe-run.json`` could never be reproduced again), so
the tests read it from the generator, exactly as a run does.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import project_domains
from generate_domains_taxonomy import taxonomy_bytes

from guaipeca.domains import check_override_keys, load_overrides, load_taxonomy

FIXTURE = ROOT / "benchmarks" / "fixture-devdocs"
RATIONALE = FIXTURE / "domains.rationale.yaml"
CORPUS = FIXTURE / "corpus"


def _rationale() -> dict:
    return yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))


@pytest.fixture

def taxonomy_path(tmp_path: Path) -> Path:
    """The generated taxonomy, in a scratch directory — where a run puts it."""
    path = tmp_path / "taxonomy" / "domains.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(taxonomy_bytes())
    return path


@pytest.fixture

def taxonomy(taxonomy_path: Path):
    return load_taxonomy(taxonomy_path)


def _pages() -> dict[Path, str]:
    """Every page and the ``doc_id`` its heading carries."""
    pages = {}
    for path in sorted(CORPUS.rglob("*.md")):
        pages[path] = path.read_text(encoding="utf-8").split("\n", 1)[0][3:].strip()
    return pages


# ---------------------------------------------------------------------------
# The taxonomy
# ---------------------------------------------------------------------------


def test_taxonomy_loads_and_has_two_members_plus_the_reserved_report(taxonomy):
    members = [entry.id for entry in taxonomy.entries if not entry.reserved]
    assert members == ["dom:web-request@1", "dom:data-array@1"]
    assert taxonomy.unknown_id == "dom:unknown@1"


def test_the_generated_taxonomy_matches_its_committed_pin():
    """The pin replaces the committed file: a generator edit alone is a red."""
    pinned = _rationale().get("taxonomy_sha256")
    assert pinned, "domains.rationale.yaml carries no taxonomy_sha256 pin"
    assert hashlib.sha256(taxonomy_bytes()).hexdigest() == pinned, (
        "the generator's bytes no longer match taxonomy_sha256; update both in one commit"
    )


def test_the_taxonomy_is_not_in_the_committed_tree():
    """The precondition `test_config_carries_no_taxonomy` enforces on the live path."""
    assert not (FIXTURE / "domains.yaml").exists()


def test_every_member_carries_a_positive_rule_and_none_is_everything_else(taxonomy_path: Path):
    """The rule lives in `description`; the loader does not require it, so pin it."""
    raw = yaml.safe_load(taxonomy_path.read_text(encoding="utf-8"))
    for entry in raw["domains"]:
        if entry.get("reserved"):
            continue
        assert "Positive rule:" in entry["description"], entry["id"]
        assert not entry["description"].lower().startswith("everything else")


def test_taxonomy_carries_no_parent(taxonomy_path: Path):
    """The family split needs no hierarchy; a parent would imply a sub-case."""
    raw = yaml.safe_load(taxonomy_path.read_text(encoding="utf-8"))
    assert [entry for entry in raw["domains"] if "parent" in entry] == []


def test_taxonomy_is_a_file_the_scratch_config_copies():
    """The taxonomy is copied beside a scratch config, never used in place.

    `test_devdocs_supplement.py::test_config_carries_no_taxonomy` enforces the
    precondition in the live code path; this asserts the copy source exists and
    that the committed config is still the unscoped one.
    """
    assert taxonomy_bytes().decode("utf-8")
    assert (FIXTURE / "config.yaml").is_file()


# ---------------------------------------------------------------------------
# The rationale
# ---------------------------------------------------------------------------


def test_rationale_covers_the_corpus_exactly_once_by_doc_id():
    documents = _rationale()["documents"]
    doc_ids = set(_pages().values())
    assert len(doc_ids) == 340
    assert set(documents) == doc_ids
    assert len(documents) == 340


def test_the_partition_matches_its_pin():
    """The taxonomy digest cannot see a membership edit; this pin can."""
    raw = _rationale()
    pinned = raw.get("partition_sha256")
    assert pinned, "domains.rationale.yaml carries no partition_sha256 pin"
    assert project_domains.partition_sha256(raw["documents"]) == pinned, (
        "a page's member changed without updating partition_sha256"
    )


def test_every_rationale_entry_is_justified(taxonomy):
    counts: dict[str, int] = {}
    for doc_id, entry in _rationale()["documents"].items():
        assert entry["member"] in taxonomy.ids, doc_id
        assert entry["member"] != taxonomy.unknown_id, doc_id
        assert entry.get("reason"), doc_id
        assert entry.get("cue"), doc_id
        assert entry.get("alternative") in taxonomy.ids, doc_id
        assert entry["alternative"] != entry["member"], doc_id
        assert entry.get("rejected_because"), doc_id
        counts[entry["member"]] = counts.get(entry["member"], 0) + 1
    assert counts == {"dom:web-request@1": 100, "dom:data-array@1": 240}


def test_the_flask_family_is_web_request_and_the_pandas_family_is_data_array():
    """The partition follows the pages, not a directory rule: checked per page."""
    documents = _rationale()["documents"]
    for doc_id, entry in documents.items():
        is_flask = doc_id.startswith("flask.api.index#flask.")
        is_pandas = doc_id.startswith("pandas.reference.api.pandas.")
        assert is_flask or is_pandas, doc_id
        assert not (is_flask and is_pandas), doc_id
        assert entry["member"] == (
            "dom:web-request@1" if is_flask else "dom:data-array@1"
        ), doc_id


# ---------------------------------------------------------------------------
# The projection
# ---------------------------------------------------------------------------


def test_projection_maps_340_pages_and_passes_the_index_guard(tmp_path, taxonomy_path: Path):
    scratch_config = tmp_path / "config.yaml"
    scratch_config.write_text((FIXTURE / "config.yaml").read_text(encoding="utf-8"))
    (tmp_path / "domains.yaml").write_text(
        taxonomy_path.read_text(encoding="utf-8"), encoding="utf-8"
    )

    override, report = project_domains.project(RATIONALE, scratch_config)
    assert report["documents"] == report["pages"] == 340
    assert report["counts"] == {"dom:data-array@1": 240, "dom:web-request@1": 100}

    path = tmp_path / "domains.override.yaml"
    path.write_text(yaml.safe_dump(override, sort_keys=True))
    loaded = load_overrides(path, load_taxonomy(tmp_path / "domains.yaml"))
    scanned = [key for key in override["documents"]]
    assert check_override_keys(
        loaded, report["corpus_root"], scanned, require_complete=True
    ) is None


def test_projection_refuses_a_rationale_entry_with_no_page(tmp_path, taxonomy_path: Path):
    raw = _rationale()
    raw["documents"]["flask.api.index#flask.NotAPage"] = raw["documents"][
        "flask.api.index#flask.Flask"
    ].copy()
    broken = tmp_path / "domains.rationale.yaml"
    broken.write_text(yaml.safe_dump(raw, sort_keys=True))
    scratch_config = tmp_path / "config.yaml"
    scratch_config.write_text((FIXTURE / "config.yaml").read_text(encoding="utf-8"))
    (tmp_path / "domains.yaml").write_text(
        taxonomy_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="name no page"):
        project_domains.project(broken, scratch_config)


def test_projection_refuses_a_partition_edit(tmp_path, taxonomy_path: Path):
    raw = _rationale()
    doc_id = "flask.api.index#flask.Flask.register_blueprint"
    assert raw["documents"][doc_id]["member"] == "dom:web-request@1"
    raw["documents"][doc_id]["member"] = "dom:data-array@1"
    broken = tmp_path / "domains.rationale.yaml"
    broken.write_text(yaml.safe_dump(raw, sort_keys=True))
    scratch_config = tmp_path / "config.yaml"
    scratch_config.write_text((FIXTURE / "config.yaml").read_text(encoding="utf-8"))
    (tmp_path / "domains.yaml").write_text(
        taxonomy_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="does not match its pin"):
        project_domains.project(broken, scratch_config)


def test_projection_refuses_to_write_inside_a_work_tree(tmp_path, capsys):
    inside = ROOT / "benchmarks" / "fixture-devdocs" / "never.yaml"
    with pytest.raises(SystemExit, match="refusing to write"):
        project_domains.main(["--check", "--write", str(inside)])
    assert not inside.exists()
