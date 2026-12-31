"""Every refusal exits 1 at the process boundary (#297, T4).

The trap this file is written against: the tool's refusals are
``raise SystemExit("message")``. Under ``pytest.raises(SystemExit)`` the value
is a **string**, so ``exc.value.code == 1`` is ``False`` even though the
process exits 1 by CPython convention (premises A6, measured). A test asserting
that expression is red today and would push an implementer into rewriting every
raise for no behavioural gain. So every gate here is pinned by the value
``main`` returns (an ``int``) or by a **subprocess's** ``returncode`` — never by
``SystemExit.code``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

pytest_plugins = ["tests.test_eval_scope"]

from tests.test_eval_scope import _golden, _stub_corpus


def _argv(tmp_path: Path, golden: Path, out: Path, *extra: str) -> list[str]:
    return [
        "--queries",
        str(golden),
        "--config",
        str(tmp_path / "cfg.yaml"),
        "--modes",
        "hybrid",
        "--json",
        str(out),
        *extra,
    ]


def _one_row(domains: str) -> str:
    return (
        "queries:\n"
        '  - query: "q"\n'
        "    corpus: benchmark-docs\n"
        '    expect: ["a.md"]\n'
        f"    domains: [{domains}]\n"
    )


# ---------------------------------------------------------------------------
# In-process: main() returns an int 1 for each gate
# ---------------------------------------------------------------------------


def test_g3_fires_returns_1(tmp_path, _stub_deps):
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:b@1"]}
    )
    golden = _golden(
        tmp_path,
        "queries:\n"
        '  - query: "qa"\n'
        "    corpus: benchmark-docs\n"
        '    expect: ["a.md"]\n'
        "    domains: [dom:a@1]\n"
        '  - query: "qb"\n'
        "    corpus: benchmark-docs\n"
        '    expect: ["b.md"]\n'
        "    domains: [dom:b@1]\n",
    )
    out = tmp_path / "out.json"
    code = er.main(_argv(tmp_path, golden, out))
    assert code == 1 and isinstance(code, int)
    assert not out.exists()


def test_g3_mean_zero_returns_1(tmp_path, _stub_deps):
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    golden = _golden(tmp_path, _one_row("dom:nowhere@1"))
    out = tmp_path / "out.json"
    code = er.main(_argv(tmp_path, golden, out))
    assert code == 1 and isinstance(code, int)
    assert not out.exists()


def test_g3_dead_row_returns_1(tmp_path, _stub_deps):
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    golden = _golden(
        tmp_path,
        "queries:\n"
        '  - query: "qa"\n'
        "    corpus: benchmark-docs\n"
        '    expect: ["a.md"]\n'
        "    domains: [dom:a@1]\n"
        '  - query: "dead"\n'
        "    corpus: benchmark-docs\n"
        '    expect: ["b.md"]\n'
        "    domains: [dom:dead@1]\n",
    )
    out = tmp_path / "out.json"
    code = er.main(_argv(tmp_path, golden, out))
    assert code == 1 and isinstance(code, int)
    assert not out.exists()


def test_g3_cannot_evidence_returns_1(tmp_path, _stub_deps):
    _stub_deps.corpora = {}
    golden = _golden(tmp_path, _one_row("dom:a@1"))
    out = tmp_path / "out.json"
    code = er.main(_argv(tmp_path, golden, out))
    assert code == 1 and isinstance(code, int)
    assert not out.exists()


def test_g4_applied_scope_returns_1(tmp_path, _stub_deps):
    _stub_deps.corpora = _stub_corpus(
        tmp_path,
        {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"], "c.md": ["dom:b@1"]},
    )
    # Edit the installed override so b.md disagrees with its stored record; the
    # generation is not rebuilt, which is exactly the #297 stale case.
    override = (
        tmp_path / "data" / "corpora" / "benchmark-docs" / "domains.override.yaml"
    )
    override.write_text(
        "taxonomy_version: 1\n"
        "documents:\n"
        f'  "{tmp_path / "corpus" / "a.md"}":\n'
        "    domains: [dom:a@1]\n"
        f'  "{tmp_path / "corpus" / "b.md"}":\n'
        "    domains: [dom:b@1]\n"
        f'  "{tmp_path / "corpus" / "c.md"}":\n'
        "    domains: [dom:b@1]\n",
        encoding="utf-8",
    )
    golden = _golden(tmp_path, _one_row("dom:a@1"))
    out = tmp_path / "out.json"
    code = er.main(_argv(tmp_path, golden, out))
    assert code == 1 and isinstance(code, int)
    assert not out.exists()


# ---------------------------------------------------------------------------
# Process boundary: the rc a wrapper sees
# ---------------------------------------------------------------------------


def _run_tool(parts: list[str], **kwargs) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, *parts],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        env=env,
        **kwargs,
    )


def test_project_domains_write_inside_the_tree_exits_1_and_cleans_up():
    target = ROOT / "benchmarks" / "fixture-devdocs" / "never.yaml"
    scratch = ROOT / ".project_domains.tmp.yaml"
    assert not target.exists()
    assert not scratch.exists()

    result = _run_tool(
        [str(ROOT / "tools" / "project_domains.py"), "--write", str(target)]
    )

    assert result.returncode == 1
    assert "refusing to write" in result.stderr
    assert not target.exists(), "a refused write must create no target"
    assert not scratch.exists(), "the in-tree scratch file must be cleaned up"


def test_eval_retrieval_missing_queries_exits_1(tmp_path):
    out = tmp_path / "out.json"
    result = _run_tool(
        [
            str(ROOT / "tools" / "eval_retrieval.py"),
            "--queries",
            str(tmp_path / "missing.yaml"),
            "--config",
            str(ROOT / "benchmarks" / "fixture-devdocs" / "config.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    assert result.returncode == 1
    assert "golden set not found" in result.stderr
    assert not out.exists()
