"""``list_targets``: the listing surface, its rows and its page (guaipeca#252).

T1 pins the row shape, the descriptor round-trip, the read cost (one registry
read and one record read, zero conversions) and the deterministic order. T5
adds the gates and the cursor; T11/T12 add the boundedness and C5's four data
shapes. The tests read payloads, never internals, except where the plan's own
criterion is a counter.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import target_id as tid
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.index import CorpusIndex
from guaipeca.search import Searcher


class StubEmbedder:
    """A deterministic stand-in: every vector is the same, so scores tie."""

    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


class CountingConverter:
    def __init__(self):
        self.calls = 0

    def convert(self, path):
        self.calls += 1
        return Path(path).read_text(encoding="utf-8")


REPORT = "# Report\n\nintro paragraph\n\n## Retention\n\nkeep it\n\n## Destruction\n\nshred it\n"
NOTES = "# Notes\n\nplain notes\n"
PLAIN = "# Plain\n\nnothing here\n"


def deployment(tmp_path, files=None, *, corpora=None):
    """A corpus with no taxonomy, indexed once; returns (searcher, converter)."""
    files = files or {"report.md": REPORT, "notes.md": NOTES, "plain.md": PLAIN}
    converter = CountingConverter()
    corpus_specs = corpora or [("alpha", files)]
    configs = []
    for name, corpus_files in corpus_specs:
        docs = tmp_path / name / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        for filename, text in corpus_files.items():
            path = docs / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        configs.append(
            CorpusConfig(name=name, path=str(docs), extensions=[".md"])
        )
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    config = GuaipecaConfig(
        corpora=configs,
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=StubEmbedder(), converter=converter
    )
    for name, _ in corpus_specs:
        searcher.index_corpus(name)
    return searcher, converter


def handles(searcher, corpus="alpha") -> list[str]:
    snapshot = searcher.corpora[corpus].target_snapshot()
    return list(snapshot["documents"])


# ---------------------------------------------------------------------------
# AC1.1 — the exact row key set, for every kind
# ---------------------------------------------------------------------------


def test_shape(tmp_path):
    searcher, _ = deployment(tmp_path)
    expected = {
        "target_id", "kind", "descriptor", "state", "chunk_count",
        "last_indexed", "domains",
    }
    for kind in ("document", "section", "corpus"):
        payload = searcher.list_targets(kind=kind)
        assert payload["targets"], kind
        for row in payload["targets"]:
            assert set(row) == expected, (kind, sorted(row))
        print(kind, sorted(set(payload["targets"][0])))


def test_shape_matches_the_documented_row(tmp_path):
    searcher, _ = deployment(tmp_path)
    payload = searcher.list_targets()
    assert set(payload) == {
        "targets", "total", "next_cursor", "taxonomy_version", "match",
    }
    assert set(payload["match"]) == {
        "query", "ambiguous", "no_match", "candidates",
    }


# ---------------------------------------------------------------------------
# AC1.2 — every descriptor resolves back to its own target
# ---------------------------------------------------------------------------


def test_descriptor_round_trip(tmp_path):
    searcher, _ = deployment(tmp_path)
    index = searcher.corpora["alpha"]
    rows = []
    for kind in ("document", "section"):
        rows.extend(searcher.list_targets(kind=kind)["targets"])
    assert rows
    for row in rows:
        resolved = index.resolve_target(descriptor=row["descriptor"])
        assert resolved["target_id"] == row["target_id"], row
        if row["kind"] == "section":
            assert (
                row["descriptor"].rsplit("#", 1)[1]
                == row["target_id"].rsplit("/", 1)[1][4:]
            )
    print(f"{len(rows)}/{len(rows)} rows round-tripped")


# ---------------------------------------------------------------------------
# AC1.3 — one registry read, one record read, zero conversions
# ---------------------------------------------------------------------------


def test_one_registry_read_one_record_read_no_conversion(tmp_path, monkeypatch):
    searcher, converter = deployment(tmp_path)

    registry_loads = 0
    records_loads = 0
    original_registry = CorpusIndex._load_registry
    original_records = CorpusIndex._load_document_records

    def counting_registry(self):
        nonlocal registry_loads
        registry_loads += 1
        return original_registry(self)

    def counting_records(self):
        nonlocal records_loads
        records_loads += 1
        return original_records(self)

    monkeypatch.setattr(CorpusIndex, "_load_registry", counting_registry)
    monkeypatch.setattr(
        CorpusIndex, "_load_document_records", counting_records
    )
    converter.calls = 0

    payload = searcher.list_targets()

    assert payload["total"] == 3
    assert converter.calls == 0
    assert registry_loads == 1
    assert records_loads == 1
    print(
        f"conversions={converter.calls} registry_loads={registry_loads} "
        f"records_loads={records_loads}"
    )


# ---------------------------------------------------------------------------
# AC1.4 — the stale overlay is computed once per document candidate
# ---------------------------------------------------------------------------


def test_document_state_called_once_per_candidate(tmp_path, monkeypatch):
    searcher, _ = deployment(tmp_path)

    from guaipeca import hashing

    original = hashing.sha256_file
    calls = 0

    def counting_sha256_file(path):
        nonlocal calls
        calls += 1
        return original(path)

    monkeypatch.setattr(hashing, "sha256_file", counting_sha256_file)
    searcher.list_targets()
    assert calls == 3
    print(f"sha256_file calls={calls}")


# ---------------------------------------------------------------------------
# AC1.5 — stable across calls and across processes of the same corpus
# ---------------------------------------------------------------------------


def test_stable_across_calls_and_searchers(tmp_path):
    searcher, _ = deployment(tmp_path)
    first = json.dumps(searcher.list_targets()["targets"], sort_keys=True)
    second = json.dumps(searcher.list_targets()["targets"], sort_keys=True)
    assert first == second

    rebuilt = Searcher(
        searcher.config,
        embedding_service=StubEmbedder(),
        converter=CountingConverter(),
    )
    third = json.dumps(rebuilt.list_targets()["targets"], sort_keys=True)
    assert first == third
    print("stable across 2 calls and 1 rebuilt searcher")


# ---------------------------------------------------------------------------
# AC1.6 — kind: corpus reads no registry and refuses a domain filter
# ---------------------------------------------------------------------------


def test_corpus_kind_reads_no_registry(tmp_path, monkeypatch):
    searcher, _ = deployment(tmp_path)
    registry_loads = 0
    original = CorpusIndex._load_registry

    def counting(self):
        nonlocal registry_loads
        registry_loads += 1
        return original(self)

    monkeypatch.setattr(CorpusIndex, "_load_registry", counting)
    payload = searcher.list_targets(kind="corpus")

    assert registry_loads == 0
    assert payload["total"] == 1
    row = payload["targets"][0]
    assert row["target_id"] == tid.format_target_id("corpus", "alpha")
    assert row["descriptor"] == "alpha"
    assert row["kind"] == "corpus"
    assert row["state"] == "live"
    assert row["chunk_count"] == searcher.corpora["alpha"].stats["total_chunks"]

    from guaipeca.discovery import DiscoveryError

    with pytest.raises(DiscoveryError) as excinfo:
        searcher.list_targets(kind="corpus", domains=["dom:ops@1"])
    assert excinfo.value.code == "invalid_argument"
    print(f"registry_loads={registry_loads}")


# ---------------------------------------------------------------------------
# Determinism of the unranked order: (corpus, target_id) with no query
# ---------------------------------------------------------------------------


def test_unranked_order_is_corpus_then_target_id(tmp_path):
    searcher, _ = deployment(
        tmp_path,
        corpora=[
            ("beta", {"b.md": "# B\n\nbody\n"}),
            ("alpha", {"a.md": "# A\n\nbody\n"}),
        ],
    )
    payload = searcher.list_targets()
    order = [(row["descriptor"].split(":", 1)[0], row["target_id"])
             for row in payload["targets"]]
    assert order == sorted(order)
    assert [corpus for corpus, _ in order] == ["alpha", "beta"]


# ---------------------------------------------------------------------------
# T5 — the gates, through the MCP dispatcher, and the page
# ---------------------------------------------------------------------------


def make_server(searcher):
    from guaipeca.mcp_server import GuaipecaMCPServer

    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = searcher.config
    server.searcher = searcher
    return server


def call(server, **arguments):
    return server._handle_tool_call(
        {"name": "list_targets", "arguments": arguments}
    )


def body(result):
    return json.loads(result["content"][0]["text"])


def error_code(result):
    assert result.get("isError") is True, result
    return body(result)["error"]["code"]


FIVE = {
    f"doc{index}.md": f"# Doc {index}\n\nbody {index}\n" for index in range(5)
}


@pytest.mark.parametrize("limit", [0, 201, True, 3.5, "5"], ids=repr)
def test_limit_gate_through_the_dispatcher(tmp_path, limit):
    searcher, _ = deployment(tmp_path)
    result = call(make_server(searcher), limit=limit)
    print(limit, body(result))
    assert error_code(result) == "invalid_argument"


def test_include_stale_must_be_a_boolean(tmp_path):
    searcher, _ = deployment(tmp_path)
    server = make_server(searcher)
    result = call(server, include_stale="false")
    print(body(result))
    assert error_code(result) == "invalid_argument"


def test_include_stale_admits_a_stale_row(tmp_path):
    searcher, _ = deployment(tmp_path)
    (tmp_path / "alpha" / "docs" / "report.md").write_text(
        "# Report\n\nedited after the run\n", encoding="utf-8"
    )
    default = searcher.list_targets()
    assert all(row["state"] == "live" for row in default["targets"])
    assert "report.md" not in " ".join(
        row["descriptor"] for row in default["targets"]
    )
    widened = searcher.list_targets(include_stale=True)
    stale = [
        row for row in widened["targets"]
        if row["descriptor"].endswith("report.md")
    ]
    assert stale and stale[0]["state"] == "stale"
    print(default["total"], widened["total"], stale[0]["state"])


def test_include_stale_admits_a_missing_row_dropped_by_a_deletion(tmp_path):
    """P10: ``include_stale`` admits ``missing`` as well as ``stale``.

    The coordinator's P10 ruling widened the flag to BOTH states, and the
    reason is the deleted document — the common case an operator wants to
    see. ``document_state`` (``targets.py:522``) returns ``missing`` for a
    registry entry whose last run recorded it; a deletion with no reindex
    leaves the entry ``live``, so the corpus is reindexed here to record the
    real ``missing`` state.
    """
    searcher, _ = deployment(tmp_path)
    (tmp_path / "alpha" / "docs" / "plain.md").unlink()
    searcher.index_corpus("alpha")

    default = searcher.list_targets()
    assert default["targets"] and all(
        row["state"] == "live" for row in default["targets"]
    )
    assert "plain.md" not in " ".join(
        row["descriptor"] for row in default["targets"]
    )
    explicit = searcher.list_targets(include_stale=False)
    assert "plain.md" not in " ".join(
        row["descriptor"] for row in explicit["targets"]
    )

    widened = searcher.list_targets(include_stale=True)
    missing = [
        row for row in widened["targets"]
        if row["descriptor"].endswith("plain.md")
    ]
    assert missing and missing[0]["state"] == "missing"
    # Three documents were deployed; one was deleted, so the default total
    # drops by exactly one and the widened total keeps the deleted row.
    assert default["total"] == widened["total"] - 1 == 2
    print(default["total"], widened["total"], missing[0]["state"])


def test_pages_concatenate_to_the_whole_list(tmp_path):
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    whole = body(call(server, limit=200))
    first = body(call(server, limit=2))
    second = body(call(server, limit=2, cursor=first["next_cursor"]))
    third = body(call(server, limit=2, cursor=second["next_cursor"]))
    ids = [row["target_id"] for row in whole["targets"]]
    paged = [
        row["target_id"]
        for payload in (first, second, third)
        for row in payload["targets"]
    ]
    assert paged == ids
    assert len(set(paged)) == len(paged) == 5
    print(ids)
    print([row["target_id"] for row in first["targets"]])
    print([row["target_id"] for row in second["targets"]])


def test_cursor_integrity(tmp_path):
    from guaipeca import discovery

    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    good = body(call(server, limit=2))
    assert good["next_cursor"] is not None

    bad_version = (
        __import__("base64")
        .urlsafe_b64encode(json.dumps({"v": 2, "q": "x", "k": []}).encode())
        .decode()
        .rstrip("=")
    )
    # A cursor bound to a different filter tuple is refused even when it is
    # otherwise well formed. Build one directly so the case is deterministic.
    other_digest = discovery.cursor_digest(
        corpus=None, kind="document", domains=(), include_stale=False,
        query="other", min_score=None,
    )
    assert other_digest != discovery.cursor_digest(
        corpus=None, kind="document", domains=(), include_stale=False,
        query=None, min_score=None,
    )

    this_digest = discovery.cursor_digest(
        corpus=None, kind="document", domains=(), include_stale=False,
        query=None, min_score=None,
    )
    wrong_arity = (
        __import__("base64")
        .urlsafe_b64encode(
            json.dumps(
                {"v": 1, "q": this_digest, "k": [None, None]}
            ).encode()
        )
        .decode()
        .rstrip("=")
    )

    cases = {
        "not-base64": "not-base64",
        "v2": bad_version,
        "wrong-query": discovery.encode_cursor(
            other_digest, None, None, "gpc://alpha/document/doc-0000000000000000"
        ),
        "wrong-arity": wrong_arity,
    }
    for name, cursor in cases.items():
        result = call(server, limit=2, cursor=cursor)
        print(name, body(result))
        assert error_code(result) == "invalid_argument", name


def test_min_score_is_the_callers_floor(tmp_path):
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    above = body(call(server, query="anything", min_score=1e9))
    assert above["total"] == 0
    assert above["targets"] == []
    assert above["match"]["no_match"] is True
    assert "isError" not in call(server, query="anything", min_score=1e9)

    below = body(call(server, query="anything", min_score=-1e9))
    assert below["total"] == 5

    missing_query = call(server, min_score=0.5)
    print(above, below["total"], body(missing_query))
    assert error_code(missing_query) == "invalid_argument"


def test_corpus_and_kind_gates(tmp_path):
    searcher, _ = deployment(tmp_path)
    server = make_server(searcher)
    cases = [
        call(server, kind="corpus", domains=["dom:ops@1"]),
        call(server, kind="corpus", query="anything"),
        call(server, corpus="nope"),
        call(server, kind="sections"),
    ]
    for result in cases:
        print(body(result))
        assert error_code(result) == "invalid_argument"
    assert "corpus not found: nope" in body(cases[2])["error"]["message"]


def taxonomy_deployment(tmp_path):
    """A corpus with an active taxonomy, assigning two of five documents."""
    docs = tmp_path / "alpha" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name, text in {
        "one.md": "# One\n\nbody one\n",
        "two.md": "# Two\n\nbody two\n",
        "three.md": "# Three\n\nbody three\n",
    }.items():
        (docs / name).write_text(text, encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(
        """
taxonomy_version: 1
domains:
  - id: dom:ops@1
    label: Operations
  - id: dom:finance@1
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
""",
        encoding="utf-8",
    )
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    override_dir = tmp_path / "data" / "corpora" / "alpha"
    override_dir.mkdir(parents=True, exist_ok=True)
    (override_dir / "domains.override.yaml").write_text(
        f"""taxonomy_version: 1
documents:
  "{docs / 'one.md'}":
    domains: ["dom:ops@1"]
  "{docs / 'two.md'}":
    domains: ["dom:ops@1"]
""",
        encoding="utf-8",
    )
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=StubEmbedder(), converter=CountingConverter()
    )
    searcher.index_corpus("alpha")
    return searcher


def test_domain_filter_gate_order(tmp_path):
    searcher = taxonomy_deployment(tmp_path)
    server = make_server(searcher)

    malformed = call(server, domains=["Records retention"])
    absent = call(server, domains=["dom:ops.records-retention@1"])
    present = call(server, domains=["dom:ops@1"])
    for result in (malformed, absent, present):
        print(body(result))
    assert error_code(malformed) == "invalid_argument"
    assert error_code(absent) == "domain_unknown"
    filtered = body(present)
    assert filtered["total"] == 2
    assert all(
        any(entry["id"] == "dom:ops@1" for entry in row["domains"])
        for row in filtered["targets"]
    )


def test_total_counts_before_the_page(tmp_path):
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    paged = body(call(server, limit=2))
    asserted = body(call(server, limit=200))
    assert paged["total"] == 5
    assert paged["total"] == len(asserted["targets"])
    print(paged["total"], len(asserted["targets"]))


# ---------------------------------------------------------------------------
# T6 — the MCP surface answers with the searcher's own document
# ---------------------------------------------------------------------------


def test_the_tool_returns_the_searcher_document(tmp_path):
    searcher, _ = deployment(tmp_path)
    server = make_server(searcher)
    arguments = {"kind": "section", "limit": 3}
    assert body(call(server, **arguments)) == searcher.list_targets(**arguments)

    ranked = {"query": "anything", "limit": 2}
    assert body(call(server, **ranked)) == searcher.list_targets(**ranked)


def test_a_refusal_is_a_structured_error_envelope(tmp_path):
    searcher, _ = deployment(tmp_path)
    result = call(make_server(searcher), limit=0)
    assert set(result) == {"content", "isError"}
    assert result["isError"] is True
    assert result["content"][0]["type"] == "text"
    parsed = json.loads(result["content"][0]["text"])
    assert parsed == {
        "error": {
            "code": "invalid_argument",
            "message": "limit must be between 1 and 200, got 0",
            "retryable": False,
        }
    }
    print(json.dumps(result))


def test_unknown_arguments_are_still_rejected(tmp_path):
    searcher, _ = deployment(tmp_path)
    result = make_server(searcher)._handle_tool_call(
        {"name": "list_targets", "arguments": {"foobar": 1}}
    )
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "foobar" in text and "Unknown argument" in text
    print(text)


# ---------------------------------------------------------------------------
# T7 — the CLI verb mirrors every input and prints the same document
# ---------------------------------------------------------------------------


def cli_searcher(monkeypatch, searcher):
    from guaipeca import cli

    monkeypatch.setattr(cli, "_load_config", lambda *a, **k: object())
    monkeypatch.setattr(
        cli, "_create_services", lambda cfg: (None, None, searcher)
    )
    return cli


def test_cli_json_is_the_mcp_document(tmp_path, monkeypatch, capsys):
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    cli = cli_searcher(monkeypatch, searcher)

    cases = [
        (["list-targets", "--json"], {}),
        (["list-targets", "--json", "--query", "anything"], {"query": "anything"}),
    ]
    for argv, arguments in cases:
        cli.cmd_list_targets(cli.build_parser().parse_args(argv))
        stdout = capsys.readouterr().out
        assert json.loads(stdout) == body(call(server, **arguments))


def test_cli_domain_is_repeatable_and_refusals_go_to_stderr(
    tmp_path, monkeypatch, capsys
):
    searcher = taxonomy_deployment(tmp_path)
    cli = cli_searcher(monkeypatch, searcher)
    parser = cli.build_parser()

    args = parser.parse_args(
        ["list-targets", "--domain", "dom:ops@1",
         "--domain", "dom:ops@1", "--json"]
    )
    assert args.domains == ["dom:ops@1", "dom:ops@1"]
    cli.cmd_list_targets(args)
    stdout = capsys.readouterr().out
    assert json.loads(stdout)["total"] == 2

    with pytest.raises(SystemExit) as excinfo:
        cli.cmd_list_targets(parser.parse_args(["list-targets", "--limit", "0"]))
    # docs/CLI.md:44-45: a refusal exits 1, writes to stderr and leaves stdout
    # empty, so a pipe into jq sees nothing rather than an error document.
    captured = capsys.readouterr()
    assert excinfo.value.code == 1
    assert captured.out == ""
    assert captured.err.strip() != ""
    assert "limit must be between 1 and 200, got 0" in captured.err
    print("exit", excinfo.value.code, "stderr", captured.err.strip())


# ---------------------------------------------------------------------------
# T11 — boundedness, stability, inspectability and the R5/R6 properties
# ---------------------------------------------------------------------------


def test_ranked_calls_are_byte_identical_and_survive_a_rebuild(tmp_path):
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    first = json.dumps(
        searcher.list_targets(query="anything")["targets"], sort_keys=True
    )
    second = json.dumps(
        searcher.list_targets(query="anything")["targets"], sort_keys=True
    )
    assert first == second
    rebuilt = Searcher(
        searcher.config,
        embedding_service=StubEmbedder(),
        converter=CountingConverter(),
    )
    assert json.dumps(
        rebuilt.list_targets(query="anything")["targets"], sort_keys=True
    ) == first


def test_no_match_is_an_explicit_success(tmp_path):
    searcher = taxonomy_deployment(tmp_path)
    # dom:finance@1 is a member of the taxonomy and no document carries it.
    server = make_server(searcher)
    result = call(server, domains=["dom:finance@1"])
    payload = body(result)
    assert payload["total"] == 0
    assert payload["targets"] == []
    assert payload["match"]["no_match"] is True
    assert "isError" not in result
    print(payload)


def test_the_row_key_set_is_exact_with_a_query(tmp_path):
    searcher, _ = deployment(tmp_path)
    expected = {
        "target_id", "kind", "descriptor", "state", "chunk_count",
        "last_indexed", "domains", "score", "reasons",
    }
    for kind in ("document", "section"):
        payload = searcher.list_targets(kind=kind, query="anything")
        assert payload["targets"]
        for row in payload["targets"]:
            assert set(row) == expected, (kind, sorted(row))
            assert "text" not in row and "chunk_ids" not in row


def test_no_llm_or_http_client_in_the_new_code():
    root = Path(__file__).resolve().parent.parent
    text = (root / "src" / "guaipeca" / "discovery.py").read_text(
        encoding="utf-8"
    )
    for name in ("openai", "anthropic", "requests", "httpx", "urllib"):
        assert name not in text
    import subprocess

    diff = subprocess.run(
        ["git", "diff", "--stat", "e51e91c", "--", "pyproject.toml"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert diff.stdout.strip() == ""


def test_every_row_is_inspectable(tmp_path):
    from guaipeca.target_id import parse_descriptor, parse_target_id

    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    payload = searcher.list_targets(limit=200)
    for row in payload["targets"]:
        target = parse_target_id(row["target_id"])
        descriptor = parse_descriptor(row["descriptor"])
        assert not hasattr(target, "code"), row
        assert not hasattr(descriptor, "code"), row
        assert target.corpus == descriptor.corpus
    print(f"rows={len(payload['targets'])} all-round-trip")


# ---------------------------------------------------------------------------
# T12 — C5's four data shapes, one test per clause
# ---------------------------------------------------------------------------


def test_c5_multiple_corpora(tmp_path):
    searcher, _ = deployment(
        tmp_path,
        corpora=[
            ("alpha", {"a.md": "# A\n\nbody\n"}),
            ("beta", {"b.md": "# B\n\nbody\n"}),
        ],
    )
    payload = searcher.list_targets()
    assert payload["total"] == 2
    for row in payload["targets"]:
        from guaipeca.target_id import parse_descriptor, parse_target_id

        assert parse_target_id(row["target_id"]).corpus == (
            parse_descriptor(row["descriptor"]).corpus
        )
    assert {row["descriptor"].split(":", 1)[0] for row in payload["targets"]} == {
        "alpha", "beta",
    }
    print([row["target_id"] for row in payload["targets"]])


def build_taxonomy_corpus(tmp_path, taxonomy, overrides, files):
    docs = tmp_path / "alpha" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (docs / name).write_text(text, encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    override_dir = tmp_path / "data" / "corpora" / "alpha"
    override_dir.mkdir(parents=True, exist_ok=True)
    lines = ["taxonomy_version: 1", "documents:"]
    for name, ids in overrides.items():
        rendered = ", ".join(f'"{domain_id}"' for domain_id in ids)
        lines.append(f'  "{docs / name}":')
        lines.append(f"    domains: [{rendered}]")
    (override_dir / "domains.override.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=StubEmbedder(), converter=CountingConverter()
    )
    searcher.index_corpus("alpha")
    return searcher


THREE_DOMAINS = """
taxonomy_version: 1
domains:
  - id: dom:ops@1
    label: Operations
  - id: dom:finance@1
    label: Finance
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""


def test_c5_overlapping_domains_keep_stored_order(tmp_path):
    searcher = build_taxonomy_corpus(
        tmp_path,
        THREE_DOMAINS,
        {
            "both.md": ["dom:finance@1", "dom:ops@1"],
            "ops.md": ["dom:ops@1"],
            "finance.md": ["dom:finance@1"],
        },
        {
            "both.md": "# Both\n\nbody\n",
            "ops.md": "# Ops\n\nbody\n",
            "finance.md": "# Finance\n\nbody\n",
        },
    )
    payload = searcher.list_targets(domains=["dom:ops@1"])
    assert payload["total"] == 2
    by_name = {
        Path(row["descriptor"].split(":", 1)[1]).name: row
        for row in payload["targets"]
    }
    assert set(by_name) == {"both.md", "ops.md"}
    assert [
        entry["id"] for entry in by_name["both.md"]["domains"]
    ] == ["dom:finance@1", "dom:ops@1"]
    print(
        {
            name: [entry["id"] for entry in row["domains"]]
            for name, row in by_name.items()
        }
    )


def test_c5_missing_metadata_shapes(tmp_path):
    searcher = build_taxonomy_corpus(
        tmp_path,
        THREE_DOMAINS,
        {"stored.md": ["dom:ops@1"], "empty.md": []},
        {
            "stored.md": "# Stored\n\nbody\n",
            "empty.md": "# Empty\n\nbody\n",
            "bare.md": "# Bare\n\nbody\n",
        },
    )
    payload = searcher.list_targets(limit=200)
    rows = {
        Path(row["descriptor"].split(":", 1)[1]).name: row
        for row in payload["targets"]
    }
    assert [entry["id"] for entry in rows["stored.md"]["domains"]] == [
        "dom:ops@1"
    ]
    assert rows["empty.md"]["domains"] == []
    bare = rows["bare.md"]["domains"]
    assert bare == [{"id": "dom:unknown@1", "provenance": "default"}]
    print({name: row["domains"] for name, row in rows.items()})

    # With no taxonomy active at all there is nothing to report: the default
    # entry disappears. (A *stored* list is still returned as stored — P1 — so
    # this half is a corpus whose records never carried one, which is what a
    # deployment without a taxonomy produces.)
    plain = tmp_path / "plain"
    plain.mkdir()
    searcher_plain, _ = deployment(
        plain, corpora=[("alpha", {"bare.md": "# Bare\n\nbody\n"})]
    )
    bare_payload = searcher_plain.list_targets(limit=200)
    assert bare_payload["taxonomy_version"] is None
    assert len(bare_payload["targets"]) == 1
    assert all(row["domains"] == [] for row in bare_payload["targets"])

    # The stored rows keep their list when the taxonomy goes away, unchanged.
    (tmp_path / "domains.yaml").unlink()
    searcher.refresh_domain_assigners()
    after = {
        Path(row["descriptor"].split(":", 1)[1]).name: row
        for row in searcher.list_targets(limit=200)["targets"]
    }
    assert [entry["id"] for entry in after["stored.md"]["domains"]] == [
        "dom:ops@1"
    ]
    assert after["bare.md"]["domains"] == []


def test_c5_stale_target_identifiers(tmp_path):
    searcher = build_taxonomy_corpus(
        tmp_path,
        THREE_DOMAINS,
        {"report.md": ["dom:ops@1"]},
        {"report.md": "# Report\n\nintro\n\n## One\n\nbody one\n\n## Two\n\nbody two\n"},
    )
    index = searcher.corpora["alpha"]
    before = searcher.list_targets()
    target_id = before["targets"][0]["target_id"]
    sections_before = len(index.document_sections(target_id))

    source = tmp_path / "alpha" / "docs" / "report.md"
    source.write_text(
        "# Report\n\nedited\n\n## One\n\nbody one\n\n## Two\n\nbody two\n",
        encoding="utf-8",
    )

    assert searcher.list_targets()["targets"] == []
    widened = searcher.list_targets(include_stale=True)
    assert widened["total"] == 1
    assert widened["targets"][0]["state"] == "stale"
    assert widened["targets"][0]["target_id"] == target_id
    resolved = index.resolve_target(
        descriptor=widened["targets"][0]["descriptor"]
    )
    assert resolved["state"] == "stale"
    print("stale:", widened["targets"][0]["state"], resolved["state"])

    searcher.index_corpus("alpha")
    after = searcher.list_targets()
    assert any(row["target_id"] == target_id for row in after["targets"])
    assert index.resolve_target(target_id=target_id)["state"] == "live"
    assert len(index.document_sections(target_id)) == sections_before
    print("after reindex:", index.resolve_target(target_id=target_id)["state"],
          len(index.document_sections(target_id)))


def test_c5_a_foreign_corpus_id_never_appears(tmp_path):
    from guaipeca.targets import TargetError

    searcher, _ = deployment(
        tmp_path,
        corpora=[
            ("alpha", {"a.md": "# A\n\nbody\n"}),
            ("beta", {"b.md": "# B\n\nbody\n"}),
        ],
    )
    beta_row = searcher.list_targets(corpus="beta")["targets"][0]
    alpha_ids = {
        row["target_id"] for row in searcher.list_targets(corpus="alpha")["targets"]
    }
    assert beta_row["target_id"] not in alpha_ids
    with pytest.raises(TargetError) as excinfo:
        searcher.corpora["alpha"].resolve_target(target_id=beta_row["target_id"])
    assert excinfo.value.code == "target_not_found"
    print(excinfo.value.message)
