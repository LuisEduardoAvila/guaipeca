"""``list_targets``: the listing surface, its rows and its page (guaipeca#252).

T1 pins the row shape, the descriptor round-trip, the read cost (one registry
read and one record read, zero conversions) and the deterministic order. T5
adds the gates and the cursor; T11/T12 add the boundedness and C5's four data
shapes. The tests read payloads, never internals, except where the plan's own
criterion is a counter.
"""

from __future__ import annotations

import base64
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
from guaipeca.discovery import DiscoveryError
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
    base = {
        "target_id", "kind", "descriptor", "state", "chunk_count",
        "last_indexed", "domains",
    }
    for kind in ("document", "section", "corpus"):
        payload = searcher.list_targets(kind=kind)
        assert payload["targets"], kind
        # Only a document row carries the recorded path (guaipeca#254).
        expected = base | {"source_path"} if kind == "document" else base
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
# AC1.3 — the document row joins list_documents and search
# ---------------------------------------------------------------------------


def test_a_document_row_joins_list_documents_and_search(tmp_path):
    searcher, _ = deployment(tmp_path)
    payload = searcher.list_targets(kind="document")
    assert payload["targets"]
    listed = {
        doc["source_path"]: doc
        for doc in searcher.list_documents(corpus="alpha")["documents"]
    }
    for row in payload["targets"]:
        source_path = row["source_path"]
        # (a) the same string, and the same chunk count, as list_documents
        assert listed[source_path]["source_path"] == source_path
        assert listed[source_path]["chunk_count"] == row["chunk_count"]
        # (b) the descriptor's path is a suffix, not a parse
        assert row["descriptor"] == f"alpha:{source_path}"
        # (c) a search row for that document carries the same path and id
        result = searcher.search(
            query="anything", corpora=["alpha"], targets=[row["target_id"]]
        )
        assert "error" not in result, result
        assert result["results"], row["target_id"]
        for hit in result["results"]:
            assert hit["source_path"] == source_path
            assert hit["target_id"] == row["target_id"]
    print(sorted(listed))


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
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)
    good = body(call(server, limit=2))
    assert good["next_cursor"] is not None
    padded = good["next_cursor"] + "=" * (-len(good["next_cursor"]) % 4)
    this_digest = json.loads(base64.urlsafe_b64decode(padded))["q"]

    bad_version = (
        base64.urlsafe_b64encode(
            json.dumps({"v": 2, "q": this_digest, "k": [None, None, "x"]}).encode()
        )
        .decode()
        .rstrip("=")
    )
    wrong_arity = (
        base64.urlsafe_b64encode(
            json.dumps({"v": 1, "q": this_digest, "k": [None, None]}).encode()
        )
        .decode()
        .rstrip("=")
    )

    # A genuine cursor from a *different call* — the same corpus, ranked — so
    # the digest, not a hand-built body, is what refuses it.
    other_call = body(call(server, limit=2, query="other"))["next_cursor"]
    cases = {
        "not-base64": "not-base64",
        "v2": bad_version,
        "wrong-arity": wrong_arity,
        "other-call": other_call,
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
        call(server, kind="sections"),
    ]
    for result in cases:
        print(body(result))
        assert error_code(result) == "invalid_argument"
    # An unknown corpus is the one failure that keeps the legacy shape (note
    # §5.6, :587-589); driven in
    # ``test_unknown_corpus_keeps_the_legacy_envelope``.
    unknown = call(server, corpus="nope")
    assert unknown["isError"] is True
    assert unknown["content"][0]["text"] == "corpus not found: nope"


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


def test_document_rows_carry_source_path_through_the_tool(tmp_path):
    searcher, _ = deployment(tmp_path)
    server = make_server(searcher)
    documents = call(server, kind="document")
    sections = call(server, kind="section")
    assert body(documents) == searcher.list_targets(kind="document")
    assert body(sections) == searcher.list_targets(kind="section")
    assert "isError" not in documents
    assert all("source_path" in row for row in body(documents)["targets"])
    assert all("source_path" not in row for row in body(sections)["targets"])
    print(len(body(documents)["targets"]), len(body(sections)["targets"]))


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
    base = {
        "target_id", "kind", "descriptor", "state", "chunk_count",
        "last_indexed", "domains", "score", "reasons",
    }
    for kind in ("document", "section"):
        payload = searcher.list_targets(kind=kind, query="anything")
        assert payload["targets"]
        expected = base | {"source_path"} if kind == "document" else base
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


def write_taxonomy_overrides(tmp_path, overrides, version=1):
    """Write ``data/corpora/alpha/domains.override.yaml`` for *overrides*.

    ``overrides`` maps a document's file name to the stored ids; a document it
    does not name has no stored list. Rewriting it is how a test moves an
    assignment between pages.
    """
    docs = tmp_path / "alpha" / "docs"
    override_dir = tmp_path / "data" / "corpora" / "alpha"
    override_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"taxonomy_version: {version}", "documents:"]
    for name, ids in overrides.items():
        rendered = ", ".join(f'"{domain_id}"' for domain_id in ids)
        lines.append(f'  "{docs / name}":')
        lines.append(f"    domains: [{rendered}]")
    (override_dir / "domains.override.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def build_taxonomy_corpus(tmp_path, taxonomy, overrides, files, embedder=None):
    docs = tmp_path / "alpha" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (docs / name).write_text(text, encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    write_taxonomy_overrides(tmp_path, overrides)
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config,
        embedding_service=embedder or StubEmbedder(),
        converter=CountingConverter(),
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


# ---------------------------------------------------------------------------
# Fix round (review of #265) — F1, F2, F3 and F10
# ---------------------------------------------------------------------------


LABEL_VECTORS = {
    "Score one": [1.0, 0.0],
    "Score nine tenths": [0.9, 0.4358898943540674],
    "Score eight": [0.8, 0.6],
    "Score six": [0.6, 0.8],
    "Score two": [0.2, 0.9797958971132712],
    "Score one tenth": [0.1, 0.99498743710662],
    "Unclassified": [0.0, 1.0],
}


class LabelledEmbedder:
    """A stand-in whose cosine with the query is the label's designed score.

    The query is ``[1, 0]`` and every label is a unit vector, so the dot is the
    intended number and the listing's scores are distinguishable. Chunk text —
    which this listing never embeds — falls back to ``[0, 1]``.
    """

    dimensions = 2
    model_name = "labelled-stub"
    preprocess = False

    def embed(self, texts):
        return np.array(
            [LABEL_VECTORS.get(text, [0.0, 1.0]) for text in texts],
            dtype=np.float32,
        )

    def embed_query(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)

    def clear_cache(self):
        pass


SCORED_TAXONOMY = """
taxonomy_version: 1
domains:
  - id: dom:one@1
    label: Score one
  - id: dom:nine@1
    label: Score nine tenths
  - id: dom:eight@1
    label: Score eight
  - id: dom:six@1
    label: Score six
  - id: dom:two@1
    label: Score two
  - id: dom:tenth@1
    label: Score one tenth
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""

SCORED_OVERRIDES = {
    "a.md": ["dom:nine@1"],
    "b.md": ["dom:eight@1"],
    "c.md": ["dom:six@1"],
    "d.md": ["dom:two@1"],
    "e.md": ["dom:tenth@1"],
}

SCORED_FILES = {name: f"# {name}\n\nbody {name}\n" for name in SCORED_OVERRIDES}


def test_a_page_is_refused_when_a_new_document_is_indexed_between_pages(tmp_path):
    """F1 — a cursor is bound to the data, so a moved corpus refuses it.

    Page 1 holds scores ``1.0``/``0.8`` (a, b). ``f.md`` is then authored to the
    already-existing label ``dom:one@1`` (score ``1.0``) and **one** index run
    lands. The new row sorts strictly above page 1's ``0.9`` cursor position, so
    continuing that cursor would never emit it (adjudication F1a). It must be
    refused instead.
    """
    searcher = build_taxonomy_corpus(
        tmp_path,
        SCORED_TAXONOMY,
        SCORED_OVERRIDES,
        SCORED_FILES,
        embedder=LabelledEmbedder(),
    )
    first = searcher.list_targets(query="anything", limit=2)
    assert [row["score"] for row in first["targets"]] == pytest.approx([0.9, 0.8])
    cursor = first["next_cursor"]
    assert cursor is not None

    (tmp_path / "alpha" / "docs" / "f.md").write_text(
        "# F\n\nbody f\n", encoding="utf-8"
    )
    write_taxonomy_overrides(
        tmp_path, {**SCORED_OVERRIDES, "f.md": ["dom:one@1"]}
    )
    searcher.index_corpus("alpha")

    after = searcher.list_targets(query="anything", limit=200)
    new_row = next(
        row for row in after["targets"] if row["descriptor"].endswith("f.md")
    )
    assert after["total"] == 6
    assert new_row["score"] == pytest.approx(1.0)
    assert new_row["score"] > first["targets"][-1]["score"]

    with pytest.raises(DiscoveryError) as excinfo:
        searcher.list_targets(query="anything", limit=2, cursor=cursor)
    print(
        f"total {first['total']} -> {after['total']};"
        f" new score {new_row['score']:.2f} > cursor position"
        f" {first['targets'][-1]['score']:.2f}; refused:"
        f" {excinfo.value.code} {excinfo.value.message}"
    )
    assert excinfo.value.code == "invalid_argument"
    assert "cursor does not continue this call" in excinfo.value.message


def test_a_page_is_refused_when_an_assignment_moves_between_pages(tmp_path):
    """F1 — a row whose score moved must not be served twice.

    ``b.md`` is assigned ``dom:eight@1`` (score ``0.8``) on page 1; one override
    edit moves it to ``dom:tenth@1`` (``0.1``) and one index run lands. Its new
    position is *below* page 1's cursor, so the old skip loop would emit it
    again (adjudication F1b). The stale cursor must be refused.
    """
    searcher = build_taxonomy_corpus(
        tmp_path,
        SCORED_TAXONOMY,
        SCORED_OVERRIDES,
        SCORED_FILES,
        embedder=LabelledEmbedder(),
    )
    first = searcher.list_targets(query="anything", limit=2)
    cursor = first["next_cursor"]
    assert cursor is not None
    assert first["targets"][-1]["descriptor"].endswith("b.md")

    write_taxonomy_overrides(
        tmp_path, {**SCORED_OVERRIDES, "b.md": ["dom:tenth@1"]}
    )
    searcher.index_corpus("alpha")

    moved = next(
        row
        for row in searcher.list_targets(query="anything", limit=200)["targets"]
        if row["descriptor"].endswith("b.md")
    )
    assert moved["score"] == pytest.approx(0.1)
    assert moved["score"] < first["targets"][-1]["score"]

    with pytest.raises(DiscoveryError) as excinfo:
        searcher.list_targets(query="anything", limit=2, cursor=cursor)
    print(
        f"b.md moved {first['targets'][-1]['score']:.2f} -> {moved['score']:.2f};"
        f" refused: {excinfo.value.code} {excinfo.value.message}"
    )
    assert excinfo.value.code == "invalid_argument"
    assert "cursor does not continue this call" in excinfo.value.message


def test_dom_unknown_selects_a_stored_assignment_only(tmp_path, monkeypatch):
    """F2 — the reserved ``default`` report is not an assignment.

    Two documents share the active taxonomy's reserved id ``dom:unknown@1``:
    ``bare.md`` has **no** stored list, so its row carries the synthesized
    ``default`` report, and ``authored.md`` holds that id as a stored entry.
    A ``domains`` filter names the id once and must keep only the authored one.

    The override loader refuses to author the reserved id, so the stored entry
    is injected into the document record — the read path is what is under test,
    and a record that already carries the id is exactly "genuinely authored".
    """
    searcher = build_taxonomy_corpus(
        tmp_path,
        THREE_DOMAINS,
        {"ops.md": ["dom:ops@1"]},
        {
            "authored.md": "# Authored\n\nbody\n",
            "ops.md": "# Ops\n\nbody\n",
            "bare.md": "# Bare\n\nbody\n",
        },
    )
    index = searcher.corpora["alpha"]
    handle = next(
        name
        for name, entry in index.target_snapshot()["documents"].items()
        if entry["path"].endswith("authored.md")
    )
    original = CorpusIndex._load_document_records

    def with_authored_domains(corpus_index):
        records = original(corpus_index)
        if handle in records:
            records = dict(records)
            records[handle] = {
                **records[handle],
                "domains": [
                    {
                        "id": "dom:unknown@1",
                        "provenance": "authored",
                        "confidence": None,
                        "taxonomy_version": 1,
                        "assigned_at_unix": 1798347871,
                    }
                ],
            }
        return records

    monkeypatch.setattr(
        CorpusIndex, "_load_document_records", with_authored_domains
    )

    rows = {
        Path(row["descriptor"].split(":", 1)[1]).name: row
        for row in searcher.list_targets(limit=200)["targets"]
    }
    # Both rows carry the id; only one carries it as an assignment.
    assert rows["bare.md"]["domains"] == [
        {"id": "dom:unknown@1", "provenance": "default"}
    ]
    assert [entry["provenance"] for entry in rows["authored.md"]["domains"]] == [
        "authored"
    ]

    filtered = searcher.list_targets(domains=["dom:unknown@1"])
    print(
        f"filter dom:unknown@1 -> {filtered['total']}:"
        f" {[row['descriptor'] for row in filtered['targets']]}"
    )
    assert filtered["total"] == 1
    assert filtered["targets"][0]["descriptor"].endswith("authored.md")
    assert not filtered["targets"][0]["descriptor"].endswith("bare.md")


def test_unknown_corpus_keeps_the_legacy_envelope(tmp_path, monkeypatch, capsys):
    """F3 — the note's :587-589 sentence governs; the code moved, not the note.

    ``list_targets`` answers an unknown corpus with the legacy
    ``corpus not found: <name>`` string and **no** ``error_code``, exactly as
    ``list_documents`` always has; every other refusal stays structured.
    """
    searcher, _ = deployment(tmp_path)
    server = make_server(searcher)

    targets = call(server, corpus="nope")
    documents = server._handle_tool_call(
        {"name": "list_documents", "arguments": {"corpus": "nope"}}
    )
    assert searcher.list_targets(corpus="nope") == {
        "error": "corpus not found: nope"
    }
    assert targets["isError"] is True
    assert targets["content"][0]["text"] == "corpus not found: nope"
    assert documents["content"][0]["text"] == "corpus not found: nope"
    for result in (targets, documents):
        with pytest.raises(ValueError):
            json.loads(result["content"][0]["text"])

    cli = cli_searcher(monkeypatch, searcher)
    with pytest.raises(SystemExit) as excinfo:
        cli.cmd_list_targets(
            cli.build_parser().parse_args(["list-targets", "--corpus", "nope"])
        )
    captured = capsys.readouterr()
    print(targets, documents)
    print(excinfo.value.code, repr(captured.out), captured.err.strip())
    assert excinfo.value.code == 1
    assert captured.out == ""
    assert "corpus not found: nope" in captured.err


def test_min_score_keeps_a_row_exactly_at_the_threshold(tmp_path):
    """F10 — the floor is inclusive, pinned at the boundary itself.

    With no taxonomy every candidate scores ``0.0``, so ``min_score=0.0`` is
    exactly the threshold: ``>=`` keeps all five rows where ``>`` would drop
    them all, and one step above drops them. The old ``±1e9`` cases could not
    tell the two comparisons apart.
    """
    searcher, _ = deployment(tmp_path, corpora=[("alpha", FIVE)])
    server = make_server(searcher)

    at_threshold = body(call(server, query="anything", min_score=0.0))
    above = body(call(server, query="anything", min_score=1e-12))
    assert {row["score"] for row in at_threshold["targets"]} == {0.0}
    print(
        f"floor 0.0 -> {at_threshold['total']} rows;"
        f" floor 1e-12 -> {above['total']} rows"
    )
    assert at_threshold["total"] == 5
    assert above["total"] == 0
