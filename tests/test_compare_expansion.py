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
