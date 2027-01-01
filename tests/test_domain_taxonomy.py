"""Domain taxonomy: id codec and the closed-taxonomy loader (guaipeca#257, T1).

The accept/refuse table is the definition of the new gate, not a narrowing of an
old one: at the pin no code reads either deployment file at all (``plan`` §5.1,
premises §7), so every refusal below is new behaviour. Its provenance is the
design note §7.1's own examples, the grammar's branches and adversarial
mutations of both — a sample, not a census.
"""

from __future__ import annotations

import pytest
import yaml

from guaipeca.domains import (
    TAXONOMY_FILENAME,
    DomainConfigError,
    load_taxonomy,
    parse_domain_id,
)
from guaipeca.target_id import CodecRefusal


def write(tmp_path, text: str, name: str = TAXONOMY_FILENAME):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Accepted files — §7.1's example verbatim, a second version, a minimal file,
# a hyphen inside a segment and a four-level namespace.
# ---------------------------------------------------------------------------


ACCEPTED = {
    "note_7_1_example": """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
    description: Money, accounts and the system of record.
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:finance@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    "second_active_version": """
taxonomy_version: 2
domains:
  - id: dom:finance@2
    label: Finance
  - id: dom:unknown@2
    label: Unclassified
    reserved: true
""",
    "minimal_single_domain": """
taxonomy_version: 3
domains:
  - id: dom:ops@3
    label: Operations
  - id: dom:unknown@3
    label: Unclassified
    reserved: true
""",
    "hyphen_inside_segment": """
taxonomy_version: 1
domains:
  - id: dom:ops.procure-ment@1
    label: Procurement
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    "four_level_namespace": """
taxonomy_version: 1
domains:
  - id: dom:a.b.c.d@1
    label: Deep
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
}


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_the_table_accepts(tmp_path, name):
    taxonomy = load_taxonomy(write(tmp_path, ACCEPTED[name]))

    assert taxonomy.version >= 1
    assert taxonomy.unknown_id == f"dom:unknown@{taxonomy.version}"
    assert taxonomy.unknown_id in taxonomy.ids
    assert taxonomy.source_path == tmp_path / TAXONOMY_FILENAME


# ---------------------------------------------------------------------------
# Refused files — one per validation rule, the message naming the value.
# ---------------------------------------------------------------------------


REFUSED = {
    "grammar_not_a_domain_id": (
        """
taxonomy_version: 1
domains:
  - id: NOT-A-DOMAIN-ID
    label: Not a domain
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        "NOT-A-DOMAIN-ID",
    ),
    "version_suffix_mismatch": (
        """
taxonomy_version: 1
domains:
  - id: dom:finance@9
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        "dom:finance@9",
    ),
    "duplicate_id": (
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance@1
    label: Finance again
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        "dom:finance@1",
    ),
    "no_reserved_member": (
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
""",
        "dom:unknown@1",
    ),
    "two_reserved_members": (
        """
taxonomy_version: 1
domains:
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
  - id: dom:other@1
    label: Also unclassified
    reserved: true
""",
        "dom:other@1",
    ),
    "parent_absent_from_the_file": (
        """
taxonomy_version: 1
domains:
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:absent@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        "dom:absent@1",
    ),
    "uppercase_namespace": (
        """
taxonomy_version: 1
domains:
  - id: dom:Finance@1
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        "dom:Finance@1",
    ),
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_table_refuses_with_the_offending_id_in_the_message(tmp_path, name):
    text, offending = REFUSED[name]
    path = write(tmp_path, text)

    with pytest.raises(DomainConfigError, match=offending) as excinfo:
        load_taxonomy(path)

    assert str(path) in str(excinfo.value)
    assert excinfo.value.path == path


# ---------------------------------------------------------------------------
# R1/R2 — the shape rules the table does not need a file for.
# ---------------------------------------------------------------------------


def test_a_missing_version_is_refused(tmp_path):
    path = write(tmp_path, "domains:\n  - id: dom:unknown@1\n    label: U\n"
                            "    reserved: true\n")
    with pytest.raises(DomainConfigError, match="taxonomy_version"):
        load_taxonomy(path)


def test_a_boolean_version_is_not_a_version(tmp_path):
    path = write(
        tmp_path,
        "taxonomy_version: true\ndomains:\n  - id: dom:unknown@1\n"
        "    label: U\n    reserved: true\n",
    )
    with pytest.raises(DomainConfigError, match="taxonomy_version"):
        load_taxonomy(path)


def test_an_empty_domains_list_is_refused(tmp_path):
    path = write(tmp_path, "taxonomy_version: 1\ndomains: []\n")
    with pytest.raises(DomainConfigError, match="non-empty list"):
        load_taxonomy(path)


def test_an_entry_without_a_label_is_refused(tmp_path):
    path = write(
        tmp_path,
        "taxonomy_version: 1\ndomains:\n  - id: dom:unknown@1\n    reserved: true\n",
    )
    with pytest.raises(DomainConfigError, match="dom:unknown@1"):
        load_taxonomy(path)


def test_invalid_yaml_names_the_file(tmp_path):
    path = write(tmp_path, "taxonomy_version: [unbalanced\n")
    with pytest.raises(DomainConfigError) as excinfo:
        load_taxonomy(path)
    assert str(path) in str(excinfo.value)


def test_a_parent_must_be_a_dotted_ancestor(tmp_path):
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:ops.procurement@1
    label: Procurement
    parent: dom:finance@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    with pytest.raises(DomainConfigError, match="dotted ancestor"):
        load_taxonomy(path)


# ---------------------------------------------------------------------------
# R2a — a taxonomy entry carries the five keys the parser reads, and no other.
# The rule is stated once, in the module docstring of ``guaipeca.domains``.
# ---------------------------------------------------------------------------


def test_an_entry_with_a_misspelled_parent_key_is_refused(tmp_path):
    """The silent case: `parrent:` is accepted at the pin, parent becomes None."""
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parrent: dom:finance@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    with pytest.raises(
        DomainConfigError,
        match=(
            r"unknown key\(s\) parrent in the entry for "
            r"'dom:finance\.consolidation@1'"
        ),
    ):
        load_taxonomy(path)


def test_a_misspelled_label_key_is_refused_by_the_key_rule(tmp_path):
    """`lable:` is already refused at the pin, but by R2's shape message."""
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    lable: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    with pytest.raises(
        DomainConfigError,
        match=r"unknown key\(s\) lable in the entry for 'dom:finance@1'",
    ):
        load_taxonomy(path)


def test_an_entry_with_two_unknown_keys_names_both(tmp_path):
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parrent: dom:finance@1
    reservd: false
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    with pytest.raises(
        DomainConfigError,
        match=(
            r"unknown key\(s\) parrent, reservd in the entry for "
            r"'dom:finance\.consolidation@1'"
        ),
    ):
        load_taxonomy(path)


def test_a_non_string_key_is_named_rather_than_raising(tmp_path):
    """A mapping key need not be a string: YAML 1.1 reads `1:` as an int.

    ``", ".join`` raises ``TypeError`` on such a key, which is neither the
    documented refusal nor a ``DomainConfigError`` — and only that type is
    caught above the loader (guaipeca#263, P2-1). The refusal has to name the
    key it actually sees.
    """
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
    1: oops
""",
    )
    with pytest.raises(
        DomainConfigError,
        match=r"unknown key\(s\) 1 in the entry for 'dom:unknown@1'",
    ):
        load_taxonomy(path)


def test_an_entry_without_a_string_id_is_named_by_its_contents(tmp_path):
    """P3-1: `None` names no entry, so the whole mapping is rendered instead."""
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - label: Finance
    parrent: dom:finance@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    with pytest.raises(DomainConfigError) as caught:
        load_taxonomy(path)

    assert "unknown key(s) parrent" in caught.value.message
    assert "None" not in caught.value.message
    assert "'Finance'" in caught.value.message


def test_a_description_bearing_entry_is_accepted(tmp_path):
    """Pins the five-key set: `description` is admitted and still dropped.

    The product's own generator writes it, so a four-key allowlist would refuse
    the product's own run input. This test is green at the pin and after; it is
    not the discriminating AC1 case (the `parrent:` test is).
    """
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
    description: Money as a system of record.
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )
    taxonomy = load_taxonomy(path)
    finance = taxonomy.entries[0]
    assert finance.id == "dom:finance@1"
    assert finance.label == "Finance"
    assert finance.parent is None
    assert not hasattr(finance, "description")


# ---------------------------------------------------------------------------
# F2 — the grammar ends at the id, not before a trailing newline.
# ---------------------------------------------------------------------------


def test_a_block_scalar_id_with_a_trailing_newline_is_refused(tmp_path):
    """`$` accepts a final newline; a YAML block scalar would then store it.

    Refused at the taxonomy layer, naming the taxonomy file and the value: the
    misdiagnosis this prevents is the corpus's whole index run refusing while
    blaming the override file for naming the true id (adjudication F2).
    """
    path = write(
        tmp_path,
        """
taxonomy_version: 1
domains:
  - id: |
      dom:finance@1
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
    )

    with pytest.raises(DomainConfigError) as excinfo:
        load_taxonomy(path)

    assert excinfo.value.path == path
    assert str(path) in str(excinfo.value)
    assert "dom:finance@1" in str(excinfo.value)
    assert "dom:<namespace>@<version>" in str(excinfo.value)


# ---------------------------------------------------------------------------
# The id codec — a refusal is a value, not a traceback (target_id's convention).
# ---------------------------------------------------------------------------


def test_parse_accepts_the_grammar_and_exposes_namespace_and_version():
    parsed = parse_domain_id("dom:finance.consolidation@4")
    assert parsed.id == "dom:finance.consolidation@4"
    assert parsed.namespace == "finance.consolidation"
    assert parsed.version == 4


@pytest.mark.parametrize(
    "value",
    [
        "",
        "finance@1",
        "dom:@1",
        "dom:finance",
        "dom:finance@",
        "dom:finance@0",
        "dom:.finance@1",
        "dom:finance..consolidation@1",
        "dom:finance@1 ",
        "dom:finance@1\n",
        "dom:finance_x@1",
        "dom:Finance@1",
        "dom:finance@1@2",
        None,
        7,
    ],
)
def test_parse_refuses_and_returns_a_codec_refusal(value):
    parsed = parse_domain_id(value)
    assert isinstance(parsed, CodecRefusal)
    assert parsed.code == "invalid_argument"


def test_the_module_is_wired_not_aspirational(tmp_path):
    """The loader exists and the file it reads is named once (T1 gate)."""
    path = write(
        tmp_path,
        "taxonomy_version: 1\ndomains:\n  - id: dom:unknown@1\n    label: U\n"
        "    reserved: true\n",
    )
    taxonomy = load_taxonomy(path)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["taxonomy_version"] == (
        taxonomy.version
    )
