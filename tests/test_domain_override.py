"""Overrides, the §7.4 merge and the payload contract (guaipeca#257, T2).

The accept/refuse table is the definition of the new gate: at the pin no code
reads ``domains.override.yaml`` at all (``plan`` §5.1, premises §7), so every
refusal here is new behaviour. Provenance of the sample: the note's §7.4
example, the grammar's branches and adversarial mutations of both — a sample,
not a census.

The 8-entry ceiling is the one rule whose direction matters: authored input over
it is **refused** (`load_overrides`), inferred input over it is **dropped**
(`merge_assignments`). Two tests state the opposite outcomes.
"""

from __future__ import annotations

import pytest

from guaipeca import domains
from guaipeca.domains import (
    OVERRIDE_FILENAME,
    DomainConfigError,
    chunk_view,
    load_overrides,
    load_taxonomy,
    merge_assignments,
    validate_payload,
)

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


@pytest.fixture
def taxonomy(tmp_path):
    path = tmp_path / domains.TAXONOMY_FILENAME
    path.write_text(TAXONOMY, encoding="utf-8")
    return load_taxonomy(path)


def write(tmp_path, text: str):
    path = tmp_path / OVERRIDE_FILENAME
    path.write_text(text, encoding="utf-8")
    return path


def entry(domain_id: str, **extra) -> dict:
    base = {
        "id": domain_id,
        "provenance": "authored",
        "confidence": None,
        "taxonomy_version": 1,
        "assigned_at_unix": 1797632100,
    }
    base.update(extra)
    return base


def inferred(domain_id: str, confidence: float) -> dict:
    return entry(
        domain_id,
        provenance="inferred",
        confidence=confidence,
        method="text-classifier-v0",
    )


# ---------------------------------------------------------------------------
# Accepted override files (§7.4's base cases)
# ---------------------------------------------------------------------------


ACCEPTED = {
    "one_document_one_id": (
        """
taxonomy_version: 1
documents:
  "/data/epm/report.md":
    domains: ["dom:finance.consolidation@1"]
""",
        ["dom:finance.consolidation@1"],
    ),
    "one_document_two_ids": (
        """
taxonomy_version: 1
documents:
  "/data/epm/vendor-notes.md":
    domains: ["dom:finance@1", "dom:ops.procurement@1"]
""",
        ["dom:finance@1", "dom:ops.procurement@1"],
    ),
    "an_empty_list_is_a_claim": (
        """
taxonomy_version: 1
documents:
  "/data/epm/none.md":
    domains: []
""",
        [],
    ),
    "clear_inferred_is_legal": (
        """
taxonomy_version: 1
documents:
  "/data/epm/notes.md":
    domains: ["dom:finance@1"]
    clear_inferred: true
""",
        ["dom:finance@1"],
    ),
}


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_the_table_accepts(tmp_path, taxonomy, name):
    text, expected = ACCEPTED[name]
    overrides = load_overrides(write(tmp_path, text), taxonomy)

    assert overrides.version == taxonomy.version
    (authored,) = overrides.documents.values()
    assert authored["domains"] == expected


def test_an_absent_file_is_not_this_parser_s_job(tmp_path, taxonomy):
    """``load_assigner`` decides that an override file may be absent, not this."""
    with pytest.raises(DomainConfigError) as excinfo:
        load_overrides(tmp_path / "absent.yaml", taxonomy)
    assert "cannot read the overrides" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Refused override files — one test per rule O1–O6.
# ---------------------------------------------------------------------------


def test_o1_the_file_version_must_match_the_active_taxonomy(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 2\ndocuments:\n  "/x/a.md":\n'
        '    domains: ["dom:finance@2"]\n',
    )
    with pytest.raises(DomainConfigError, match="does not match the active taxonomy"):
        load_overrides(path, taxonomy)


def test_o2_a_document_path_must_be_a_non_empty_string(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "":\n    domains: []\n',
    )
    with pytest.raises(DomainConfigError, match="non-empty string"):
        load_overrides(path, taxonomy)


def test_o3_domains_must_be_a_list_not_a_string(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: "dom:finance@1"\n',
    )
    with pytest.raises(DomainConfigError, match="/x/a.md"):
        load_overrides(path, taxonomy)


def test_o4_an_id_outside_the_closed_taxonomy_is_refused(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: ["dom:nope"]\n',
    )
    with pytest.raises(DomainConfigError, match="dom:nope"):
        load_overrides(path, taxonomy)


def test_o4_the_reserved_unknown_is_never_an_authored_claim(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: ["dom:unknown@1"]\n',
    )
    with pytest.raises(DomainConfigError, match="dom:unknown@1"):
        load_overrides(path, taxonomy)


def test_o5_a_duplicate_id_in_one_document_is_refused(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: ["dom:finance@1", "dom:finance@1"]\n',
    )
    with pytest.raises(DomainConfigError, match="duplicate domain id"):
        load_overrides(path, taxonomy)


def _nine_id_taxonomy(tmp_path):
    """A taxonomy with nine members, so the ceiling is the only rule in play."""
    text = ["taxonomy_version: 1", "domains:"]
    for number in range(9):
        text.append(f"  - id: dom:d{number}@1")
        text.append(f"    label: D{number}")
    text.append("  - id: dom:unknown@1")
    text.append("    label: Unclassified")
    text.append("    reserved: true")
    path = tmp_path / domains.TAXONOMY_FILENAME
    path.write_text("\n".join(text) + "\n", encoding="utf-8")
    return load_taxonomy(path)


def test_o5_nine_authored_ids_are_refused_not_truncated(tmp_path):
    """Authored input over the ceiling is a refusal, never a silent 8-cut."""
    taxonomy = _nine_id_taxonomy(tmp_path)
    nine = ", ".join(f'"dom:d{number}@1"' for number in range(9))
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        f"    domains: [{nine}]\n",
    )
    with pytest.raises(DomainConfigError, match="8-entry ceiling"):
        load_overrides(path, taxonomy)


def test_o6_clear_inferred_must_be_a_boolean(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: []\n    clear_inferred: "yes"\n',
    )
    with pytest.raises(DomainConfigError, match="clear_inferred"):
        load_overrides(path, taxonomy)


def test_o6_an_unknown_key_inside_an_entry_is_refused(tmp_path, taxonomy):
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        '    domains: []\n    clear_infered: true\n',
    )
    with pytest.raises(DomainConfigError, match="clear_infered"):
        load_overrides(path, taxonomy)


def test_o6_a_non_string_key_is_named_rather_than_raising(tmp_path, taxonomy):
    """`1:` is an int key to PyYAML; O6 must name it, not raise from the join."""
    path = write(
        tmp_path,
        'taxonomy_version: 1\ndocuments:\n  "/x/a.md":\n'
        "    domains: []\n    1: oops\n",
    )
    with pytest.raises(
        DomainConfigError, match=r"unknown key\(s\) 1 in the entry for '/x/a.md'"
    ):
        load_overrides(path, taxonomy)


def test_the_same_nine_entries_arriving_as_inferred_are_dropped_to_eight():
    """The opposite outcome to the refused authored file, on one line: a cap
    that drops inferred candidates and never an authored claim."""
    candidates = [
        inferred(f"dom:d{number}@1", 0.9 - number / 100) for number in range(9)
    ]
    merged = merge_assignments([], candidates)

    assert len(merged) == 8
    assert merged[-1]["id"] == "dom:d7@1"


# ---------------------------------------------------------------------------
# The merge — every §7.4 sentence as its own assertion.
# ---------------------------------------------------------------------------


def test_the_merge_puts_authored_first_in_file_order():
    merged = merge_assignments(
        [entry("dom:b@1"), entry("dom:a@1")],
        [inferred("dom:z@1", 0.99)],
    )
    assert [e["id"] for e in merged] == ["dom:b@1", "dom:a@1", "dom:z@1"]


def test_the_merge_drops_an_inferred_duplicate_of_an_authored_id():
    merged = merge_assignments(
        [entry("dom:finance@1")], [inferred("dom:finance@1", 0.99)]
    )
    assert [e["id"] for e in merged] == ["dom:finance@1"]
    assert merged[0]["provenance"] == "authored"


def test_the_merge_orders_inferred_by_descending_confidence():
    merged = merge_assignments(
        [],
        [
            inferred("dom:low@1", 0.2),
            inferred("dom:high@1", 0.9),
            inferred("dom:mid@1", 0.5),
        ],
    )
    assert [e["id"] for e in merged] == ["dom:high@1", "dom:mid@1", "dom:low@1"]


def test_the_merge_cap_drops_inferred_and_never_pushes_authored_out():
    authored = [entry("dom:a1@1"), entry("dom:a2@1")]
    merged = merge_assignments(
        authored, [inferred(f"dom:i{n}@1", 0.5) for n in range(9)]
    )

    assert len(merged) == 8
    assert [e["id"] for e in merged[:2]] == ["dom:a1@1", "dom:a2@1"]
    assert all(e["provenance"] == "inferred" for e in merged[2:])


def test_retained_inferred_entries_keep_provenance_and_confidence():
    merged = merge_assignments([entry("dom:a@1")], [inferred("dom:i@1", 0.72)])
    retained = merged[1]

    assert retained["provenance"] == "inferred"
    assert retained["confidence"] == 0.72
    assert retained["method"] == "text-classifier-v0"


def test_equal_confidence_breaks_by_domain_id_ascending():
    """D6: a deterministic tie-break, so a stored order cannot drift."""
    merged = merge_assignments(
        [],
        [
            inferred("dom:ops@1", 0.4),
            inferred("dom:finance@1", 0.4),
            inferred("dom:legal@1", 0.4),
        ],
    )
    assert [e["id"] for e in merged] == [
        "dom:finance@1", "dom:legal@1", "dom:ops@1"
    ]


def test_an_empty_authored_list_merges_to_an_empty_list():
    """§7.2: an empty stored list is a real value — the author's claim."""
    assert merge_assignments([], []) == []


# ---------------------------------------------------------------------------
# validate_payload — §7.2/§7.3 as predicates, one code per broken rule.
# ---------------------------------------------------------------------------


def test_validate_payload_accepts_the_merged_list():
    merged = merge_assignments(
        [entry("dom:finance@1")], [inferred("dom:ops@1", 0.5)]
    )
    assert validate_payload(merged) == []


def test_validate_payload_refuses_ordering():
    entries = [inferred("dom:i@1", 0.9), entry("dom:a@1")]
    assert domains.ORDERING in validate_payload(entries)


def test_validate_payload_refuses_a_duplicate_id():
    entries = [entry("dom:finance@1"), entry("dom:finance@1")]
    assert domains.DUPLICATE_ID in validate_payload(entries)


def test_validate_payload_refuses_nine_entries():
    entries = [entry(f"dom:d{n}@1") for n in range(9)]
    assert domains.TOO_MANY_ENTRIES in validate_payload(entries)


def test_validate_payload_refuses_confidence_on_an_authored_entry():
    entries = [entry("dom:finance@1", confidence=0.5)]
    assert domains.CONFIDENCE_REQUIRES_INFERRED in validate_payload(entries)


def test_validate_payload_refuses_method_on_a_non_inferred_entry():
    entries = [entry("dom:finance@1", method="text-classifier-v0")]
    assert domains.METHOD_FORBIDDEN in validate_payload(entries)


def test_validate_payload_refuses_an_inferred_entry_without_a_method():
    entries = [
        entry(
            "dom:ops@1",
            provenance="inferred",
            confidence=0.5,
            method=None,
        )
    ]
    assert domains.METHOD_REQUIRED in validate_payload(entries)


def test_validate_payload_refuses_an_inferred_entry_without_a_confidence():
    entries = [
        entry("dom:ops@1", provenance="inferred", confidence=None,
              method="text-classifier-v0")
    ]
    assert domains.CONFIDENCE_REQUIRES_INFERRED in validate_payload(entries)


def test_validate_payload_refuses_a_non_numeric_confidence_instead_of_raising():
    """I1: the validator reports the malformed value it exists to describe."""
    entries = [
        entry("dom:ops@1", provenance="inferred", confidence="high",
              method="text-classifier-v0")
    ]
    assert domains.CONFIDENCE_INVALID in validate_payload(entries)


def test_validate_payload_refuses_a_boolean_confidence():
    entries = [
        entry("dom:ops@1", provenance="inferred", confidence=True,
              method="text-classifier-v0")
    ]
    assert domains.CONFIDENCE_INVALID in validate_payload(entries)


# ---------------------------------------------------------------------------
# chunk_view — §7.6's inheritance, as the chunk carries it.
# ---------------------------------------------------------------------------


def test_chunk_view_inherits_without_confidence_or_method():
    document = [entry("dom:finance@1"), inferred("dom:ops@1", 0.7)]
    view = chunk_view(document)

    assert [e["id"] for e in view] == ["dom:finance@1", "dom:ops@1"]
    for original, inherited_entry in zip(document, view):
        assert inherited_entry["provenance"] == "inherited"
        assert inherited_entry["confidence"] is None
        assert "method" not in inherited_entry
        assert inherited_entry["taxonomy_version"] == original["taxonomy_version"]
        assert inherited_entry["assigned_at_unix"] == original["assigned_at_unix"]
