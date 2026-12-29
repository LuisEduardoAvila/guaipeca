"""The expansion comparison's arithmetic, refusals and prohibitions (#274, T4).

Each test is built to fail when one of the plan's "wrong but plausible"
shapes is implemented:

1. micro vs macro -- a 1/1 and a 0/10 entry give 0.0909 micro, 0.5 macro;
2. ``[x, x, y]`` appended -- sets are erased before the walk, so ``dupe_app``
   is identically 0 unless first-occurrence-wins runs over the list;
3. a file-grain join hides two new chunks of one already-returned file;
4. a record whose result list was re-sorted is a pipeline defect (exit 3),
   and no metric is printed;
5. ``schema_version`` 1.3 is refused with the flag to re-run with;
6. a grain mismatch is refused, never re-composed;
7. the three lint gates, both length-band directions, and a pass;
8. the tokenizer pin -- an upgrade that moves the stoplist reddens here;
9. the module imports no ``guaipeca``/``faiss`` and reads no budget field;
10. provenance is one object per appended row, ``trigger_result`` null.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import compare_expansion as cmp

BASE = "benchmark-docs"
CORPUS = "benchmarks/fixture/corpus"


def row(rank: int, ident: str, path: str, grain: str = "chunk") -> dict:
    return {
        "rank": rank,
        "identity_id": f"{BASE}:{ident}",
        "grain": grain,
        "source_path": f"{CORPUS}/{path}",
        "section_id": "s",
        "chunk_id": f"{BASE}:{ident}",
    }


def entry(query: str, alternate: str, expect: list[str], num: int = 1) -> dict:
    return {
        "query": query,
        "corpus": BASE,
        "expect": expect,
        "kind": "lexical",
        "alternate": alternate,
        "evidence": f"{BASE}:{num:016x}",
        "anchor": {"source_path": f"{CORPUS}/x.md", "quote": "x"},
    }


def first_match(rows: list[dict], expect: list[str]) -> int | None:
    needles = [e.lower() for e in expect]
    for position, item in enumerate(rows, start=1):
        path = item["source_path"].lower()
        if any(n in path for n in needles):
            return position
    return None


def record(entries: list[dict], rows: list[list[dict]], *, arm: str = "A0",
           schema: str = "1.4", mode: str = "dense", chunks: int = 27) -> dict:
    per_query = []
    for item, item_rows in zip(entries, rows):
        key = "query" if arm == "A0" else "alternate"
        per_query.append({
            "query": item[key],
            "expect": item["expect"],
            "notes": "",
            "kind": item["kind"],
            "rank": first_match(item_rows, item["expect"]),
            "results": item_rows,
        })
    return {
        "schema_version": schema,
        "corpora": [{"name": BASE, "chunks": chunks, "vectors": chunks}],
        "reports": [{"mode": mode, "cutoffs": [10], "max_k": 10, "per_query": per_query}],
    }


def write_fixture(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "fixture.yaml"
    path.write_text(
        yaml.safe_dump({"evidence_grain": "chunk", "queries": entries}, sort_keys=False),
        encoding="utf-8",
    )
    return path


def write_records(tmp_path: Path, a0: dict, a1: dict) -> tuple[Path, Path]:
    p0, p1 = tmp_path / "a0.json", tmp_path / "a1.json"
    p0.write_text(json.dumps(a0), encoding="utf-8")
    p1.write_text(json.dumps(a1), encoding="utf-8")
    return p0, p1


def run(tmp_path: Path, entries: list[dict], a0: dict, a1: dict, *extra: str):
    fixture = write_fixture(tmp_path, entries)
    p0, p1 = write_records(tmp_path, a0, a1)
    out = tmp_path / "report.json"
    code = cmp.main(
        ["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1), "--json", str(out), *extra]
    )
    payload = json.loads(out.read_text()) if out.exists() else None
    return code, payload


# ---------------------------------------------------------------------------
# 1-3: the arithmetic
# ---------------------------------------------------------------------------


def test_micro_is_the_headline_and_macro_is_reported_beside_it(tmp_path, capsys):
    entries = [
        entry("alpha beta gamma delta", "omega sigma tau", ["a.md"]),
        entry("epsilon zeta eta theta", "iota kappa lambda", ["c.md"], num=2),
    ]
    ten = [row(i, f"c{i:03d}", "c.md") for i in range(1, 11)]
    a0 = record(entries, [[row(1, "aaaa", "a.md")], ten])
    a1 = record(entries, [[row(1, "bbbb", "b.md")], ten], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    agg = payload["aggregates"]
    assert agg["total_r1"] == 11
    assert agg["new"] == 1
    assert agg["micro_yield"] == pytest.approx(1 / 11)
    assert agg["macro_yield"] == pytest.approx(0.5)
    out = capsys.readouterr().out
    assert "micro yield: 1/11" in out
    assert "macro yield" in out


def test_first_occurrence_wins_over_the_appended_list(tmp_path):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["z.md"])]
    a0 = record(entries, [[row(1, "aaaa", "z.md")]])
    a1 = record(
        entries,
        [[row(1, "xxxx", "x.md"), row(2, "xxxx", "x.md"), row(3, "yyyy", "y.md")]],
        arm="A1",
    )
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    item = payload["entries"][0]
    assert (item["new"], item["dupe_orig"], item["dupe_app"]) == (2, 0, 1)
    assert item["new"] + item["dupe_orig"] + item["dupe_app"] == item["r1"]
    assert item["new_ids"] == [f"{BASE}:xxxx", f"{BASE}:yyyy"]
    assert item["dupe_app_ids"] == [f"{BASE}:xxxx"]


def test_two_chunks_of_one_file_are_new_at_chunk_grain_and_old_at_file_grain(tmp_path):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["f.md"])]
    a0 = record(entries, [[row(1, "f111", "f.md")]])
    a1 = record(
        entries, [[row(1, "f222", "f.md"), row(2, "f333", "f.md")]], arm="A1"
    )
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    item = payload["entries"][0]
    assert item["new"] == 2
    assert item["file_new"] == 0
    assert item["file_yield"] == 0.0


# ---------------------------------------------------------------------------
# 4-6: refusals and defects
# ---------------------------------------------------------------------------


def test_a_re_sorted_result_list_is_a_defect_with_no_metric(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["g.md"])]
    a0 = record(entries, [[row(1, "g111", "g.md"), row(2, "h111", "h.md")]])
    a1 = record(
        entries,
        [[row(1, "g222", "g.md"), row(3, "j222", "j.md"), row(2, "i222", "i.md")]],
        arm="A1",
    )
    code, _ = run(tmp_path, entries, a0, a1)
    captured = capsys.readouterr()
    assert code == 3
    assert "defect" in captured.err.lower()
    assert "micro yield" not in captured.out
    assert "| entry |" not in captured.out


def test_schema_1_3_is_refused_with_the_flag_to_use(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    rows = [[row(1, "aaaa", "a.md")]]
    a0 = record(entries, rows, schema="1.3")
    a1 = record(entries, rows, arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 2
    assert payload is None
    assert "--record-results" in capsys.readouterr().err


def test_grain_mismatch_is_refused(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    a1 = record(entries, [[row(1, "bbbb", "a.md", grain="file")]], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 2
    assert payload is None
    assert "grain" in capsys.readouterr().err


def test_index_build_mismatch_is_refused(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    rows = [[row(1, "aaaa", "a.md")]]
    a0 = record(entries, rows, chunks=27)
    a1 = record(entries, rows, arm="A1", chunks=26)
    code, _ = run(tmp_path, entries, a0, a1)
    assert code == 2
    assert "different index builds" in capsys.readouterr().err


def test_truncated_row_list_is_refused(tmp_path):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    rows = [[row(1, "aaaa", "a.md"), row(3, "cccc", "c.md")]]
    a0 = record(entries, rows)
    a1 = record(entries, [[row(1, "bbbb", "b.md")]], arm="A1")
    code, _ = run(tmp_path, entries, a0, a1)
    assert code == 2


# ---------------------------------------------------------------------------
# 7-8: the lint gates and the tokenizer pin
# ---------------------------------------------------------------------------


def lint_code(tmp_path: Path, entries: list[dict]) -> int:
    return cmp.main(["--fixture", str(write_fixture(tmp_path, entries)), "--lint"])


def test_lint_passes_a_disjoint_alternate(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    assert lint_code(tmp_path, entries) == 0
    assert "1 of 1 entries pass" in capsys.readouterr().out


def test_lint_gate_1_names_the_shared_token(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega alpha tau", ["a.md"])]
    assert lint_code(tmp_path, entries) == 1
    out = capsys.readouterr().out
    assert "gate 1" in out
    assert "'alpha'" in out


def test_lint_gate_2_names_the_corpus_token(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega troubleshooting tau", ["a.md"])]
    assert lint_code(tmp_path, entries) == 1
    out = capsys.readouterr().out
    assert "gate 2" in out
    assert "'troubleshooting'" in out


def test_lint_gate_3_rejects_too_long(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau upsilon phi chi psi", ["a.md"])]
    assert lint_code(tmp_path, entries) == 1
    assert "gate 3 length" in capsys.readouterr().out


def test_lint_gate_3_rejects_two_tokens(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega tau", ["a.md"])]
    assert lint_code(tmp_path, entries) == 1
    assert "below the floor" in capsys.readouterr().out


def test_tokenizer_is_the_retrieval_paths_own_call():
    """Pinned because pyproject allows any bm25s>=0.2.0 (T4 item 8)."""
    assert cmp.tokens("how long are old versions kept") == {
        "how", "long", "old", "versions", "kept",
    }
    assert cmp.tokens("the a an is are was of to in for") == set()
    # no stemming, and a hyphenated token splits
    assert cmp.tokens("installer installing 30-day") == {
        "installer", "installing", "30", "day",
    }


def test_lint_computes_no_metric_on_failure(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega alpha tau", ["a.md"])]
    assert lint_code(tmp_path, entries) == 1
    out = capsys.readouterr().out
    assert "micro yield" not in out
    assert "| entry |" not in out


# ---------------------------------------------------------------------------
# 9-10: prohibitions and provenance
# ---------------------------------------------------------------------------


def test_module_imports_nothing_from_the_retrieval_path():
    source = Path(cmp.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not [name for name in imported if name.split(".")[0] == "guaipeca"]
    assert "eval_retrieval" not in imported
    code = _without_docstrings(tree)
    for forbidden in ("benchmark-data", "budget_hit", "delivered_chars",
                      "chars_to_expected", "recall@budget"):
        assert forbidden not in code


def _without_docstrings(tree: ast.AST) -> str:
    """The module's code with every docstring removed, so the docstring's own
    statement of the prohibitions does not satisfy the prohibition check."""
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            node.body = body[1:]
    return ast.unparse(tree)


def test_importing_the_module_leaves_faiss_and_guaipeca_out():
    code = (
        "import sys; sys.path.insert(0, 'tools'); import compare_expansion; "
        "assert 'faiss' not in sys.modules, 'faiss imported'; "
        "assert 'guaipeca' not in sys.modules, 'guaipeca imported'; "
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


def test_provenance_is_one_object_per_appended_row(tmp_path):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["z.md"])]
    a0 = record(entries, [[row(1, "aaaa", "z.md")]])
    a1 = record(
        entries,
        [[row(1, "xxxx", "x.md"), row(2, "xxxx", "x.md"), row(3, "yyyy", "y.md")]],
        arm="A1",
    )
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    objects = payload["provenance"]
    assert len(objects) == 2
    assert [o["identity_id"] for o in objects] == [f"{BASE}:xxxx", f"{BASE}:yyyy"]
    assert [o["rank_in_A1"] for o in objects] == [1, 3]
    for item in objects:
        assert item["source_arm"] == "A1"
        assert item["trigger_result"] is None
        assert item["entry_index"] == 0
        assert item["alternate_query"] == "omega sigma tau"


def test_hit_at_1_is_equal_and_reported(tmp_path):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    a1 = record(entries, [[row(1, "bbbb", "b.md")]], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    item = payload["entries"][0]
    assert item["hit_at_1_a0"] == item["hit_at_1_concat"] == 1


# ---------------------------------------------------------------------------
# 11-16: the structural identity guard (P8) and the AC4 hit@1 branch
# ---------------------------------------------------------------------------


def stripped(rows: list[dict]) -> list[dict]:
    """The same rows with the corpus prefix removed from ``identity_id``.

    ``chunk_id`` keeps its prefix, so the row is a record some tool re-derived
    an identity for -- the shape-5 defect. Every A0 id then looks new.
    """
    out = []
    for item in rows:
        item = dict(item)
        item["identity_id"] = str(item["identity_id"]).split(":", 1)[-1]
        out.append(item)
    return out


def test_prefix_stripped_identity_is_refused_and_the_composed_one_passes(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    good = record(entries, [[row(1, "aaaa", "b.md")]], arm="A1")
    bad = record(entries, [stripped([row(1, "aaaa", "b.md")])], arm="A1")

    code, payload = run(tmp_path, entries, a0, bad)
    assert code == 2
    assert payload is None
    assert "identity" in capsys.readouterr().err

    code, payload = run(tmp_path, entries, a0, good)
    assert code == 0
    # The composed id is a duplicate of A0's, so nothing is appended.
    assert payload["entries"][0]["yield"] == 0.0
    assert payload["entries"][0]["dupe_orig"] == 1


def test_a_doubled_corpus_prefix_composes_to_one_and_is_accepted(tmp_path):
    """``evidence_identity`` Rule 1 normalises a doubled prefix; refusing it
    would refuse a record the composer itself produces."""
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    doubled = row(1, "aaaa", "b.md")
    doubled["chunk_id"] = f"{BASE}:{BASE}:aaaa"
    a1 = record(entries, [[doubled]], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    assert payload["entries"][0]["dupe_orig"] == 1
    assert payload["entries"][0]["yield"] == 0.0


def test_evidence_rank_is_the_passage_rank_not_the_file_rank(tmp_path):
    """Shape 7: ``per_query[i].rank`` is the *file's* first hit. The evidence
    passage sits at row rank 2 while the file matched at rank 1."""
    passage = f"{2:016x}"
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"], num=2)]
    a0 = record(entries, [[row(1, "f000", "a.md"), row(2, passage, "b.md")]])
    a1 = record(entries, [[row(1, "e000", "c.md")]], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    item = payload["entries"][0]
    assert item["evidence_rank_a0"] == 2
    assert item["evidence_rank_a1"] is None


def test_hit_at_1_concat_does_not_read_a1s_own_rank(tmp_path):
    """Shape 9: A1's own rank is 1, but the concatenation never gains that row
    (it duplicates an A0 identity), so the concat hit@1 is 0."""
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "x.md")]])
    a1 = record(entries, [[row(1, "aaaa", "a.md")]], arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    item = payload["entries"][0]
    assert item["hit_at_1_a0"] == 0
    assert item["hit_at_1_concat"] == 0


def test_hit_at_1_defect_branch_fires_when_the_concat_disagrees_with_a0():
    """AC4's ``hit0 != hit_concat`` branch, reached directly.

    ``concatenated = rows0 + new`` makes ``rows0`` a prefix of the concat, so a
    correct construction can never disagree with A0's own rank; the branch
    guards a *code construction* error (e.g. an inconsistent record). Calling
    ``compare_entry`` with a recorded rank its own rows contradict reaches it.
    """
    item = entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])
    item["_index"] = 0
    pq0 = {
        "query": item["query"],
        "expect": item["expect"],
        "rank": 2,
        "results": [row(1, "aaaa", "a.md"), row(2, "bbbb", "b.md")],
    }
    pq1 = {
        "query": item["alternate"],
        "expect": item["expect"],
        "rank": None,
        "results": [row(1, "cccc", "c.md")],
    }
    with pytest.raises(cmp.Defect) as caught:
        cmp.compare_entry(item, pq0, pq1)
    assert "hit@1" in str(caught.value)


def test_evidence_new_reads_new_not_r0_or_r1(tmp_path, monkeypatch):
    """``evidence_new`` is 1 iff the evidence is in ``new``, never in ``R0``/``R1``.

    Reading ``in R1`` or ``in R0`` gives 9 of 10 on the shipped fixture, which
    flips the conclusion from outcome 2 to outcome 3. Two entries: entry 0's
    evidence is in ``R0`` (rank 1) and so cannot be ``new``; entry 1's is in
    ``R1`` only at a rank past ``R0``'s rows, so it is ``new``.
    """
    old = f"{1:016x}"
    fresh = f"{2:016x}"
    entries = [
        entry("alpha beta gamma delta", "omega sigma tau", ["a.md"], num=1),
        entry("epsilon zeta eta theta", "iota kappa lambda", ["c.md"], num=2),
    ]
    a0 = record(entries, [[row(1, old, "a.md")], [row(1, "c000", "c.md")]])
    a1 = record(
        entries,
        [[row(1, "b000", "b.md"), row(2, old, "a.md")], [row(1, fresh, "d.md")]],
        arm="A1",
    )
    code, payload = run(tmp_path, entries, a0, a1)
    assert code == 0
    first, second = payload["entries"]
    assert first["evidence_rank_a0"] == 1 and first["evidence_rank_a1"] == 2
    assert second["evidence_rank_a0"] is None and second["evidence_rank_a1"] == 1
    assert (first["evidence_new"], second["evidence_new"]) == (0, 1)
    assert payload["aggregates"]["evidence_new"] == [1]

    # The two plausible wrong definitions red here, not only the correct one.
    def in_r0(evidence, _new_ids, _entry=None):
        return 1 if evidence in _entry["r0_ids"] else 0

    def in_r1(evidence, _new_ids, _entry=None):
        return 1 if evidence in _entry["r1_ids"] else 0

    # in_r0 reads [1, 0]; in_r1 reads [1, 1] -- on the shipped fixture both
    # read 9 of 10 rather than 0 of 10, which is the flip this test stops.
    expected = {in_r0: [1, 0], in_r1: [1, 1]}
    for wrong in (in_r0, in_r1):
        monkeypatch.setattr(cmp, "compare_entry", _make_wrong(cmp, wrong))
        _, wrong_payload = run(tmp_path, entries, a0, a1)
        values = [e["evidence_new"] for e in wrong_payload["entries"]]
        assert values == expected[wrong], f"{wrong.__name__} read {values}"
        assert values != [0, 1], f"{wrong.__name__} is indistinguishable from the correct value"
        monkeypatch.undo()


def _make_wrong(cmp_module, definition):
    """A ``compare_entry`` that computes ``evidence_new`` by *definition*."""
    original = cmp_module.compare_entry

    def wrapped(item, pq0, pq1):
        result = original(item, pq0, pq1)
        result["evidence_new"] = definition(
            str(item["evidence"]), result["new_ids"], result
        )
        return result

    return wrapped


def test_empty_corpora_cannot_skip_the_identity_guard(tmp_path, capsys):
    """P8 is not reachable through ``corpora: []``.

    An empty corpora list used to skip ``check_identities`` while P4 compared
    the two empty lists to each other, so a prefix-stripped A1 record read
    ``micro yield 1.000`` at exit 0. The fixture names its corpora, so a record
    declaring none is refused before the walk.
    """
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    a1 = record(entries, [stripped([row(1, "bbbb", "b.md")])], arm="A1")
    a0["corpora"] = []
    a1["corpora"] = []

    code, payload = run(tmp_path, entries, a0, a1)
    captured = capsys.readouterr()
    assert code == 2
    assert payload is None
    assert "declares no corpora" in captured.err
    assert "micro yield" not in captured.out
    assert "1.000" not in captured.out


def test_record_corpora_must_match_the_fixture(tmp_path, capsys):
    """P4 composes identities against the fixture's declared corpora, so a
    record that names a different corpus is refused rather than compared."""
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    rows = [[row(1, "aaaa", "a.md")]]
    a0 = record(entries, rows)
    a1 = record(entries, rows, arm="A1")
    a1["corpora"] = [{"name": "other-docs", "chunks": 27, "vectors": 27}]
    code, _ = run(tmp_path, entries, a0, a1)
    assert code == 2
    err = capsys.readouterr().err
    assert "different corpora" in err


def test_corpus_tokens_read_pdf_headings_and_keep_heading_text_whole():
    """Gate 2's vocabulary reads PDF headings and does not split heading text.

    The PDF's converted text has no ATX lines (its headings are
    ``Chapter N · Title``), so it contributed only ``long``/``pdf`` before the
    PDF reader was added. Heading text enters the vocabulary whole: the
    ``DisableLegacyMode`` heading contributes ``disablelegacymode``, and
    ``legacy``/``mode`` are absent -- they are corpus prose, which gate 2 does
    not read. ``disable`` is present from ``faq.md``'s heading, not from a
    compound split of the identifier.
    """
    fixture = cmp.load_fixture(ROOT / "benchmarks/fixture/expansion.yaml")
    vocabulary = cmp.corpus_tokens(fixture)
    for token in ("chapter", "installation", "configuration", "indexing",
                  "monitoring", "maintenance", "troubleshooting", "reference"):
        assert token in vocabulary, f"PDF heading token {token!r} missing"
    assert "disablelegacymode" in vocabulary
    assert "legacy" not in vocabulary and "mode" not in vocabulary
    assert "disable" in vocabulary
    # No stemmer is added: the tokenizer stays the retrieval path's own call.
    assert "installation" in vocabulary and "installing" not in vocabulary


def test_check_gates_the_report_against_a_fresh_run(tmp_path, capsys):
    """The report's table and aggregates are hand-copied; ``--check`` reds."""
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    a0 = record(entries, [[row(1, "aaaa", "a.md")]])
    a1 = record(entries, [[row(1, "bbbb", "b.md")]], arm="A1")
    fixture = write_fixture(tmp_path, entries)
    p0, p1 = write_records(tmp_path, a0, a1)
    report = tmp_path / "report.md"
    assert cmp.main(["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1),
                     "--md", str(report)]) == 0
    capsys.readouterr()

    code = cmp.main(["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1),
                     "--check", str(report)])
    assert code == 0
    assert "match a fresh run" in capsys.readouterr().out

    original = report.read_text()
    table_row = next(line for line in original.splitlines() if line.startswith("| 00 |"))
    cells = table_row.split(" | ")
    assert cells[7] == "1", table_row  # the "new" column
    cells[7] = "2"
    drifted_table = " | ".join(cells)
    assert drifted_table != table_row
    table_drifted = original.replace(table_row, drifted_table)
    report.write_text(table_drifted, encoding="utf-8")
    assert cmp.main(["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1),
                     "--check", str(report)]) == 1
    assert "per-entry table drifts" in capsys.readouterr().err

    # And the aggregate block is gated separately.
    aggregate = next(line for line in original.splitlines() if line.startswith("micro yield"))
    drifted_aggregate = aggregate.replace("micro yield: 1/1", "micro yield: 1/2", 1)
    assert drifted_aggregate != aggregate
    report.write_text(original.replace(aggregate, drifted_aggregate), encoding="utf-8")
    assert cmp.main(["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1),
                     "--check", str(report)]) == 1
    assert "aggregate block drifts" in capsys.readouterr().err


def test_check_refuses_a_missing_report(tmp_path, capsys):
    entries = [entry("alpha beta gamma delta", "omega sigma tau", ["a.md"])]
    rows = [[row(1, "aaaa", "a.md")]]
    a0 = record(entries, rows)
    a1 = record(entries, rows, arm="A1")
    fixture = write_fixture(tmp_path, entries)
    p0, p1 = write_records(tmp_path, a0, a1)
    code = cmp.main(["--fixture", str(fixture), "--a0", str(p0), "--a1", str(p1),
                     "--check", str(tmp_path / "absent.md")])
    assert code == 2
    assert "nothing to drift-check" in capsys.readouterr().err


@pytest.mark.parametrize(
    "alternate",
    [
        "omega alpha tau",  # gate 1: 'alpha' is in the query
        "omega troubleshooting tau",  # gate 2: a corpus token
        "omega tau",  # gate 3: below the floor of 3
        "omega sigma tau upsilon phi chi psi",  # gate 3: ratio 2.0
    ],
)
def test_each_gate_refuses_with_records_supplied_and_prints_no_number(
    tmp_path, capsys, alternate
):
    entries = [entry("alpha beta gamma delta", alternate, ["a.md"])]
    rows = [[row(1, "aaaa", "a.md")]]
    a0 = record(entries, rows)
    a1 = record(entries, rows, arm="A1")
    code, payload = run(tmp_path, entries, a0, a1)
    captured = capsys.readouterr()
    assert code == 1
    assert payload is None
    assert "micro yield" not in captured.out
    assert "| entry |" not in captured.out
    assert "no metric is computed" in captured.err
