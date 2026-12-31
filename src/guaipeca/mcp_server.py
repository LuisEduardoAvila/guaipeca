"""MCP server for Guaipeca.

Exposes fourteen tools via Model Context Protocol:
- search: semantic search across corpora (returns summary + location)
- get_chunk: retrieve full chunk text by chunk_id
- get_document: retrieve full document text by corpus and source_path
- list_documents: list all indexed documents in a corpus
- list_targets: list target ids, optionally ranked by a question
- index: refuses; indexing is CLI-only (guaipeca index <corpus>)
- status: get corpus statistics
- list_folders: list corpora that accept file uploads
- upload: upload a file to a corpus; the reindex is refused (run the CLI)
- delete: delete a file from an upload-enabled corpus; the reindex is refused
- get_toc: get table of contents for a corpus or document
- uploads_status: show the upload-manifest state of a corpus
- uploads_prune: remove stale upload-manifest entries (dry run by default)
- uploads_adopt: adopt pre-existing corpus files into the upload manifest
  (dry run by default)

Transports (both owned by the MCP SDK):
- stdio: MCP over stdin/stdout via the SDK's stdio transport
- http: the SDK's HTTP transport on uvicorn - Streamable HTTP (POST /mcp,
        DELETE /mcp) + legacy SSE (GET /sse + POST /messages), plus the
        non-MCP routes (/health, /tools, downloads, DELETE /documents)
- both: stdio in a daemon thread + HTTP in main thread
"""

from __future__ import annotations

import difflib
import ipaddress
import json
import logging
import os
import re
import threading
from typing import Any

from . import origin_policy, services
from .config import GuaipecaConfig
from .discovery import DiscoveryError
from .embedding import EmbeddingService
from .search import (
    MAX_SCOPE_DOMAINS,
    MAX_SCOPE_TARGETS,
    MAX_SECTION_FILTER_LENGTH,
)
from .uploads import (
    adopt_uploads,
    delete_upload,
    list_upload_folders,
    manifest_status,
    prune_orphans,
    save_upload,
)

logger = logging.getLogger(__name__)


def _is_non_loopback_host(host: str) -> bool:
    """Return True if ``host`` is a bind address that is not loopback-only.

    Loopback addresses (127.0.0.0/8, ::1) and the loopback hostnames are
    treated as safe (not exposing). The wildcard/unspecified addresses
    (0.0.0.0, ::) bind ALL interfaces and therefore DO expose the service and
    return True. Non-IP hostnames are assumed to expose the service: names are
    not resolved here, so a hostname that would happen to resolve to loopback
    is still treated as exposing. That is the conservative direction on
    purpose.

    The loopback hostname set is :data:`guaipeca.origin_policy.LOOPBACK_HOSTNAMES`,
    derived from the same :data:`guaipeca.origin_policy.LOOPBACK_AUTHORITIES`
    tuple the Origin/Host pattern lists are built from, so the bind refusal and
    the SDK patterns cannot disagree about an alias (#211).

    The verdict is load-bearing: ``mcp_sdk.http._check_bind_exposure`` turns a
    True result into a refusal to start when no ``auth_token`` is configured,
    so this is no longer only a warning heuristic.
    """
    h = (host or "").strip().lower()
    if not h:
        return True  # bind-all fallback — treat as exposed
    if h in origin_policy.LOOPBACK_HOSTNAMES:
        return False
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return True  # non-IP hostname — assume routable/exposed
    # Wildcard/unspecified addresses (0.0.0.0, ::) bind ALL interfaces, so
    # they expose the service. Only genuine loopback is considered safe.
    return not ip.is_loopback


def _origin_allowed(origin: str, allowed_origins: list[str] | None) -> bool:
    """Decide whether an incoming Origin header is acceptable.

    - No Origin header: always allowed (curl, CLI, non-browser clients).
    - Explicit allowlist: exact match, trailing "/" ignored.
    - Otherwise: allow only http/https on loopback hosts, any port.
      DNS rebinding always targets a public hostname, so this closes it.
    """
    if not origin:
        return True
    if allowed_origins:
        norm = origin_policy.normalise_origin(origin)
        return norm in {origin_policy.normalise_origin(a) for a in allowed_origins}
    parsed = origin_policy.parse_origin(origin)
    if parsed is None:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return origin_policy.classify_bind(host) == origin_policy.LOOPBACK


# Tool definitions
TOOLS = [
    {
        "name": "search",
        "description": (
            "Search indexed document corpora. Pass the scope as corpora=[\"name\"] "
            "(a LIST). Omitting corpora searches EVERY corpus, so scope explicitly "
            "when the user names one. Call status first if you do not know the "
            "corpus names. Returns results with chunk_id, summary, location, "
            "corpus, topic and score; follow up with get_chunk for full text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query text.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (default: 5).",
                    "default": 5,
                    "maximum": 200,
                },
                "corpora": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 20,
                    "description": (
                        "LIST of corpus names to search, e.g. [\"epm-docs\"]. "
                        "Other tools take corpus=\"name\" (singular); this one is "
                        "plural and takes an array. Omit to search all corpora."
                    ),
                },
                "hybrid": {
                    "type": "boolean",
                    "description": (
                        "Override BM25+dense hybrid retrieval. Omit to use the "
                        "deployment default from config (search.hybrid), which is "
                        "what you almost always want."
                    ),
                },
                "return_mode": {
                    "type": "string",
                    "description": (
                        "Result granularity: 'chunks' returns individual chunks (default), "
                        "'documents' returns full source documents deduplicated by path, "
                        "'auto' returns chunks if total size < max_chars threshold, "
                        "otherwise documents."
                    ),
                    "default": "chunks",
                    "enum": ["chunks", "documents", "auto"],
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Threshold for auto return_mode (total result chars). Default: 8000.",
                    "default": 8000,
                },
                "section_mode": {
                    "type": "boolean",
                    "description": "If true, group results by section and return full section text. Default: false.",
                    "default": False,
                },
                "section_filter": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_SECTION_FILTER_LENGTH,
                    "description": (
                        "Restrict search to a section ID or heading path prefix, "
                        "e.g. 'Chapter 3'. The filter restricts results whenever "
                        "it is provided. On its own it takes the legacy filter "
                        "route and returns chunk rows whose target_id is the "
                        "document's, each with a chunk_id and no section heading. "
                        "Combined with a narrowing (targets or domains) the "
                        "filter is applied as an intersection inside the normal "
                        "retrieval, so section_mode still applies: the call "
                        "returns section rows carrying both section_id and a "
                        "target_id — the section's sec-… handle where the "
                        "heading has one — and no chunk_id. A section ID or "
                        "heading prefix, not prose: must be a non-empty string "
                        "of at most "
                        f"{MAX_SECTION_FILTER_LENGTH} characters. Empty or "
                        "whitespace-only values are rejected, and leading or "
                        "trailing whitespace is stripped before matching."
                    ),
                },
                "max_distance": {
                    "type": "number",
                    "description": (
                        "Relevance floor for dense hits, expressed as 1 - cosine "
                        "similarity (0 = identical, 2 = opposite). Hits below the "
                        "floor are dropped before fusion; a corpus's own setting "
                        "wins over this. Omit to use the config value (usually no "
                        "floor). Lower = stricter."
                    ),
                },
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_SCOPE_TARGETS,
                    "description": (
                        "LIST of target ids (gpc://<corpus>/<kind>/<handle>) to "
                        "restrict results to — ids, not descriptors. Get them "
                        "from list_targets. Candidates are narrowed before "
                        "ranking, so a target the unscoped top-k would miss is "
                        "still found. Omit = no narrowing; an empty list "
                        "selects nothing. At most "
                        f"{MAX_SCOPE_TARGETS} ids."
                    ),
                },
                "domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_SCOPE_DOMAINS,
                    "description": (
                        "LIST of domain ids to keep targets by, matched against "
                        "the assignment stored at index time. Omit = no "
                        "narrowing; an empty list selects nothing. At most "
                        f"{MAX_SCOPE_DOMAINS} ids."
                    ),
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_chunk",
        "description": (
            "Retrieve the full text of a specific chunk by its chunk_id. "
            "Use after search to get complete content."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "chunk_id": {
                    "type": "string",
                    "description": "Chunk ID from search results (format: corpus:stable_id).",
                },
            },
            "required": ["chunk_id"],
        },
    },
    {
        "name": "get_document",
        "description": (
            "Retrieve the full converted text (markdown) of a document by "
            "corpus name and source_path. Returns text content plus metadata "
            "(filename, file size, chunk count)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list), e.g. 'epm-docs'.",
                },
                "source_path": {
                    "type": "string",
                    "description": "Absolute path to the source file (from list_documents or search results).",
                },
            },
            "required": ["corpus", "source_path"],
        },
    },
    {
        "name": "list_documents",
        "description": (
            "List all indexed documents in a corpus (or all corpora if no "
            "corpus specified). Returns source_path, filename, chunk count, "
            "file size, and last_indexed timestamp for each document."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list). Omit to list every corpus.",
                },
            },
        },
    },
    {
        "name": "index",
        "description": (
            "Refused: indexing is CLI-only. This tool returns an error that "
            "points at 'guaipeca index <corpus>' and never builds an index "
            "(guaipeca#193). The 'corpus' and 'force' arguments remain for "
            "compatibility but do not change that."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list), or 'all'.",
                    "default": "all",
                },
                "force": {
                    "type": "boolean",
                    "description": "Force re-index all files (ignore hash cache).",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "status",
        "description": (
            "List the configured corpora with chunk counts, indexed files, "
            "BM25 availability and the active relevance floor (max_distance). "
            "Call this first to learn valid corpus names before searching or "
            "scoping other tools."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "list_folders",
        "description": (
            "List corpora that accept file uploads via the upload tool. "
            "Returns corpus name, path, topic, and allowed extensions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "upload",
        "description": (
            "Upload a file to a corpus for conversion and indexing. "
            "The file content must be base64-encoded. "
            "Only corpora configured in upload.allow can receive files. "
            "Overwriting an existing filename is refused unless the server "
            "uploaded that file itself (it is tracked in the upload manifest) "
            "or the corpus sets upload.replace to true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list); must be in upload.allow.",
                },
                "filename": {
                    "type": "string",
                    "description": "Filename including extension (e.g. 'report.pdf').",
                },
                "content": {
                    "type": "string",
                    "description": "Base64-encoded file content.",
                },
                "index": {
                    "type": "boolean",
                    "description": (
                        "Compatibility flag; retained but the reindex is "
                        "refused. Indexing is CLI-only: run 'guaipeca index "
                        "<corpus>' after the upload."
                    ),
                    "default": True,
                },
            },
            "required": ["corpus", "filename", "content"],
        },
    },
    {
        "name": "get_toc",
        "description": (
            "Get the table of contents for a corpus or a specific document. "
            "Returns a nested tree of headings with chunk counts, or a list of "
            "documents with their top-level headings. Non-structured documents "
            "return a structured=false flag. A document that names no indexed "
            "document is an error."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list).",
                },
                "document": {
                    "type": "string",
                    "description": "Optional: specific document source path to get ToC for. If omitted, lists all documents.",
                },
            },
            "required": ["corpus"],
        },
    },
    {
        "name": "delete",
        "description": (
            "Delete a file from a corpus that accepts uploads. "
            "Only corpora configured in upload.allow can have files deleted, "
            "and only files the server uploaded itself (tracked in the upload "
            "manifest) may be deleted. A file whose content was edited outside "
            "the API is refused as drift. The reindex after deletion is "
            "refused (indexing is CLI-only); the result reports "
            "index_refused, and 'guaipeca index <corpus>' removes the stale "
            "chunks. If the file is deleted but the manifest update fails, "
            "the result carries manifest_updated: false with deleted: true; "
            "run uploads_prune with apply=true to clear the stale entry."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": (
                        "Single corpus name (not a list); must be in upload.allow."
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": "Filename including extension (e.g. 'report.pdf').",
                },
                "index": {
                    "type": "boolean",
                    "description": (
                        "Compatibility flag; retained but the reindex is "
                        "refused. Indexing is CLI-only: run 'guaipeca index "
                        "<corpus>' after deleting."
                    ),
                    "default": True,
                },
            },
            "required": ["corpus", "filename"],
        },
    },
    {
        "name": "uploads_status",
        "description": (
            "Show the upload-manifest state of a corpus: how many server-"
            "uploaded files are tracked, which tracked files drifted (edited "
            "outside the API), which files on disk were never uploaded through "
            "the server (orphans), and which manifest entries have no file "
            "left. Read-only; changes nothing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list); must be in upload.allow.",
                },
            },
            "required": ["corpus"],
        },
    },
    {
        "name": "uploads_prune",
        "description": (
            "Remove stale upload-manifest entries (entries whose file no "
            "longer exists on disk). Never deletes files: orphan files on "
            "disk are left alone. Dry run by default - pass apply=true to "
            "actually rewrite the manifest."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list); must be in upload.allow.",
                },
                "apply": {
                    "type": "boolean",
                    "description": "If true, remove the stale entries. Default: false (dry run).",
                    "default": False,
                },
            },
            "required": ["corpus"],
        },
    },
    {
        "name": "uploads_adopt",
        "description": (
            "Adopt pre-existing corpus files into the upload manifest so they "
            "become server-managed: uploads-status stops reporting them as "
            "orphans, and upload-over/delete work without upload.replace. "
            "source='index' reuses the corpus's file_hashes.json (only files "
            "the indexer read; drifted files are reported, not adopted); "
            "source='all' hashes every allowed-extension file in the corpus "
            "directory and lists unindexed files. Dry run by default - pass "
            "apply=true to write the manifest. Existing entries are never "
            "overwritten."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": "Single corpus name (not a list); must be in upload.allow.",
                },
                "source": {
                    "type": "string",
                    "enum": ["index", "all"],
                    "description": (
                        "'index' seeds from file_hashes.json and reuses its "
                        "hashes; 'all' hashes every allowed file in the corpus dir."
                    ),
                },
                "apply": {
                    "type": "boolean",
                    "description": "If true, write the adopted entries. Default: false (dry run).",
                    "default": False,
                },
            },
            "required": ["corpus", "source"],
        },
    },
    {
        "name": "list_targets",
        "description": (
            "List target ids and their metadata: the document and section "
            "boundaries a client can pass to other calls, plus the corpora. "
            "Read-only. Returns target_id, kind, descriptor, state, "
            "chunk_count, last_indexed and the stored domains array; a "
            "document row also carries source_path. Omitting "
            "corpus lists every configured corpus. Pass query to rank the "
            "candidates by their domain labels: each row then carries score and "
            "reasons, and match reports ambiguity or an empty result explicitly "
            "instead of picking a target. A target's domains array is the "
            "stored classification, returned as stored; a stored domain id the "
            "active taxonomy no longer holds is reported without a label. Use "
            "a document row's source_path with get_document/get_toc, and the "
            "target_id with search(targets=[...]). An unknown corpus or an "
            "out-of-range limit is an error; a filter that matches nothing is a "
            "success with total 0."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {
                    "type": "string",
                    "description": (
                        "Restrict the listing to one corpus name (not a list). "
                        "Omit to list every configured corpus."
                    ),
                },
                "kind": {
                    "type": "string",
                    "enum": ["corpus", "document", "section"],
                    "default": "document",
                    "description": (
                        "The level to list: 'corpus', 'document' (default) or "
                        "'section'. Assignments are per document and section, so "
                        "a domains or query input is rejected for kind 'corpus'."
                    ),
                },
                "domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 16,
                    "description": (
                        "Keep only targets whose stored domains array holds one "
                        "of these ids. Each id must be in the active taxonomy; an "
                        "id that is not is 'domain_unknown'. A malformed id is "
                        "'invalid_argument'."
                    ),
                },
                "include_stale": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Also list targets whose state is 'stale' or 'missing'. "
                        "Default: false (live targets only)."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "description": "Page size, 1-200. Default: 50.",
                },
                "cursor": {
                    "type": "string",
                    "description": (
                        "Opaque page position from a previous next_cursor. Its "
                        "page size may change between pages; its filters, query "
                        "and score floor may not, and neither may the data: a "
                        "cursor taken before an index run or a taxonomy label "
                        "edit is refused with 'invalid_argument'. A refused "
                        "cursor no longer continues the same result set; "
                        "re-issue the call."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "Rank candidates by fastembed cosine between the question "
                        "and each candidate's domain labels. A tie on the score is "
                        "ordered by BM25 over the descriptor, then by target_id. "
                        "Without query the rows are unranked and carry no score."
                    ),
                },
                "min_score": {
                    "type": "number",
                    "description": (
                        "Optional caller-supplied score floor; requires query. "
                        "There is no internal floor: omitting this keeps every "
                        "candidate, including score 0.0."
                    ),
                },
            },
            "required": [],
        },
    },
]

# Upper bound on a search's corpora list. Mirrors the maxItems in the search
# tool schema; the SDK does not validate arguments against a schema, so the
# handler has to keep the promise the schema makes.
_MAX_CORPORA = 20

# Tools whose answer comes from the on-disk index, and which therefore adopt a
# newly published generation before serving (guaipeca#193, AC3). Writes
# (upload/delete) and the uploads-* manifest tools are excluded: they are not
# index reads, and the manifest does not live in a generation.
_FRESHNESS_TOOLS = frozenset(
    {
        "search", "get_chunk", "get_document", "list_documents",
        "list_targets", "get_toc", "status",
    }
)


# Path-like runs in an exception message: 3+ segments, or 2 segments ending
# in a file extension. A two-segment token like "/mcp" is left alone. Note
# the limit of this shape-based rule: a 3+ segment API path ("/api/v1/users")
# is indistinguishable from a filesystem path and IS masked. That is the safe
# direction for a sanitiser - over-masking a path costs a less specific error
# message, under-masking costs a disclosure.
#
# The prefix class matters more than it looks. CPython's OSError renders its
# filename with repr() - "[Errno 2] No such file or directory: '/path/a.md'" -
# so the character before the slash is usually a QUOTE, and that is the most
# common shape of the errors this sanitiser exists for. Quotes, brackets and
# backticks are included for the same reason; a prefix-only-at-start-or-space
# class silently leaked every quoted path (found in adversarial review, J1).
_CLIENT_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(:=,\[\]{}'\"`]))"
    r"(?:"
    # file:// URLs may contain spaces.
    r"file://[^\r\n'\"`<>]*"
    # Windows drive paths (C:\...) may contain spaces.
    r"|[A-Za-z]:[\\/][^\r\n\"`<>|*?]*"
    # UNC paths (\\server\share\...) may contain spaces.
    r"|\\\\[^\r\n\"`<>|*?]+"
    # POSIX paths. Every segment, including the last, may contain spaces and
    # apostrophes: a filename like "my report.pdf" or a directory like
    # "o'brien" is common, and stopping the final segment at whitespace
    # leaked the tail (found in adversarial review). A single-segment
    # root-level path ("/secret.md") must match too, so there is no
    # intermediate-slash requirement. The match runs to the end of the
    # message or to a character that cannot be part of a rendered path
    # (newline, double quote, backtick, angle bracket). That deliberately
    # over-masks any prose after the path: losing a suffix costs a less
    # specific message, leaking one costs a disclosure.
    r"|/[^\r\n\"`<>]*[^\s\"`<>]"
    r")"
)

# Per-file index errors are not passed through at all. The original exception
# text embeds library detail and a path in shapes the regex cannot reliably
# recognise (spaces, Windows/UNC, file://); a fixed message closes the
# disclosure without depending on the masker. The basename is kept in the
# sibling "file" field so the client can tell which document failed.
_INDEX_ERROR_MESSAGE = "could not process file [path] (details logged server-side)"


def _client_error_message(exc: Exception | str) -> str:
    """Build a client-safe message for an exception raised inside a tool call.

    The full exception (with traceback) is logged server-side; what reaches
    the client must not leak filesystem layout or internal type names. The
    message is taken from ``str(exc)`` only (the exception class name is
    never included), absolute file paths are replaced with a placeholder, and
    the result is truncated.

    A plain string is accepted too: index.py stores the message in its result
    dict, so the only thing left to sanitise on the MCP side is that string.
    """
    msg = exc if isinstance(exc, str) else str(exc)
    msg = msg or "internal error"
    msg = _CLIENT_PATH_RE.sub(" [path]", msg)
    if len(msg) > 300:
        msg = msg[:300] + "..."
    return msg


def _sanitise_index_errors(result: dict) -> dict:
    """Return a copy of an index result with per-file errors made client-safe.

    index.py builds ``{"file": <absolute path>, "error": str(e)}`` per failed
    file. The CLI is allowed to show both (it runs locally), but the MCP
    handler returns the same dict to an unauthenticated client, so the path
    is reduced to its basename and the original exception text is replaced
    with the fixed ``_INDEX_ERROR_MESSAGE`` (the detail is logged server-side).

    The caller's dict is never mutated: in-process callers may reuse it, and
    a shallow copy of every level touched is returned instead. A corpus-level
    ``error`` string gets the path-masking used for exception messages; every
    other key is passed through untouched.
    """

    def _sanitise_stats(stats: dict) -> dict:
        clean_stats = dict(stats)
        # A corpus-level error is an ordinary server message in the same dict
        # (e.g. the lock failure from ``CorpusIndex.index``, which embeds the
        # absolute lock path). The early return below used to skip it whenever
        # there was no per-file ``errors`` list.
        if "error" in clean_stats:
            clean_stats["error"] = _client_error_message(clean_stats["error"])
        if not isinstance(stats.get("errors"), list):
            return clean_stats
        errors = []
        for entry in stats["errors"]:
            if not isinstance(entry, dict):
                errors.append(entry)
                continue
            clean = dict(entry)
            if "file" in clean:
                clean["file"] = os.path.basename(str(clean["file"]))
            if "error" in clean:
                clean["error"] = _INDEX_ERROR_MESSAGE
            errors.append(clean)
        clean_stats["errors"] = errors
        return clean_stats

    if isinstance(result.get("corpora"), list):
        return {
            **result,
            "corpora": [
                _sanitise_stats(c) if isinstance(c, dict) else c
                for c in result["corpora"]
            ],
        }
    return _sanitise_stats(result)


def _sanitise_write_result(result: dict) -> dict:
    """Return an upload/delete result that is safe for a remote client.

    ``save_upload``/``delete_upload`` embed the full ``index_corpus`` result
    under ``index`` and echo the absolute destination path at the top level.
    The CLI is local and may show both, but the MCP tools and the HTTP
    ``DELETE /documents`` route return the same dict to the caller, so the
    nested index errors must get the same treatment as the ``index`` tool and
    the absolute path is dropped (``filename`` already identifies the file).
    """
    clean = dict(result)
    if "error" in clean:
        clean["error"] = _client_error_message(clean["error"])
    if isinstance(clean.get("index"), dict):
        clean["index"] = _sanitise_index_errors(clean["index"])
    clean.pop("path", None)
    return clean


_PATH_PLACEHOLDER = " [path]"

# An absolute-path head on a whole list value: a root slash, a drive letter
# followed by a separator, or a UNC prefix. ``_CLIENT_PATH_RE`` ends a match
# at ``"``/``<``/``>``/backtick - right for an exception message, where the
# quote delimits the path - so a list value carrying one of those characters
# would keep the rest of the path. A list element is a whole path, not a
# sentence, so test the *original* value and mask the element as a whole.
_CLIENT_ABSOLUTE_PATH_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|\\\\)")


def _sanitise_list_paths(result: dict) -> dict:
    """Return an uploads listing result with path-shaped list values masked.

    Strictly for listing results, unlike ``_sanitise_write_result`` (which
    handles upload/delete results): ``uploads_status``, ``uploads_prune`` and
    ``uploads_adopt`` return lists of paths to a remote client, and their
    error branches are already handled before the call sites. Every
    list-valued field is rebuilt; non-list values (``corpus``, ``tracked``,
    ``dry_run``, ``source``, ``index_available``) pass through unchanged, and
    the caller's dict is never mutated.

    Dict elements are recursed into because three path-carrying fields are
    dict values inside lists: ``drifted[].filename``,
    ``skipped_drifted[].filename`` and ``skipped_changed[].filename``; a
    string-only walk would leave those three open. Nested lists are recursed
    into too.

    String rules, in order: a value whose *original* form starts with an
    absolute-path head (``/``, ``X:\\``/``X:/`` or ``\\\\``) is masked as a
    whole; otherwise the existing ``_CLIENT_PATH_RE`` replacement with
    ``" [path]"``; a Win32 namespace prefix (``\\\\?\\...``) is masked wherever
    it appears in the value; a relative backslash traversal (any ``..``
    component, split on both ``/`` and ``\\``) is masked with the same
    placeholder.
    Deliberately left verbatim: POSIX relative traversal (``../../x.md``),
    backslash-separated values without ``..`` (``exports\\report.md``),
    drive-relative paths (``C:x.md``) and single-backslash-rooted values
    without ``..`` (``\\Users\\alice\\secret\\leadspace.md``; the head test
    needs two backslashes). An absolute path with leading whitespace is
    outside the anchored head test and falls through to ``_CLIENT_PATH_RE``,
    which keeps any tail after the first ``"`` (``  /home/example/secret/a"b.md``
    becomes ``   [path]"b.md``).
    """

    def clean(value: object) -> object:
        if isinstance(value, str):
            if _CLIENT_ABSOLUTE_PATH_RE.match(value):
                return _PATH_PLACEHOLDER
            masked = _CLIENT_PATH_RE.sub(_PATH_PLACEHOLDER, value)
            if "\\\\?\\" in masked:
                return _PATH_PLACEHOLDER
            if "\\" in masked and ".." in re.split(r"[\\/]", masked):
                return _PATH_PLACEHOLDER
            return masked
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return {
        key: [clean(element) for element in value]
        if isinstance(value, list)
        else value
        for key, value in result.items()
    }


def _check_model_cached(embedder: EmbeddingService) -> bool:
    """Check if the embedding model is cached locally.

    Returns True if the model appears to be cached, False otherwise.
    """
    try:
        cache_dir = embedder.cache_dir
        if cache_dir and os.path.isdir(cache_dir):
            # Check for any subdirectories (fastembed caches models as dirs)
            entries = os.listdir(cache_dir)
            if entries:
                return True
        # Also check default fastembed cache
        default_cache = os.path.expanduser("~/.cache/fastembed")
        if os.path.isdir(default_cache):
            return True
    except Exception:
        pass
    return False


class GuaipecaMCPServer:
    """MCP server exposing Guaipeca retrieval tools."""

    def __init__(self, config: GuaipecaConfig):
        self.config = config
        self.converter = services.build_converter(config)
        self.embedder = services.build_embedder(config)

        # Check if model is cached before starting
        if not _check_model_cached(self.embedder):
            logger.warning(
                "=" * 60 + "\n"
                "⚠️  MODEL NOT CACHED LOCALLY\n"
                f"   Model: {config.embedding.model}\n"
                f"   Cache: {config.embedding.cache_dir}\n"
                "   The server will start but the first search/index\n"
                "   operation will require network access to download\n"
                "   the model (~90MB).\n"
                "   To pre-download: run 'guaipeca --check-model'\n"
                "   Or run once with network access.\n"
                + "=" * 60
            )
        else:
            logger.info(f"Model {config.embedding.model} found in cache")

        # Eager model loading: trigger model download/load at startup so
        # the first search/index request isn't slow.
        self._warmup_model()

        self.searcher = services.build_searcher(
            config,
            self.embedder,
            self.converter,
        )

    def _warmup_model(self) -> None:
        """Load the embedding model at startup with a warmup call."""
        logger.info("Loading embedding model...")
        try:
            self.embedder.embed(["warmup"])
            logger.info("Embedding model loaded successfully")
        except Exception as e:
            logger.error(
                "Failed to load embedding model. If this is a network issue, "
                "ensure the model is pre-downloaded. Run 'guaipeca --check-model' "
                f"to verify. Error: {e}"
            )
            # Don't block startup — model will be loaded lazily on first use

    def _tools_with_corpus_enum(self) -> list[dict]:
        """Return TOOLS with the live corpus names advertised on corpus parameters.

        A caller that does not know the valid names has to invent one, and an
        invented name is either rejected (good) or, before validation existed,
        silently treated as "search everything" (bad). Advertising the names in
        the schema removes the guess.

        Declaring an ``enum`` also lets JSON Schema validation reject an
        unknown name before the call reaches this server.
        """
        try:
            names = sorted(self.searcher.corpora.keys())
        except Exception:
            # Status must keep working even if corpora cannot be enumerated.
            return TOOLS
        if not names:
            return TOOLS

        tools = []
        for tool in TOOLS:
            properties = dict((tool.get("inputSchema") or {}).get("properties") or {})
            changed = False
            for param in ("corpus", "corpora"):
                if param not in properties:
                    continue
                spec = dict(properties[param])
                if param == "corpora":
                    spec["items"] = {**spec.get("items", {}), "enum": names}
                else:
                    # `index` accepts the sentinel "all"; keep it selectable.
                    values = [*names, "all"] if tool["name"] == "index" else names
                    spec["enum"] = values
                properties[param] = spec
                changed = True
            if changed:
                tool = {
                    **tool,
                    "inputSchema": {**tool["inputSchema"], "properties": properties},
                }
            tools.append(tool)
        return tools

    def _refuse_in_process_index(self, tool: str) -> dict:
        """The refusal envelope for an in-process reindex (guaipeca#193, Q1).

        Indexing builds a whole generation under the corpus lock and publishes
        it with the pointer; that is the CLI's job (R2). An MCP server that
        built one would be a second builder inside a request handler, with no
        way to report the outcome or to be interrupted safely. The tools
        therefore refuse the *reindex* and point at the command that owns it.

        The refusal is worded identically for ``index``, ``upload`` and
        ``delete`` so a client can match on it once.
        """
        return {
            "error": (
                "Indexing is CLI-only; run 'guaipeca index <corpus>'. "
                f"The {tool} tool no longer rebuilds the index."
            )
        }

    def _handle_tool_call(self, params: dict) -> dict:
        """Handle a tools/call request."""
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}

        # The reject call sits INSIDE the try: it does set(arguments or {}),
        # which raises TypeError on a non-iterable, and it used to run before
        # the guard existed so a client-supplied arguments=123 escaped the
        # handler entirely (found in adversarial review, J2).
        try:
            rejection = self._reject_unknown_arguments(tool_name, arguments)
            if rejection is not None:
                return rejection

            # Adopt a published generation before serving, using the same
            # signature check the browser UI polls (AC3). Cheap when nothing
            # moved; inside the corpora's own read locks, so it cannot race an
            # in-process writer.
            if tool_name in _FRESHNESS_TOOLS:
                refresh = getattr(self.searcher, "refresh_if_changed", None)
                if refresh is not None:
                    try:
                        refresh()
                    except Exception as e:  # pragma: no cover - never fail a request
                        logger.warning("index refresh check failed: %s", e)

            if tool_name == "search":
                query = arguments.get("query", "")
                if not isinstance(query, str):
                    return self._error_result(
                        f"query must be a string, got {type(query).__name__}"
                    )
                top_k = arguments.get("top_k", 5)
                if isinstance(top_k, bool) or not isinstance(top_k, (int, str)):
                    return self._error_result(
                        f"top_k must be an integer, got {type(top_k).__name__}"
                    )
                if isinstance(top_k, str):
                    # A numeric string ("5") is a common client slip; coerce
                    # it instead of letting int math raise a TypeError later.
                    try:
                        top_k = int(top_k)
                    except ValueError:
                        return self._error_result(
                            f"top_k must be an integer, got {top_k!r}"
                        )
                top_k = max(1, min(200, top_k))
                corpora = arguments.get("corpora")
                if isinstance(corpora, str):
                    # A bare string would otherwise be iterated character by
                    # character, searching one-character "corpora".
                    corpora = [corpora]
                elif corpora is not None and (
                    not isinstance(corpora, list)
                    or not all(isinstance(c, str) for c in corpora)
                ):
                    return self._error_result(
                        f"corpora must be a list of corpus names, got {corpora!r}"
                    )
                # The schema advertises maxItems 20, and search() does one
                # index load and one dense+BM25 search PER ENTRY, accumulating
                # every entry's results before sorting. A 10,000-entry request
                # measured ~5s and ~1.2GB peak RSS, so an unenforced bound is a
                # single-request resource exhaustion on an optionally
                # unauthenticated surface (found in adversarial review, J3).
                if corpora is not None and len(corpora) > _MAX_CORPORA:
                    return self._error_result(
                        f"corpora takes at most {_MAX_CORPORA} corpus names, "
                        f"got {len(corpora)}"
                    )
                targets, error = self._scope_argument(
                    "targets", arguments.get("targets"), MAX_SCOPE_TARGETS
                )
                if error is not None:
                    return error
                domains, error = self._scope_argument(
                    "domains", arguments.get("domains"), MAX_SCOPE_DOMAINS
                )
                if error is not None:
                    return error
                hybrid = arguments.get("hybrid")
                hybrid, error = self._typed_argument("hybrid", hybrid, "boolean", allow_none=True)
                if error is not None:
                    return error
                return_mode = arguments.get("return_mode", "chunks")
                if return_mode not in ("chunks", "documents", "auto"):
                    return self._error_result(
                        "return_mode must be one of 'chunks', 'documents' or "
                        f"'auto', got {return_mode!r}"
                    )
                max_chars = arguments.get("max_chars")
                if max_chars is not None and (
                    isinstance(max_chars, bool) or not isinstance(max_chars, int)
                ):
                    return self._error_result(
                        f"max_chars must be an integer, got {type(max_chars).__name__}"
                    )
                section_mode = arguments.get("section_mode", False)
                section_mode, error = self._typed_argument(
                    "section_mode", section_mode, "boolean"
                )
                if error is not None:
                    return error
                section_filter = arguments.get("section_filter")
                max_distance = arguments.get("max_distance")
                max_distance, error = self._typed_argument(
                    "max_distance", max_distance, "number", allow_none=True
                )
                if error is not None:
                    return error
                result = self.searcher.search(
                    query, top_k=top_k, corpora=corpora, hybrid=hybrid,
                    return_mode=return_mode, max_chars=max_chars,
                    section_mode=section_mode, section_filter=section_filter,
                    max_distance=max_distance,
                    targets=targets, domains=domains,
                )
                # search() reports validation failures as {"results": [], "error": ...}.
                # Returning that as a success made a wrong corpus name look like a
                # valid zero-hit search, which a client cannot distinguish.
                if isinstance(result, dict) and result.get("error"):
                    # A new refusal carries its code and details (§5.6): the
                    # code must survive the adapter, so the body stays a JSON
                    # document a client can parse. Legacy errors keep today's
                    # text-only isError, byte for byte.
                    if result.get("error_code"):
                        # The message of a refusal is composed from the
                        # caller's own values (the id or domain id it named),
                        # never from a server path, so it is returned verbatim:
                        # the path sanitiser would mask `gpc://corpus/...` as
                        # `gpc: [path]` and hide what the caller must fix.
                        return self._refusal_result(dict(result))
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(result)

            elif tool_name == "get_chunk":
                chunk_id = arguments.get("chunk_id", "")
                result = self.searcher.get_chunk(chunk_id)
                if result is None:
                    return self._error_result(f"Chunk not found: {chunk_id}")
                return self._result_to_mcp(result)

            elif tool_name == "get_document":
                corpus = arguments.get("corpus", "")
                source_path = arguments.get("source_path", "")
                result = self.searcher.get_document(corpus, source_path)
                if result is None:
                    return self._error_result(
                        f"Document not found: {source_path} in corpus {corpus}"
                    )
                return self._result_to_mcp(result)

            elif tool_name == "list_documents":
                corpus = arguments.get("corpus")
                result = self.searcher.list_documents(corpus=corpus)
                if "error" in result:
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(result)

            elif tool_name == "list_targets":
                # Every gate lives in ``Searcher.list_targets`` (through
                # ``discovery.parse_filters``): the CLI reaches the same code,
                # and a refusal has to mean the same thing on both surfaces.
                result = self.searcher.list_targets(
                    corpus=arguments.get("corpus"),
                    kind=arguments.get("kind"),
                    domains=arguments.get("domains"),
                    include_stale=arguments.get("include_stale"),
                    limit=arguments.get("limit"),
                    cursor=arguments.get("cursor"),
                    query=arguments.get("query"),
                    min_score=arguments.get("min_score"),
                )
                if isinstance(result, dict) and result.get("error"):
                    # The one failure the note keeps in its legacy shape: an
                    # unknown corpus answers ``corpus not found: <name>`` with
                    # no ``error_code`` (note §5.6, :587-589), exactly as
                    # ``list_documents`` above does.
                    return self._error_result(
                        _client_error_message(result["error"])
                    )
                return self._result_to_mcp(result)

            elif tool_name == "index":
                # Always refuse: the reindex is the CLI's act (Q1). The payload
                # carries an ``error`` key (so a client that parses the JSON
                # sees it) and ``isError`` (so the protocol marks the call
                # failed).
                return self._refusal_result(self._refuse_in_process_index("index"))

            elif tool_name == "status":
                return self._result_to_mcp(self.searcher.status)

            elif tool_name == "list_folders":
                return self._result_to_mcp(self._list_upload_folders())

            elif tool_name == "upload":
                corpus = arguments.get("corpus", "")
                filename = arguments.get("filename", "")
                content_b64 = arguments.get("content", "")
                do_index = arguments.get("index", self.config.upload.auto_index)
                # The file operation runs; only the reindex is refused (Q1).
                result = self._handle_upload(corpus, filename, content_b64, False)
                if result.get("error"):
                    return self._error_result(_client_error_message(result["error"]))
                if do_index:
                    result["indexed"] = False
                    result["index_refused"] = self._refuse_in_process_index(
                        "upload"
                    )["error"]
                return self._result_to_mcp(_sanitise_write_result(result))

            elif tool_name == "get_toc":
                corpus = arguments.get("corpus", "")
                document = arguments.get("document")
                result = self.searcher.get_toc(corpus=corpus, document=document)
                if "error" in result:
                    # The value names an argument the caller supplied (a corpus
                    # name, or the caller's own `document`), never a
                    # server-internal path, so it is returned verbatim: the
                    # path sanitiser would replace it with ` [path]` and hide
                    # what the caller must fix. `get_document` renders its
                    # not-found message the same way.
                    return self._error_result(result["error"])
                return self._result_to_mcp(result)

            elif tool_name == "delete":
                corpus = arguments.get("corpus", "")
                filename = arguments.get("filename", "")
                do_index = arguments.get("index", self.config.upload.auto_index)
                # The file operation runs; only the reindex is refused (Q1).
                result = self._handle_delete(corpus, filename, False)
                if do_index and not result.get("error"):
                    result["indexed"] = False
                    result["index_refused"] = self._refuse_in_process_index(
                        "delete"
                    )["error"]
                if result.get("error"):
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(_sanitise_write_result(result))

            elif tool_name == "uploads_status":
                corpus = arguments.get("corpus", "")
                result = manifest_status(self.config, corpus)
                if result.get("error"):
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(_sanitise_list_paths(result))

            elif tool_name == "uploads_prune":
                corpus = arguments.get("corpus", "")
                apply = arguments.get("apply", False)
                apply, error = self._typed_argument("apply", apply, "boolean")
                if error is not None:
                    return error
                result = prune_orphans(self.config, corpus, apply=apply)
                if result.get("error"):
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(_sanitise_list_paths(result))

            elif tool_name == "uploads_adopt":
                corpus = arguments.get("corpus", "")
                source = arguments.get("source", "")
                apply = arguments.get("apply", False)
                # The SDK does not validate against inputSchema, so a client
                # sending apply="false" must be rejected here: the string is
                # truthy and would write a manifest the caller asked only to
                # preview. adopt_uploads enforces the same rule for callers
                # that bypass this adapter.
                apply, error = self._typed_argument("apply", apply, "boolean")
                if error is not None:
                    return error
                result = adopt_uploads(self.config, corpus, source, apply=apply)
                if result.get("error"):
                    return self._error_result(_client_error_message(result["error"]))
                return self._result_to_mcp(_sanitise_list_paths(result))

            else:
                return self._error_result(f"Unknown tool: {tool_name}")
        except DiscoveryError as exc:
            # The note's §5.6 structured error: a JSON body that parses to
            # ``{"error": {"code": ...}}`` and ``isError`` so the protocol
            # sees a failed call too.
            return self._refusal_result(exc.payload())
        except Exception as exc:
            # The searcher and the upload adapters raise freely; a raw exception
            # would leak filesystem paths and internals to the client.
            logger.error(
                "Error handling tool call %r: %s", tool_name, exc, exc_info=True
            )
            return self._error_result(_client_error_message(exc))

    @staticmethod
    def _result_to_mcp(result: Any) -> dict:
        """Convert a result dict to MCP content format."""
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, indent=2, ensure_ascii=False),
                }
            ]
        }

    @staticmethod
    def _error_result(message: str) -> dict:
        """Create an MCP error result."""
        return {
            "isError": True,
            "content": [
                {"type": "text", "text": message},
            ],
        }

    def _scope_argument(self, name: str, value, cap: int):
        """Validate one narrowing list from the tool arguments.

        A bare string is one id (the ``corpora`` precedent); any other non-list
        is refused; every element must be a string, and the refusal names the
        argument and the index because the codec's own message for a non-string
        is "target id is empty", which tells a caller nothing. The **raw** list
        is capped before dedupe: ``[same id] * 21`` must be refused exactly as
        21 distinct ids are.
        """
        if value is None:
            return None, None
        if isinstance(value, str):
            value = [value]
        elif not isinstance(value, list):
            return None, self._error_result(
                f"{name} must be a list of ids, got {value!r}"
            )
        for index, item in enumerate(value):
            if not isinstance(item, str):
                return None, self._error_result(
                    f"{name}[{index}] must be a string, "
                    f"got {type(item).__name__}"
                )
        if len(value) > cap:
            return None, self._error_result(
                f"{name} takes at most {cap} ids, got {len(value)}"
            )
        return value, None

    @staticmethod
    def _typed_argument(name: str, value: Any, kind: str, *, allow_none: bool = False):
        """Validate and coerce a typed MCP argument.

        ``kind`` is ``"boolean"`` or ``"number"``. Returns ``(cleaned, None)`` on
        success, or ``(None, error_result)`` when the value is the wrong type.
        The error names the argument and the type received, so a client gets a
        clear message instead of a Python ``TypeError`` or a wrong boolean.

        The MCP SDK does not validate arguments against ``inputSchema``
        (see ``mcp_server.py:1024-1028``), so this guard belongs in the adapter.
        """
        if value is None:
            if allow_none:
                return None, None
            return None, GuaipecaMCPServer._error_result(
                f"{name} must be a {kind}, got {type(value).__name__}"
            )
        if kind == "boolean":
            if not isinstance(value, bool):
                return None, GuaipecaMCPServer._error_result(
                    f"{name} must be a boolean, got {type(value).__name__}"
                )
            return value, None
        if kind == "number":
            # ``bool`` is a subclass of ``int``; reject it explicitly.
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, GuaipecaMCPServer._error_result(
                    f"{name} must be a number, got {type(value).__name__}"
                )
            return value, None
        raise ValueError(f"unknown argument kind {kind!r}")

    @classmethod
    def _refusal_result(cls, payload: dict) -> dict:
        """An error payload that is also a JSON ``{"error": ...}`` document.

        A refusal has to look like an error to the protocol (``isError``) and
        like a result to a client that parses the body (``error`` key), so both
        are set rather than choosing one and leaving the other caller guessing.
        """
        result = cls._result_to_mcp(payload)
        result["isError"] = True
        return result

    @staticmethod
    def _reject_unknown_arguments(tool_name: str, arguments: dict) -> dict | None:
        """Return an error result if ``arguments`` carries keys the tool does not declare.

        JSON Schema does not forbid extra properties, and this server read
        arguments with ``arguments.get(...)``, so a misspelled or wrong-typed
        key was silently dropped. That mattered: ``search`` interpreted a
        missing ``corpora`` as "every corpus", so a caller passing
        ``corpus`` (singular) got results from all corpora while believing
        the search was scoped. Silent scope widening is indistinguishable from
        a correct answer, so it must be an error.
        """
        tool = next((t for t in TOOLS if t["name"] == tool_name), None)
        if tool is None:
            return None

        schema = tool.get("inputSchema") or {}
        allowed = set((schema.get("properties") or {}).keys())
        # A tool declaring no properties (status, list_folders) still accepts no
        # arguments: an empty schema means "none", not "anything". Those calls
        # pass {} and are unaffected, while stray keys are caught instead of
        # silently ignored.

        unknown = sorted(set(arguments or {}) - allowed)
        if not unknown:
            return None

        # Suggest the closest declared name when the caller typo'd a known one.
        suggestions = []
        for key in unknown:
            close = difflib.get_close_matches(key, allowed, n=1, cutoff=0.6)
            suggestions.append(f"{key!r} (did you mean {close[0]!r}?)" if close else repr(key))

        return GuaipecaMCPServer._error_result(
            f"Unknown argument(s) for tool {tool_name!r}: {', '.join(suggestions)}. "
            f"Accepted: {', '.join(sorted(allowed)) or '(none)'}."
        )

    def _list_upload_folders(self) -> dict:
        """List corpora that accept file uploads (delegates to shared core)."""
        return list_upload_folders(self.config)

    def _handle_upload(
        self, corpus_name: str, filename: str, content_b64: str, do_index: bool
    ) -> dict:
        """Handle a file upload to a corpus.

        Decodes the base64 payload (MCP wire format) and delegates validation,
        persistence and optional indexing to the shared uploads core.

        Args:
            corpus_name: Target corpus name.
            filename: Filename with extension.
            content_b64: Base64-encoded file content.
            do_index: Whether to index the corpus after upload.

        Returns:
            Result dict with saved path and optional index stats.
        """
        import base64

        # Decode content. validate=True rejects anything outside the base64
        # alphabet instead of silently dropping it: a lenient decode turns
        # junk into a shorter or empty payload that would be saved as a
        # corrupted (or blank) document.
        #
        # Whitespace is stripped first, and only whitespace. validate=True
        # rejects newlines, so MIME-style payloads wrapped at 76 columns (the
        # base64 CLI default, and what several SDKs emit) would be refused - in
        # the documented delete-then-upload flow that refusal lands AFTER the
        # original was deleted, turning non-atomicity into real document loss.
        # Stripping whitespace keeps the strictness that matters: a character
        # that is not in the alphabet and not whitespace is still an error.
        try:
            payload = "".join(content_b64.split()) if isinstance(content_b64, str) else content_b64
            content_bytes = base64.b64decode(payload, validate=True)
        except Exception:
            return {"error": "Invalid base64 content"}

        return save_upload(
            self.config, corpus_name, filename, content_bytes, do_index, self.searcher
        )

    def _handle_delete(
        self, corpus_name: str, filename: str, do_index: bool
    ) -> dict:
        """Handle a file deletion from a corpus (delegates to shared core)."""
        return delete_upload(
            self.config, corpus_name, filename, do_index, self.searcher
        )

    def run_sdk_stdio(self):
        """Run the stdio transport through the official SDK (async stdio session).

        Replaces the hand-rolled stdin line loop that served this transport
        before the MCP SDK migration.

        The SDK's ``Server`` is fully async, so it needs an event loop. When
        called from a thread without a running loop (the ``both`` transport),
        ``asyncio.run`` creates that loop in the calling thread. Do not call
        this from inside a running loop: ``asyncio.run`` would raise, and a
        second loop on the same thread is not what the SDK expects.
        """
        import asyncio

        from .mcp_sdk.tools import run_stdio as _run_sdk_stdio

        logger.info("Starting Guaipeca MCP server (stdio, mcp SDK)")
        asyncio.run(_run_sdk_stdio(self))

    def run_http_sdk(self, host: str = "127.0.0.1", port: int = 8090):
        """Run the HTTP transport through the official SDK.

        ``mcp_sdk.http.serve`` owns port-retry, uvicorn and shutdown; the
        non-MCP endpoints (/health, /tools, downloads, DELETE /documents) are
        Starlette routes on the same app.
        """
        from .mcp_sdk.http import serve as _serve_http

        logger.info("Starting Guaipeca MCP server (HTTP, mcp SDK)")
        _serve_http(self.config, self, host, port)

    def run(self, transport: str = "both", host: str = "127.0.0.1", port: int = 8090):
        """Run the server with the specified transport(s)."""
        # Import the SDK stack once, here, on one thread.
        #
        # ``mcp`` has a genuine import cycle (mcp.server -> mcp -> mcp.client ->
        # mcp.server._memory -> mcp.server). Importing two SDK entry points
        # concurrently from different threads can observe a half-initialised
        # ``mcp.server`` and raise "cannot import name 'Server' from partially
        # initialized module". Under 'both' the stdio thread and the main
        # thread would race exactly like that, failing roughly one start in
        # three. Importing up front makes both transports reuse the cached
        # modules instead of racing to populate them.
        from .mcp_sdk import http as _sdk_http  # noqa: F401
        from .mcp_sdk import tools as _sdk_tools  # noqa: F401

        if transport == "stdio":
            self.run_sdk_stdio()
        elif transport == "http":
            self.run_http_sdk(host, port)
        elif transport == "both":
            # Run stdio in a daemon thread, HTTP in main. The stdio side is an
            # asyncio loop owned entirely by that worker thread (see
            # run_sdk_stdio), so it cannot interact with the HTTP thread's loop
            # or signal handling.
            stdio_thread = threading.Thread(target=self.run_sdk_stdio, daemon=True)
            stdio_thread.start()
            self.run_http_sdk(host, port)
        else:
            raise ValueError(f"Unknown transport: {transport}")
