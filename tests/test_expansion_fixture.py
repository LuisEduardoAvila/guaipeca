"""The expansion fixture's structure and the resolvability of its evidence (#274).

What is pinned, and the break it catches:

* every entry states its original, alternate, ``corpus`` and evidence identity,
  and ``expect``/``kind``/``corpus`` are copied from ``golden.yaml`` verbatim --
  a fixture that drifted from the golden set it claims to sample.
* the declared grain is ``chunk`` and the header states the measured
  coarseness (8 files / 26 sections / 27 chunks) -- AC8's table missing or a
  grain quietly re-declared.
* every ``evidence:`` id exists in the corpus's chunk inventory at
  ``config.yaml``'s parameters, and every ``anchor.quote`` is a verbatim
  substring of that chunk -- an id that names no chunk, or a quote that does
  not support the id (the plan's worked example is a claim about text).
* the generated arm stays positionally aligned -- a hand-edited arm file.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from guaipeca.chunking import chunk_text
from guaipeca.converter import Converter

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "benchmarks" / "fixture" / "expansion.yaml"
ARM = ROOT / "benchmarks" / "fixture" / "expansion-alternates.yaml"
GOLDEN = ROOT / "benchmarks" / "fixture" / "golden.yaml"
CONFIG = ROOT / "benchmarks" / "fixture" / "config.yaml"
CORPUS = ROOT / "benchmarks" / "fixture" / "corpus"

REQUIRED = ("query", "corpus", "expect", "kind", "alternate", "evidence", "anchor")


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def chunk_params() -> dict:
    chunking = load(CONFIG)["chunking"]
    return {
        "max_size": chunking["max_size"],
        "overlap": chunking["overlap"],
        "table_aware": chunking["table_aware"],
        "split_on_headings": chunking["split_on_headings"],
    }


def inventory() -> dict[str, tuple[str, str]]:
    """``identity_id -> (source_path, chunk text)`` for the whole corpus.

    The source path is spelled the way the index spells it in this checkout
    (``benchmarks/fixture/corpus/<name>``), which is also how every fixture
    anchor spells it.
    """
    params = chunk_params()
    converter = Converter()
    found: dict[str, tuple[str, str]] = {}
    for path in sorted(CORPUS.iterdir()):
        source = f"benchmarks/fixture/corpus/{path.name}"
        if path.suffix.lower() == ".pdf":
            text = converter._convert_pdf_with_headings(str(path))
        elif path.suffix.lower() == ".md":
            text = path.read_text(encoding="utf-8")
        else:
            continue
        for chunk in chunk_text(text, source_path=source, **params):
            found[f"benchmark-docs:{chunk.id}"] = (source, chunk.text)
    return found


def test_grain_and_coarseness_are_stated():
    data = load(FIXTURE)
    assert data["evidence_grain"] == "chunk"
    header = FIXTURE.read_text(encoding="utf-8").split("\nevidence_grain: chunk\n")[0]
    assert "file    8" in header
    assert "section 26" in header
    assert "chunk   27" in header
    assert "Reason:" in header


def test_ten_entries_five_lexical_five_semantic():
    entries = load(FIXTURE)["queries"]
    assert len(entries) == 10
    kinds = [e["kind"] for e in entries]
    assert kinds.count("lexical") == 5
    assert kinds.count("semantic") == 5


def test_each_entry_states_what_ac2_requires():
    for i, entry in enumerate(load(FIXTURE)["queries"]):
        for field in REQUIRED:
            assert field in entry, f"entry {i}: missing {field}"
        assert entry["alternate"].strip()
        anchor = entry["anchor"]
        assert anchor["source_path"].startswith("benchmarks/fixture/corpus/")
        assert anchor["quote"].strip()
        assert re.fullmatch(r"[a-z0-9-]+:[0-9a-f]{16}", entry["evidence"])


def test_entries_are_the_golden_lexical_and_semantic_set():
    fixture = {e["query"]: e for e in load(FIXTURE)["queries"]}
    golden = {q["query"]: q for q in load(GOLDEN)["queries"]}
    expected = {
        q["query"] for q in golden.values() if q.get("kind") in ("lexical", "semantic")
    }
    assert set(fixture) == expected
    for query, entry in fixture.items():
        gold = golden[query]
        assert entry["expect"] == gold["expect"], query
        assert entry["kind"] == gold["kind"], query
        assert entry["corpus"] == gold["corpus"], query


def test_queries_and_alternates_are_unique():
    entries = load(FIXTURE)["queries"]
    assert len({e["query"] for e in entries}) == len(entries)
    assert len({e["alternate"] for e in entries}) == len(entries)


def test_every_evidence_id_resolves_and_every_quote_is_verbatim():
    chunks = inventory()
    assert len(chunks) == 27, "the corpus's chunk inventory changed"
    for i, entry in enumerate(load(FIXTURE)["queries"]):
        evidence = entry["evidence"]
        assert evidence in chunks, f"entry {i}: {evidence} names no chunk in the corpus"
        source, text = chunks[evidence]
        assert entry["anchor"]["source_path"] == source
        assert entry["anchor"]["quote"] in text, (
            f"entry {i}: anchor quote is not a substring of {evidence}"
        )


def test_generated_arm_is_positionally_aligned():
    fixture = load(FIXTURE)["queries"]
    arm = load(ARM)["queries"]
    assert len(arm) == len(fixture)
    for original, alternate in zip(fixture, arm):
        assert alternate["query"] == original["alternate"]
        assert alternate["expect"] == original["expect"]
        assert alternate["corpus"] == original["corpus"]
        assert alternate["kind"] == original["kind"]
