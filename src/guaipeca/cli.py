"""CLI for Guaipeca.

Commands:
  guaipeca index [corpus] [--force]   Index a corpus or all
  guaipeca search "query" [--top-k N] [--corpora name1,name2]
  guaipeca status                      Show index stats
  guaipeca serve [--transport stdio|http|both] [--port N]
  guaipeca ui [--port 8091]           Start the read-only browser UI
  guaipeca get-chunk <chunk_id>        Retrieve full chunk text
  guaipeca get-document --corpus C --path P   Retrieve full document text
  guaipeca list-documents [corpus]     List indexed documents
  guaipeca list-targets [--query Q]    List target ids (optionally ranked)
  guaipeca list-folders                List upload-enabled corpora
  guaipeca get-toc --corpus C [--document P]  Show table of contents
  guaipeca upload --corpus C <file>    Upload a file for indexing
  guaipeca delete --corpus C <filename>  Delete a file and re-index
  guaipeca uploads-status --corpus C [--json]  Show upload manifest status
  guaipeca uploads-prune --corpus C [--apply] [--json]  Prune stale manifest entries
  guaipeca uploads-adopt --corpus C (--from-index | --all) [--apply] [--json]
                                       Adopt pre-existing files into the manifest
  guaipeca config set <section.key> <value> [--dry-run]
                                        Replace the value of an existing config key
  guaipeca config validate             Check the config and print every failure
  guaipeca config get <section.key>    Print an effective config value
  guaipeca --check-model              Check/download embedding model

The MCP server exposes the same read/write capabilities as tools; the CLI
subcommands intentionally mirror them one-for-one (except ``serve``, ``config``
and ``ui``, which are CLI-only). See ``MCP_TOOL_TO_CLI`` below for the mapping.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import yaml

from . import __version__, config_cli
from .config import GuaipecaConfig, _read_config_text
from .config_editor import write_config_value
from .discovery import DiscoveryError

DEFAULT_CONFIG_PATHS = [
    "~/.guaipeca/guaipeca.yaml",
    "./guaipeca.yaml",
    "./config/guaipeca.yaml",
]


# The bundled sample ships with placeholder corpus paths (/path/to/your/docs).
# A user who copies the sample to ~/.guaipeca/ and never edits it gets an index
# run that can only ever produce nothing. Detected by file CONTENT, not by which
# DEFAULT_CONFIG_PATHS entry matched: a path check would also fire for a user
# who deliberately keeps ./guaipeca.yaml, and would MISS the user who copied the
# sample to ~/.guaipeca/ and never edited it - the actual reported case (#30).
#
# Every ``corpora[].path`` in the shipped sample lives under the prefix below.
# It is the marker of last resort: the wheel and the container image ship no
# ``config/`` (issue #183), so the content comparison cannot find its reference
# and used to disable the guard silently. The prefix is an RFC-2606-style
# documentation path, not a directory anyone creates, so a real corpus under it
# is not a case worth trading the guard for.
SAMPLE_PLACEHOLDER_PREFIX = "/path/to/your/"


def _placeholder_corpus_paths(path: str) -> list[str]:
    """Corpora in *path* whose ``path`` is still a sample placeholder.

    Reads through :func:`config._read_config_text` so a UTF-8 BOM or a cp1252
    save decodes exactly as the rest of the loader decodes it; opening the file
    with plain UTF-8 here would make such a sample silently stop being
    recognised, which is the failure this issue is about.

    The read is ``warn=False``. Every caller of this function runs after the
    file was already loaded once through the same cascade (``from_yaml`` or
    ``decode_config``), which is where the user-visible encoding warning comes
    from; a second loud read would print "is not UTF-8; decoded as cp1252"
    twice per command. The quiet read decodes identically, so the marker check
    is no weaker.

    Returns ``[]`` for anything that is not a config this guard can judge:
    unreadable file, malformed YAML, ``corpora`` that is not a list, entries
    that are not mappings, a missing or non-string ``path``. This runs on every
    command, and ``config set`` exists to repair files that would fail a strict
    load, so no shape may raise from here.
    """
    try:
        data = yaml.safe_load(_read_config_text(path, warn=False))
    except (OSError, ValueError, yaml.YAMLError):
        return []
    if not isinstance(data, dict):
        return []
    corpora = data.get("corpora")
    if not isinstance(corpora, list):
        return []
    found = []
    for entry in corpora:
        if not isinstance(entry, dict):
            continue
        corpus_path = entry.get("path")
        if isinstance(corpus_path, str) and corpus_path.startswith(SAMPLE_PLACEHOLDER_PREFIX):
            found.append(corpus_path)
    return found


def _is_unedited_sample(path: str) -> bool:
    """True if *path* is the unedited sample config.

    Two checks, cheapest first:

    1. Byte-identical to the sample in a source checkout's ``config/``. This is
       exact and catches an edited-in-an-invisible-way copy, so it stays first.
    2. Any ``corpora[].path`` still under :data:`SAMPLE_PLACEHOLDER_PREFIX`.
       The fallback for installed packages and the container image, where
       ``config/`` is not shipped and check 1 cannot find its reference.

    Returns False whenever the file cannot be read, is malformed YAML, or has no
    placeholder path: a missing reference or a broken file must never turn into
    a crash on every command, and never into a refusal to load.

    Whether a *detected* sample is refused is the caller's decision, not this
    function's: ``_load_config`` warns, ``cmd_index`` escalates to exit 2.
    """
    try:
        sample = Path(__file__).resolve().parents[2] / "config" / "guaipeca.yaml"
        with open(path, "rb") as f:
            actual = f.read()
        with open(sample, "rb") as f:
            reference = f.read()
        if actual == reference:
            return True
    except (OSError, ValueError):
        pass
    return bool(_placeholder_corpus_paths(path))


def _find_missing_corpora(config: GuaipecaConfig, names: list[str]) -> list:
    """Corpus configs (from *names*) whose configured path is not a directory.

    Checked before any indexing work so a typo in the config is reported as a
    configuration error naming the fix, rather than as an index that "produced
    0 files" - which looks like an empty folder and not like a mistake.
    """
    missing = []
    for name in names:
        corpus = config.get_corpus(name)
        if corpus is not None and not os.path.isdir(corpus.path):
            missing.append(corpus)
    return missing


# ---- CLI/MCP parity registry ------------------------------------------------
# Maps every MCP tool name to its CLI subcommand. ``tests/test_cli_mcp_parity.py``
# asserts these stay in sync, so adding an MCP tool (or renaming one) without a
# matching CLI command fails CI.
MCP_TOOL_TO_CLI = {
    "search": "search",
    "index": "index",
    "status": "status",
    "get_chunk": "get-chunk",
    "get_document": "get-document",
    "list_documents": "list-documents",
    "list_targets": "list-targets",
    "list_folders": "list-folders",
    "get_toc": "get-toc",
    "upload": "upload",
    "delete": "delete",
    "uploads_status": "uploads-status",
    "uploads_prune": "uploads-prune",
    "uploads_adopt": "uploads-adopt",
}

# Maps every property of the MCP ``search`` inputSchema to the argparse dest it
# corresponds to on the CLI ``search`` subcommand.
SEARCH_PROP_TO_CLI_DEST = {
    "query": "query",
    "top_k": "top_k",
    "corpora": "corpora",
    "hybrid": "hybrid",
    "return_mode": "return_mode",
    "max_chars": "max_chars",
    "section_mode": "section_mode",
    "section_filter": "section_filter",
    "max_distance": "max_distance",
    "targets": "targets",
    "domains": "domains",
}


def _find_config(explicit: str | None = None) -> str:
    """Find the config file to use."""
    if explicit:
        path = os.path.expanduser(explicit)
        if not os.path.isfile(path):
            print(f"Error: config file not found: {path}", file=sys.stderr)
            sys.exit(1)
        return path

    for candidate in DEFAULT_CONFIG_PATHS:
        path = os.path.expanduser(candidate)
        if os.path.isfile(path):
            return path

    print("Error: no config file found. Create one at ~/.guaipeca/guaipeca.yaml", file=sys.stderr)
    sys.exit(1)


def _load_config(
    explicit: str | None = None, transport: str | None = None
) -> GuaipecaConfig:
    """Load config and print warnings."""
    path = _find_config(explicit)
    try:
        config = GuaipecaConfig.from_yaml(path, transport=transport)
    except ValueError as exc:
        # A ValueError from the loader: a type violation, an empty file, or a
        # file that cannot be read/decoded. The message is validate's own
        # Error: line.
        print(f"Error: {exc}", file=sys.stderr)
        print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
        sys.exit(1)
    except (KeyError, yaml.YAMLError, TypeError, AttributeError, RecursionError) as exc:
        # A structurally broken file raises something other than ValueError.
        # Without this every caller printed a traceback; config_cli.decode_detail
        # renders the same value-free one-liner `config validate` shows.
        print(
            f"Error: could not load config: {config_cli.decode_detail(exc)}",
            file=sys.stderr,
        )
        print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
        sys.exit(1)
    # The verdict travels on the config object because cmd_index needs to
    # escalate this warning to a refusal, and main() never sees the resolved
    # path. from_yaml() cannot know it: only the caller knows which file won.
    #
    # An explicit --config does not exempt the file (issue #183). It used to: the
    # premise was that naming a path is a deliberate act, so refusing it would
    # override the user's intent. That premise does not hold for the container,
    # whose ENTRYPOINT names /data/config/guaipeca.yaml (Dockerfile) - the path
    # is named by the image, not by a person - and the guard cannot tell those
    # two apart once it has only a path. An unedited sample is refused either
    # way; only the advice below differs.
    sample_placeholders = _placeholder_corpus_paths(path)
    config._sample_placeholders = sample_placeholders
    config._is_sample_config = _is_unedited_sample(path)
    if config._is_sample_config:
        if explicit is None:
            # Point at the file the user is *supposed* to create, not at the
            # bundled sample they accidentally landed on: telling them to edit
            # the repo's own config/ sample is advice that silently does nothing
            # after the next `git pull`.
            print(
                "Warning: using the bundled sample config - corpus paths are "
                "placeholders. Copy it to ~/.guaipeca/guaipeca.yaml and set real paths.",
                file=sys.stderr,
            )
        else:
            # Copying is the wrong advice here: the user named this file and it
            # exists (in the container, /data/config is the only config).
            print(
                f"Warning: {path} is the unmodified sample config - corpus paths "
                "are placeholders. Edit it to point at your real folders.",
                file=sys.stderr,
            )
    warnings = config.validate()
    for w in warnings:
        print(f"Warning: {w}", file=sys.stderr)
    return config


def _create_services(config: GuaipecaConfig):
    """Create converter, embedder, and searcher from config.

    Shared helper to avoid duplicated service initialization across CLI commands.
    """
    from . import services

    converter = services.build_converter(config)
    embedder = services.build_embedder(config)
    searcher = services.build_searcher(config, embedder, converter)
    return converter, embedder, searcher


def _print_json(result: dict) -> None:
    """Print a result dict as pretty JSON (matches MCP tool content)."""
    print(json.dumps(result, indent=2, ensure_ascii=False))


def _emit(result: dict) -> None:
    """Print a result, exiting non-zero on an error payload."""
    if isinstance(result, dict) and result.get("error"):
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)
    _print_json(result)


def _corpus_errors(result: dict) -> list[str]:
    """Per-corpus error strings inside an aggregated index result.

    ``index_corpus("all")`` returns ``{"corpora": [...]}`` and each entry may
    carry ``error`` (lock contention, unusable lock file). Those are real
    failures, but they sit below the top-level key ``_emit`` inspects, so a run
    whose corpus was skipped for a lock reported success in both output modes.
    Returned rather than printed so the JSON and human paths cannot drift apart.
    """
    if not isinstance(result, dict):
        return []
    return [
        str(entry["error"])
        for entry in result.get("corpora") or []
        if isinstance(entry, dict) and entry.get("error")
    ]


def _print_index_stats(stats: dict) -> None:
    """Print one corpus's index stats (per-corpus dict shape)."""
    print(f"\n[{stats['corpus']}]")
    print(f"  Files indexed: {stats['files_indexed']}")
    print(f"  Chunks created: {stats['chunks_created']}")
    print(f"  Files skipped: {stats['files_skipped']}")
    print(f"  Duration: {stats['duration_ms']}ms")
    # AC6: say which generation was published, and what it replaced. Runs that
    # predate the generation layout (or a stub) simply omit the keys.
    if "generation" in stats:
        published = stats.get("generation") or "none"
        previous = stats.get("previous_generation") or "none"
        print(f"  Published generation: {published} (previous: {previous})")
    if stats["errors"]:
        print(f"  Errors: {len(stats['errors'])}")
        for err in stats["errors"]:
            print(f"    - {err['file']}: {err['error']}")


def cmd_index(args):
    """Index corpora."""
    config = _load_config(args.config)
    config_path = _find_config(args.config)

    # exit 2, not 1: 1 already means "an index run returned an error result".
    # A distinct code lets a script tell "misconfigured" from "index failed".
    if getattr(config, "_is_sample_config", False):
        # Name the placeholder that was *found*: a hardcoded /path/to/your/docs
        # would mislead anyone whose entry differs, and the marker check
        # accepts any path under the prefix. Read from what _load_config already
        # recorded rather than re-reading the file: a third read would reopen a
        # TOCTOU window between the verdict and the message that quotes it.
        found = getattr(config, "_sample_placeholders", [])
        placeholder = ", ".join(found) if found else SAMPLE_PLACEHOLDER_PREFIX
        print(
            "Error: refusing to index with the unmodified sample config - corpus paths "
            f"are placeholders ({placeholder}).\n"
            f"Edit {config_path}, then retry. Run 'guaipeca config validate' to see "
            "every other problem in one pass.",
            file=sys.stderr,
        )
        sys.exit(2)

    corpus = args.corpus or "all"
    if corpus == "all":
        requested = [c.name for c in config.corpora]
    else:
        requested = [corpus]

    # A nonexistent path also reports files_indexed == 0, so it has to be ruled
    # out BEFORE "0 files" is interpreted: otherwise a typo is reported as an
    # empty folder with exit 0, which is exactly the silent failure of issue #30.
    # Every missing path is collected first: one bad entry should not hide the
    # rest while the user is already editing the file.
    missing = _find_missing_corpora(config, requested)
    if missing:
        for c in missing:
            print(f"Error: corpus '{c.name}': path does not exist: {c.path}", file=sys.stderr)
        print(f"Fix: edit paths in {config_path}", file=sys.stderr)
        sys.exit(1)

    _, _, searcher = _create_services(config)
    result = searcher.index_corpus(corpus_name=corpus, force=args.force)

    # A per-corpus failure inside an aggregated result is a failure, not a
    # partial success: check it before either output path so they agree.
    per_corpus_errors = _corpus_errors(result)
    if per_corpus_errors:
        for message in per_corpus_errors:
            print(f"Error: {message}", file=sys.stderr)
        print(f"Error: {len(per_corpus_errors)} corpus(es) were not indexed", file=sys.stderr)
        sys.exit(1)

    if args.json:
        # The sample-config (exit 2) and missing-corpus (exit 1) guards above
        # already ran as plain-text stderr; only a real index result reaches
        # here. _emit exits 1 on an error payload and prints the stats as JSON.
        _emit(result)
        return

    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)
    elif "corpora" in result:
        for stats in result["corpora"]:
            # A per-corpus failure dict has no files_indexed/chunks_created
            # keys; printing it unguarded raised KeyError and tracebacked
            # exactly when the error was meant to be made visible.
            if stats.get("error"):
                print(f"Error: {stats['error']}", file=sys.stderr)
                continue
            _print_index_stats(stats)
            _warn_if_nothing_matched(stats)
    else:
        _print_index_stats(result)
        _warn_if_nothing_matched(result)


def _warn_if_nothing_matched(stats: dict) -> None:
    """Warn when an existing corpus produced no work at all.

    files_skipped > 0 is an incremental re-index with nothing changed: a
    success, and deliberately silent. Only 0 indexed AND 0 skipped means the
    extension filter matched nothing - the folder exists but the files in it
    are not ones this corpus is configured to read.

    **The exit code now depends on what was already published** (guaipeca#193,
    H2). A never-built corpus keeps exit 0: nothing is broken, but the user must
    not be told a corpus is indexed when it is empty. A corpus whose live
    generation holds chunks is a different case: the empty scan means the path
    is wrong or unmounted, and publishing would destroy a good index, so the
    builder refuses before the pointer moves and ``cmd_index`` exits 1 on the
    error result. Deliberately empty corpora and ``--force`` over a genuinely
    emptied folder still publish, and still exit 0.

    Errors take precedence. A run where every file failed to convert also
    reports 0 indexed and 0 skipped, and calling that "0 files matched" blames
    the extension filter for what is actually a broken dependency or an
    unreadable file. The per-file errors are already printed by the caller;
    this stays quiet so the message does not contradict them.
    """
    if stats.get("errors"):
        return
    if stats["files_indexed"] == 0 and stats["files_skipped"] == 0:
        print(
            f"Warning: corpus '{stats['corpus']}': 0 files matched - nothing indexed",
            file=sys.stderr,
        )


def cmd_search(args):
    """Search corpora."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    corpora = args.corpora.split(",") if args.corpora else None
    result = searcher.search(
        args.query,
        top_k=args.top_k,
        corpora=corpora,
        hybrid=args.hybrid if args.hybrid else None,
        return_mode=args.return_mode,
        max_chars=args.max_chars,
        section_mode=args.section_mode,
        section_filter=args.section_filter,
        max_distance=args.max_distance,
        targets=args.targets.split(",") if args.targets else None,
        domains=args.domains.split(",") if args.domains else None,
    )

    if args.json:
        # _emit exits 1 on an error payload (stderr, empty stdout) and prints
        # the same JSON document the MCP search tool returns on success.
        _emit(result)
        return

    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)

    print(f"\nQuery: {result['query']}")
    print(f"Results: {result['total']}")
    if result.get("filtered_by_distance") is not None:
        print(f"Filtered by max_distance: {result['filtered_by_distance']}")
    if result.get("max_distance_applied"):
        # Empty results under an active floor are a success, not a failure:
        # say so, or the user will look for a broken index.
        print("Relevance floor applied: no chunk met max_distance")
    if result.get('hybrid'):
        print("Mode: hybrid (BM25 + FAISS)")
    if result.get('section_mode'):
        print("Mode: sections")
    elif result.get('section_filter'):
        print(f"Section filter: {result['section_filter']}")
    elif result.get('return_mode'):
        print(f"Return mode: {result['return_mode']}")
    print()

    if result.get("section_mode"):
        # Results are aggregated sections (section_mode=True): each has full text.
        for i, r in enumerate(result["results"], 1):
            label = r.get("heading") or " ".join(r.get("text", "")[:80].split())
            print(f"  {i}. [{r['corpus']}] {label}")
            print(f"     Location: {r.get('location', '')}")
            print(f"     Chunks: {r.get('chunk_count', 0)}")
            print(f"     Score: {r['score']:.4f}")
            print()
            print(r.get("text", ""))
            print()
    elif result.get("return_mode") == "documents":
        # Results are whole documents: each carries full text.
        for i, r in enumerate(result["results"], 1):
            print(
                f"  {i}. [{r['corpus']}] {r.get('filename', '')}"
                f"  ({r.get('char_count', 0)} chars, {r.get('matched_chunks', 0)} matching chunks)"
            )
            print(f"     Path: {r.get('source_path', '')}")
            print(f"     Topic: {r.get('topic', '')}")
            print(f"     Score: {r['score']:.4f}")
            print()
            print(r.get("text", ""))
            print()
    else:
        # Chunk-shaped results (chunks mode, or section_filter).
        for i, r in enumerate(result["results"], 1):
            print(f"  {i}. [{r['corpus']}] {r['summary']}")
            print(f"     Location: {r['location']}")
            print(f"     Topic: {r['topic']}")
            print(f"     Score: {r['score']:.4f}")
            print(f"     Chunk ID: {r['chunk_id']}")
            print()


def cmd_status(args):
    """Show corpus status."""
    # Built through the factory, which resolves the classes at call time, so
    # tests that replace guaipeca.embedding.EmbeddingService or
    # guaipeca.search.Searcher wholesale still reach the construction
    # (tests/test_install_guards.py pins the read-side warning without loading a
    # model). No converter: Searcher substitutes its cacheless default.
    from . import services

    config = _load_config(args.config)

    embedder = services.build_embedder(config)
    searcher = services.build_searcher(config, embedder)

    status = searcher.status
    if args.json:
        _emit(status)
        return
    print("\nGuaipeca Status")
    print(f"  Embedding model: {status['embedding_model']}")
    print(f"  Dimensions: {status['dimensions']}")
    print(f"  Hybrid search: {'enabled' if status.get('hybrid_enabled') else 'disabled'}")
    global_floor = status.get("max_distance")
    print(
        "  Global max distance: "
        + ("disabled" if global_floor is None else f"{global_floor:g} (1 - cosine)")
    )
    print("\n  Corpora:")
    for c in status["corpora"]:
        print(f"    [{c['corpus']}]")
        print(f"      Total chunks: {c['total_chunks']}")
        print(f"      Total vectors: {c['total_vectors']}")
        print(f"      Files tracked: {c['files_tracked']}")
        # BM25 state is what actually distinguishes a healthy hybrid corpus from
        # one silently running dense-only. Reported by searcher.status and by the
        # MCP status tool; omitting it here made the CLI and MCP disagree.
        bm25 = "available" if c.get("bm25_available") else "unavailable"
        print(f"      BM25 index: {bm25}")
        # The active relevance floor: a missing result should be attributable to
        # filtering here rather than blamed on a broken index.
        floor = c.get("max_distance")
        floor_text = "disabled" if floor is None else f"{floor:g} (1 - cosine)"
        print(f"      Max distance: {floor_text}")
    print()


_CONFIG_VALIDATE_HINT = (
    "Run 'guaipeca config validate' to check the configuration."
)


def cmd_serve(args):
    """Start MCP server."""
    config = _load_config(args.config, transport=args.transport)

    # CLI overrides config
    transport = args.transport or config.server.transport
    port = args.port or config.server.port
    host = config.server.host

    # Refuse a public bind with no auth before doing any expensive setup: the
    # server constructor loads the embedding model (~3s), which is wasted work
    # when the process is about to exit. The check only applies to transports
    # that actually open a socket: stdio talks over stdin/stdout, so a
    # non-loopback host there exposes nothing and must not block startup.
    from .mcp_sdk.http import (
        _allowed_origin_patterns,
        _check_bind_exposure,
        _validate_allowed_hosts,
    )
    from .mcp_server import GuaipecaMCPServer

    if transport in ("http", "both"):
        try:
            _check_bind_exposure(host, config.server.auth_token)
            # #74: validate the origin allowlist in the same pre-construction
            # pass: a "*" entry raises ValueError from _allowed_origin_patterns,
            # and the server constructor's ~3s embedding-model load would be
            # wasted work before the process exits. serve() validates the same
            # list again as the last line of defence for direct callers.
            _allowed_origin_patterns(config.server.allowed_origins)
            # #59: validate the host allowlist in the same pre-construction
            # pass: a "*" that is not a trailing ":*" (or a scheme) raises
            # ValueError from _validate_allowed_hosts, and the embedding-model
            # load would be wasted before the process exits. serve() validates
            # the same list again as the last line of defence for direct callers.
            _validate_allowed_hosts(config.server.allowed_hosts)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
            sys.exit(1)

    server = GuaipecaMCPServer(config)
    server.run(transport=transport, host=host, port=port)


def cmd_ui(args):
    """Start the read-only browser UI."""
    config = _load_config(args.config)

    port = args.port if args.port is not None else config.ui.port
    host = config.ui.host
    token = config.effective_ui_auth_token

    # Refuse a public UI bind before constructing the embedder or loading an
    # index; the UI opens a socket regardless of server.transport, so this
    # check is unconditional.
    from .mcp_sdk.http import (
        _check_bind_exposure_and_announce,
        _validate_allowed_hosts,
    )

    try:
        _check_bind_exposure_and_announce(
            host,
            token,
            announce=False,
            section="ui",
            env_var="GUAIPECA_UI_AUTH_TOKEN",
        )
        _validate_allowed_hosts(config.ui.allowed_hosts, key="ui.allowed_hosts")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
        sys.exit(1)

    # Imported here, not at module scope: importing guaipeca.cli must not pull
    # in Starlette, Jinja2 or guaipeca.ui (tests/test_lazy_imports.py).
    from .ui.app import run_ui

    run_ui(config, host=host, port=port)


def cmd_get_chunk(args):
    """Retrieve the full text of a chunk by chunk_id (mirrors MCP get_chunk)."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    result = searcher.get_chunk(args.chunk_id)
    if result is None:
        print(f"Error: Chunk not found: {args.chunk_id}", file=sys.stderr)
        sys.exit(1)
    _print_json(result)


def cmd_get_document(args):
    """Retrieve the full converted text of a document (mirrors MCP get_document)."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    result = searcher.get_document(args.corpus, args.path)
    if result is None:
        print(
            f"Error: Document not found: {args.path} in corpus {args.corpus}",
            file=sys.stderr,
        )
        sys.exit(1)
    _print_json(result)


def cmd_list_documents(args):
    """List indexed documents in a corpus, or all corpora (mirrors MCP list_documents)."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    _emit(searcher.list_documents(corpus=args.corpus))


def cmd_list_targets(args):
    """List target ids, optionally ranked (mirrors MCP list_targets)."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    corpus = args.corpus if args.corpus is not None else args.corpus_arg
    try:
        result = searcher.list_targets(
            corpus=corpus,
            kind=args.kind,
            domains=args.domains,
            include_stale=args.include_stale,
            limit=args.limit,
            cursor=args.cursor,
            query=args.query,
            min_score=args.min_score,
        )
    except DiscoveryError as exc:
        # docs/CLI.md:44-45's stream contract, through the same helper as every
        # sibling verb: the message goes to stderr and stdout stays empty, so a
        # pipe into jq sees nothing rather than an error document. The
        # structured body remains the MCP side's contract.
        _emit(exc.payload())

    if result.get("error"):
        # The legacy unknown-corpus shape is returned, not raised (note §5.6,
        # :587-589); it is still an error payload, so it leaves through the
        # same stderr-and-exit-1 path as a refusal.
        _emit(result)

    if args.json:
        _print_json(result)
        return

    print(f"\nTargets: {result['total']}")
    if result["taxonomy_version"] is not None:
        print(f"Taxonomy version: {result['taxonomy_version']}")
    if args.query is not None:
        match = result["match"]
        if match["no_match"]:
            print("No target matched the filters")
        elif match["ambiguous"]:
            print(
                "Ambiguous: "
                f"{len(match['candidates'])} candidates tie on the top score"
            )
    print()
    for row in result["targets"]:
        line = f"  [{row['kind']}] {row['target_id']}"
        if "score" in row:
            line += f"  score {row['score']:.4f}"
        print(line)
        print(f"     Descriptor: {row['descriptor']}")
        print(f"     State: {row['state']}")
        if row["domains"]:
            labels = ", ".join(entry["id"] for entry in row["domains"])
            print(f"     Domains: {labels}")
        if row.get("reasons"):
            for reason in row["reasons"]:
                print(
                    f"     Reason: {reason['label']} "
                    f"({reason['score']:.4f})"
                )
        print()
    if result["next_cursor"]:
        print(f"Next cursor: {result['next_cursor']}")


def cmd_list_folders(args):
    """List upload-enabled corpora (mirrors MCP list_folders)."""
    from .uploads import list_upload_folders

    config = _load_config(args.config)
    _print_json(list_upload_folders(config))


def cmd_get_toc(args):
    """Show the table of contents for a corpus or document (mirrors MCP get_toc)."""
    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    _emit(searcher.get_toc(corpus=args.corpus, document=args.document))


def cmd_upload(args):
    """Upload a local file to a corpus and index it (mirrors MCP upload)."""
    import os

    from .uploads import save_upload

    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    file_path = Path(os.path.expanduser(args.file))
    if not file_path.is_file():
        print(f"Error: file not found: {file_path}", file=sys.stderr)
        sys.exit(1)

    content = file_path.read_bytes()
    result = save_upload(
        config,
        args.corpus,
        file_path.name,
        content,
        do_index=not args.no_index,
        searcher=searcher,
    )
    _emit(result)


def cmd_delete(args):
    """Delete a file from a corpus and re-index (mirrors MCP delete)."""
    from .uploads import delete_upload

    config = _load_config(args.config)
    _, _, searcher = _create_services(config)

    result = delete_upload(
        config,
        args.corpus,
        args.filename,
        do_index=not args.no_index,
        searcher=searcher,
    )
    _emit(result)


def cmd_uploads_status(args):
    """Show the upload-manifest status for a corpus (mirrors MCP uploads_status)."""
    from .uploads import manifest_status

    config = _load_config(args.config)

    result = manifest_status(config, args.corpus)
    if args.json:
        _emit(result)
        return

    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)

    print(f"\nUpload manifest: corpus '{result['corpus']}'")
    print(f"  Tracked files: {result['tracked']}")
    if result["drifted"]:
        print(f"  Drifted: {len(result['drifted'])}")
        for d in result["drifted"]:
            print(f"    - {d['filename']} (expected {d['expected']}, found {d['actual']})")
    else:
        print("  Drifted: 0")
    if result["orphan_files"]:
        print(f"  Orphan files (never uploaded via the server): {len(result['orphan_files'])}")
        for name in result["orphan_files"]:
            print(f"    - {name}")
    else:
        print("  Orphan files: 0")
    if result["missing_files"]:
        print(f"  Manifest entries with no file: {len(result['missing_files'])}")
        for name in result["missing_files"]:
            print(f"    - {name}")
    else:
        print("  Manifest entries with no file: 0")
    print()


def cmd_uploads_prune(args):
    """Remove stale upload-manifest entries (mirrors MCP uploads_prune)."""
    from .uploads import prune_orphans

    config = _load_config(args.config)

    result = prune_orphans(config, args.corpus, apply=args.apply)
    if args.json:
        _emit(result)
        return

    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)

    mode = "dry run" if result["dry_run"] else "applied"
    print(f"\nPrune stale manifest entries: corpus '{result['corpus']}' ({mode})")
    if result["would_remove"]:
        print(f"  Stale entries: {len(result['would_remove'])}")
        for name in result["would_remove"]:
            print(f"    - {name}")
    else:
        print("  Stale entries: 0")
    if result["removed"]:
        print(f"  Removed: {len(result['removed'])}")
        for name in result["removed"]:
            print(f"    - {name}")
    print()


def cmd_uploads_adopt(args):
    """Adopt pre-existing corpus files into the manifest (mirrors MCP uploads_adopt)."""
    from .uploads import adopt_uploads

    config = _load_config(args.config)
    source = "index" if args.from_index else "all"

    result = adopt_uploads(config, args.corpus, source, apply=args.apply)
    if args.json:
        _emit(result)
        return

    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)

    mode = "dry run" if result["dry_run"] else "applied"
    print(
        f"\nAdopt pre-existing files: corpus '{result['corpus']}' "
        f"(source: {result['source']}, {mode})"
    )
    if result["dry_run"]:
        names = result["would_adopt"]
        print(f"  Would adopt: {len(names)}")
    else:
        names = result["adopted"]
        print(f"  Adopted: {len(names)}")
    for name in names:
        print(f"    - {name}")

    checks = [
        ("skipped_existing", "Already tracked (not overwritten)"),
        ("skipped_drifted", "Drifted since indexing (not adopted)"),
        ("skipped_changed", "Changed during adoption (not adopted)"),
        ("skipped_missing", "Missing on disk"),
        ("skipped_outside", "Outside the corpus directory"),
        ("skipped_nested", "In a subdirectory (not addressable)"),
        (
            "skipped_non_absolute",
            "Index key is not absolute (make corpus.path absolute and reindex)",
        ),
        ("skipped_reserved", "Reserved names"),
        ("skipped_extension", "Extension not allowed"),
        ("unindexed", "Unindexed (run 'guaipeca index' to make searchable)"),
    ]
    for key, label in checks:
        items = result[key]
        if not items:
            continue
        print(f"  {label}: {len(items)}")
        for item in items:
            if isinstance(item, dict):
                print(
                    f"    - {item['filename']} "
                    f"(expected {item['expected']}, found {item['actual']})"
                )
            else:
                print(f"    - {item}")
    for note in result.get("notes", []):
        print(f"  Note: {note}")
    print()


def cmd_check_model(args):
    """Check if the embedding model is cached locally, download if needed."""
    config = _load_config(args.config)

    from . import services

    embedder = services.build_embedder(config)

    # Check if model is cached
    import os
    cache_dir = embedder.cache_dir
    if cache_dir and os.path.isdir(cache_dir):
        entries = os.listdir(cache_dir)
        if entries:
            print(f"✓ Model '{config.embedding.model}' is cached at {cache_dir}")
            print(f"  Cached entries: {', '.join(entries[:5])}")
        else:
            print(f"⚠ Model cache directory exists but is empty: {cache_dir}")
            print("  Attempting to download model...")
            _download_model(embedder)
    else:
        print(f"⚠ Model not cached. Cache dir: {cache_dir}")
        print("  Attempting to download model...")
        _download_model(embedder)


def _download_model(embedder):
    """Attempt to download/load the embedding model."""
    try:
        print(f"  Loading model '{embedder.model_name}'...")
        embedder.embed(["warmup"])
        print("✓ Model downloaded and loaded successfully!")
        print(f"  Cache: {embedder.cache_dir}")
    except Exception as e:
        print(f"✗ Failed to download model: {e}", file=sys.stderr)
        print("  Ensure you have network access and fastembed installed.", file=sys.stderr)
        sys.exit(1)


def _parse_config_value(raw: str):
    """Parse a ``config set`` value string into the Python value to write.

    Values are YAML scalars: ``9999`` is an int, ``1.5`` a float, ``true`` a
    bool, ``null``/``~`` None, and a quoted form stays a str — quote a value
    to force a string when YAML would otherwise read it as something else.
    The empty string is the empty string, never None (so
    ``set server.auth_token ''`` reaches the loader guard that refuses an
    empty token). Text carrying a real newline, carriage return, or a YAML
    line break (U+0085 NEL, U+2028, U+2029) is passed through as str so the
    editor refuses it with its one-line message. Mappings and sequences are
    passed through too; the editor already refuses composite values.

    A YAML parse failure becomes a fixed-text ValueError: parser text can
    quote a file value back, so it never reaches a refusal message.
    """
    if raw == "":
        return ""
    if any(ch in raw for ch in ("\n", "\r", "\u0085", "\u2028", "\u2029")):
        return raw
    try:
        return yaml.safe_load(raw)
    except (yaml.YAMLError, RecursionError):
        raise ValueError("value is not a valid YAML scalar") from None


def cmd_config_set(args):
    """Replace the value of an existing config key (issue #129).

    Replacement-only: the editor refuses an absent key, and the one
    whitelisted insertion is the commented ``# auth_token:`` sample line.
    The path is resolved with :func:`_find_config` and NOT strict-loaded
    first: ``set`` exists to repair files a strict load would refuse.
    """
    raw_key = args.key
    section, sep, key = raw_key.partition(".")
    # One fixed refusal line for both cases: echoing the raw key would make
    # a key carrying a line break a multi-line refusal, and the key can
    # carry file-adjacent text. A line break in either part (YAML line
    # breaks included) is refused here, before the editor ever sees it.
    if (not sep or not section or not key
            or any(ch in section or ch in key
                   for ch in ("\n", "\r", "\u0085", "\u2028", "\u2029"))):
        print("Error: key must be section.key", file=sys.stderr)
        sys.exit(1)
    try:
        value = _parse_config_value(args.value)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    path = _find_config(args.config)
    # server.auth_token and ui.auth_token are the two targets whose value may
    # never appear in output: neither the rendered value nor a diff (old or
    # new) is printed, on a real write or a dry run.
    is_token = key == "auth_token" and section in ("server", "ui")
    try:
        result = write_config_value(path, section, key, value, dry_run=args.dry_run)
    except ValueError as e:
        # One line, no traceback: the editor keeps file text (a token) out
        # of its own messages and converts write-side OSError to ValueError.
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        if is_token:
            # Value-free preview: the diff could carry the old or new token,
            # so only the shape is shown. The edit was still proven by
            # write_config_value before its diff was discarded.
            print(f"--- {path}")
            print(f"+++ {path}")
            print(f"@@ {section}.{key} @@")
            print("-  (current value hidden)")
            # `set server.auth_token null` really writes null, so the
            # preview says so; any other value stays hidden.
            print("+  null" if value is None else "+  (set, value hidden)")
        else:
            # The diff already ends with a newline; write it unchanged.
            sys.stdout.write(result)
        return

    if is_token and value is not None:
        print(f"{section}.{key} = (set, value hidden)")
    elif value is None:
        print(f"{section}.{key} = null")
    else:
        print(f"{section}.{key} = {result}")


def cmd_config_validate(args):
    """Check the config and print every failure (issue #71).

    Loads the file the way ``serve`` does, including ``GUAIPECA_AUTH_TOKEN``.
    Type violations and the three HTTP startup guards are ``Error:`` lines with
    exit 1; :meth:`GuaipecaConfig.validate` items are ``Warning:`` lines with
    exit 0. A file that cannot be decoded stops with one redacted error.

    ``--transport`` is resolved exactly as ``serve --transport`` does, so a config
    whose file says ``stdio`` is still judged against the HTTP guards when the
    command being checked would run ``http`` (and the reverse). The effective
    transport decides the transport-dependent checks; every other field is
    judged as written, which matches ``serve`` because a file it can load
    already has valid values there.
    """
    path = _find_config(args.config)
    try:
        config = config_cli.decode_config(path)
    except config_cli.ConfigDecodeError as exc:
        print(f"Error: could not load config: {exc}", file=sys.stderr)
        sys.exit(1)

    # Agree with ``index`` (issue #183): the same file it refuses with exit 2
    # would otherwise print "Config is valid". Keyed on the placeholder marker
    # only - never on a missing path (its own Warning already covers that) and
    # never on --config being present (every validate call passes one). Printed
    # before validate()'s warnings so the sample problem reads first.
    if _is_unedited_sample(path):
        print(
            f"Warning: {path} is the unmodified sample config (corpus paths are "
            "placeholders); 'guaipeca index' will refuse it with exit 2 until you "
            "edit it.",
            file=sys.stderr,
        )

    errors, warnings = config_cli.validate_config(config, transport=args.transport)
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    for error in errors:
        print(f"Error: {error}", file=sys.stderr)
    if errors:
        sys.exit(1)
    print(f"Config is valid: {path}")


def cmd_config_get(args):
    """Print one effective config value (issue #71).

    Reads YAML plus ``GUAIPECA_AUTH_TOKEN`` without validating, so a config
    ``config set`` is repairing can still be read. The value is printed alone:
    scalars bare, ``null`` for None, and compact JSON for a list or mapping.
    """
    path = _find_config(args.config)
    try:
        config = config_cli.decode_config(path)
    except config_cli.ConfigDecodeError as exc:
        print(f"Error: could not load config: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        value = config_cli.get_value(config, args.key)
    except config_cli.ConfigKeyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(value)


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser.

    Exposed separately from :func:`main` so tests can introspect the registered
    subcommands and their options (CLI/MCP parity checks).
    """
    parser = argparse.ArgumentParser(
        prog="guaipeca",
        description="Lightweight configurable RAG MCP server",
    )
    parser.add_argument("--config", "-c", help="Path to config YAML file")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose logging")
    # Bare version, matching what /health and the MCP initialize response
    # report, so a script can compare the two without stripping a prefix (#45).
    parser.add_argument("--version", action="version", version=__version__)
    # P1-6: --check-model flag to check/download model without starting server
    parser.add_argument(
        "--check-model",
        action="store_true",
        help="Check if embedding model is cached locally, download if needed",
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # index
    p_index = subparsers.add_parser("index", help="Index corpora")
    p_index.add_argument("corpus", nargs="?", default="all", help="Corpus name or 'all'")
    p_index.add_argument("--force", action="store_true", help="Force re-index all files")
    p_index.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_index.set_defaults(func=cmd_index)

    # search
    p_search = subparsers.add_parser("search", help="Search indexed corpora")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--top-k", type=int, default=5, help="Number of results")
    p_search.add_argument("--corpora", help="Comma-separated corpus names to search")
    p_search.add_argument("--hybrid", action="store_true", help="Enable BM25 hybrid search")
    p_search.add_argument(
        "--return-mode",
        choices=["chunks", "documents", "auto"],
        default="chunks",
        help="Result granularity: chunks (default), documents, or auto",
    )
    p_search.add_argument(
        "--max-chars",
        type=int,
        default=None,
        help="Threshold for auto return-mode (total result chars)",
    )
    p_search.add_argument(
        "--section-mode",
        action="store_true",
        help="Group results by section and return full section text",
    )
    p_search.add_argument(
        "--section-filter",
        default=None,
        help="Restrict search to a section ID or heading path prefix",
    )
    p_search.add_argument(
        "--max-distance",
        type=float,
        default=None,
        help=(
            "Relevance floor for dense hits, as 1 - cosine similarity "
            "(omit to use config; lower = stricter)"
        ),
    )
    p_search.add_argument(
        "--targets",
        default=None,
        help=(
            "Comma-separated target ids (gpc://<corpus>/<kind>/<handle>) to "
            "restrict the candidate set to; omit for no narrowing"
        ),
    )
    p_search.add_argument(
        "--domains",
        default=None,
        help=(
            "Comma-separated domain ids to keep targets by; omit for no "
            "narrowing"
        ),
    )
    p_search.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_search.set_defaults(func=cmd_search)

    # status
    p_status = subparsers.add_parser("status", help="Show index statistics")
    p_status.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_status.set_defaults(func=cmd_status)

    # serve
    p_serve = subparsers.add_parser("serve", help="Start MCP server")
    p_serve.add_argument("--transport", choices=["stdio", "http", "both"], help="Transport type")
    p_serve.add_argument("--port", type=int, help="HTTP port")
    p_serve.set_defaults(func=cmd_serve)

    # ui
    p_ui = subparsers.add_parser("ui", help="Start the read-only browser UI")
    p_ui.add_argument("--port", type=int, help="HTTP port (default: ui.port)")
    p_ui.set_defaults(func=cmd_ui)

    # get-chunk
    p_get_chunk = subparsers.add_parser("get-chunk", help="Retrieve full chunk text by chunk ID")
    p_get_chunk.add_argument("chunk_id", help="Chunk ID (format: corpus:stable_id)")
    p_get_chunk.set_defaults(func=cmd_get_chunk)

    # get-document
    p_get_doc = subparsers.add_parser(
        "get-document", help="Retrieve full converted text of a document"
    )
    p_get_doc.add_argument("--corpus", required=True, help="Corpus name")
    p_get_doc.add_argument(
        "--path", "--source-path", dest="path", required=True,
        help="Absolute path to the source file",
    )
    p_get_doc.set_defaults(func=cmd_get_document)

    # list-documents
    p_list_docs = subparsers.add_parser(
        "list-documents", help="List indexed documents in a corpus (or all)"
    )
    p_list_docs.add_argument("corpus", nargs="?", default=None, help="Corpus name, or omit for all")
    p_list_docs.set_defaults(func=cmd_list_documents)

    # list-targets
    p_list_targets = subparsers.add_parser(
        "list-targets",
        help="List target ids, optionally ranked by a question",
    )
    p_list_targets.add_argument(
        "corpus_arg",
        nargs="?",
        default=None,
        metavar="corpus",
        help="Corpus name, or omit for all (same as --corpus)",
    )
    p_list_targets.add_argument(
        "--corpus", default=None, help="Corpus name, or omit for all"
    )
    p_list_targets.add_argument(
        "--kind",
        choices=["corpus", "document", "section"],
        default="document",
        help="Level to list (default: document)",
    )
    p_list_targets.add_argument(
        "--domain",
        action="append",
        dest="domains",
        default=None,
        metavar="DOMAIN_ID",
        help="Keep targets carrying this domain id (repeatable)",
    )
    p_list_targets.add_argument(
        "--include-stale",
        action="store_true",
        dest="include_stale",
        help="Also list targets whose state is stale or missing",
    )
    p_list_targets.add_argument(
        "--limit", type=int, default=None, help="Page size, 1-200 (default: 50)"
    )
    p_list_targets.add_argument(
        "--cursor", default=None, help="Opaque page position from next_cursor"
    )
    p_list_targets.add_argument(
        "--query", default=None, help="Rank candidates by their domain labels"
    )
    p_list_targets.add_argument(
        "--min-score",
        type=float,
        default=None,
        dest="min_score",
        help="Caller-supplied score floor (requires --query)",
    )
    p_list_targets.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_list_targets.set_defaults(func=cmd_list_targets)

    # list-folders
    p_list_folders = subparsers.add_parser(
        "list-folders", help="List corpora that accept file uploads"
    )
    p_list_folders.set_defaults(func=cmd_list_folders)

    # get-toc
    p_get_toc = subparsers.add_parser("get-toc", help="Show table of contents for a corpus/document")
    p_get_toc.add_argument("--corpus", required=True, help="Corpus name")
    p_get_toc.add_argument(
        "--document", default=None, help="Optional specific document source path"
    )
    p_get_toc.set_defaults(func=cmd_get_toc)

    # upload
    p_upload = subparsers.add_parser("upload", help="Upload a file to a corpus for indexing")
    p_upload.add_argument("file", help="Local file to upload")
    p_upload.add_argument("--corpus", required=True, help="Target corpus (must allow uploads)")
    p_upload.add_argument(
        "--no-index", action="store_true", help="Skip indexing after upload"
    )
    p_upload.set_defaults(func=cmd_upload)

    # delete
    p_delete = subparsers.add_parser("delete", help="Delete a file from a corpus and re-index")
    p_delete.add_argument("filename", help="Filename to delete (including extension)")
    p_delete.add_argument("--corpus", required=True, help="Target corpus (must allow uploads)")
    p_delete.add_argument(
        "--no-index", action="store_true", help="Skip re-indexing after deletion"
    )
    p_delete.set_defaults(func=cmd_delete)

    # uploads-status
    p_uploads_status = subparsers.add_parser(
        "uploads-status", help="Show the upload-manifest status for a corpus"
    )
    p_uploads_status.add_argument("--corpus", required=True, help="Corpus name")
    p_uploads_status.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_uploads_status.set_defaults(func=cmd_uploads_status)

    # uploads-prune
    p_uploads_prune = subparsers.add_parser(
        "uploads-prune",
        help="Remove stale upload-manifest entries (dry run without --apply)",
    )
    p_uploads_prune.add_argument("--corpus", required=True, help="Corpus name")
    p_uploads_prune.add_argument(
        "--apply",
        action="store_true",
        help="Actually remove the stale entries (default: dry run)",
    )
    p_uploads_prune.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_uploads_prune.set_defaults(func=cmd_uploads_prune)

    # uploads-adopt
    p_uploads_adopt = subparsers.add_parser(
        "uploads-adopt",
        help=(
            "Adopt pre-existing corpus files into the upload manifest "
            "(dry run without --apply)"
        ),
    )
    p_uploads_adopt.add_argument("--corpus", required=True, help="Corpus name")
    adopt_source = p_uploads_adopt.add_mutually_exclusive_group(required=True)
    adopt_source.add_argument(
        "--from-index",
        action="store_true",
        help="Seed from the corpus's file_hashes.json (only files the indexer read)",
    )
    adopt_source.add_argument(
        "--all",
        dest="all_files",
        action="store_true",
        help="Hash every allowed-extension file in the corpus directory",
    )
    p_uploads_adopt.add_argument(
        "--apply",
        action="store_true",
        help="Actually write the manifest entries (default: dry run)",
    )
    p_uploads_adopt.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text"
    )
    p_uploads_adopt.set_defaults(func=cmd_uploads_adopt)

    # config (issue #129 + #71): `set` is the replacement-only value editor
    # in config_editor.py; `validate` and `get` are the read surface.
    p_config = subparsers.add_parser(
        "config", help="Inspect and edit configuration values"
    )
    config_subparsers = p_config.add_subparsers(
        dest="config_command", help="Config subcommand to run"
    )
    # `guaipeca config` alone must print usage and exit non-zero, not fall
    # through with nothing to do.
    config_subparsers.required = True
    p_config_set = config_subparsers.add_parser(
        "set", help="Replace the value of an existing config key"
    )
    p_config_set.add_argument(
        "key", help="Dotted section.key to replace (the key must already exist)"
    )
    p_config_set.add_argument(
        "value",
        help="New value (a YAML scalar; quote it to force a string, "
        "null/~ writes null)",
    )
    p_config_set.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the diff the write would make, without writing",
    )
    p_config_set.set_defaults(func=cmd_config_set)

    p_config_validate = config_subparsers.add_parser(
        "validate", help="Check the config and print every failure"
    )
    p_config_validate.add_argument(
        "--transport",
        choices=["stdio", "http", "both"],
        help="Transport to judge, as for serve (default: the file's value)",
    )
    p_config_validate.set_defaults(func=cmd_config_validate)

    p_config_get = config_subparsers.add_parser(
        "get", help="Print an effective config value"
    )
    p_config_get.add_argument("key", help="Dotted section.key to read")
    p_config_get.set_defaults(func=cmd_config_get)

    return parser


def main():
    """Entry point."""
    parser = build_parser()
    args = parser.parse_args()

    # Logging
    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(name)s %(levelname)s: %(message)s")

    # Handle --check-model as a top-level flag
    if args.check_model:
        cmd_check_model(args)
        return

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)
