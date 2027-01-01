"""Target discovery: the pure half of ``list_targets`` (guaipeca#252).

Filters, the page cursor, ordering, the tie-break and the ambiguity object,
over plain dicts.  No I/O, no index, no model: the embedding and the registry
reads belong to :class:`guaipeca.search.Searcher`, and this module never sees
a path it could read.

The row shape and the three-way ``domains`` rule are the design note's (§5.2,
§7.2): a stored list is returned as stored (an empty one included); a document
with no stored list under an active taxonomy is reported with the reserved
``default`` entry; with no taxonomy active the key is ``[]``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math

from . import domains as domain_config

# The note's page-size bounds and the schema's maximum (``note:418``).
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# Mirrors the ``maxItems`` the schema promises (``note:491``); the SDK does not
# validate against the schema, so the handler keeps the promise.
MAX_DOMAINS = 16

KINDS = ("corpus", "document", "section")

_CURSOR_VERSION = 1


class DiscoveryError(Exception):
    """A refusal with the note's structured-error body (§5.6).

    A value carrying a code, not a traceback: the MCP adapter turns it into an
    ``isError`` envelope whose text is that JSON body, and the CLI writes the
    message to stderr and exits 1 with stdout empty — its successful output is
    a text table unless ``--json`` asks for the JSON document (``docs/CLI.md``).
    """

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def payload(self) -> dict:
        body = {"code": self.code, "message": self.message}
        body.update(self.details)
        body.setdefault("retryable", False)
        return {"error": body}


class Filters:
    """The validated inputs of one ``list_targets`` call."""

    __slots__ = (
        "cursor", "domains", "include_stale", "kind", "limit", "min_score",
        "query",
    )

    def __init__(self, kind: str, limit: int, include_stale: bool,
                 domains: tuple[str, ...], query: str | None,
                 min_score: float | None, cursor: str | None):
        self.kind = kind
        self.limit = limit
        self.include_stale = include_stale
        self.domains = domains
        self.query = query
        self.min_score = min_score
        self.cursor = cursor


def _invalid(message: str) -> DiscoveryError:
    return DiscoveryError("invalid_argument", message)


def parse_filters(
    *,
    kind=None,
    limit=None,
    include_stale=None,
    domains=None,
    query=None,
    min_score=None,
    cursor=None,
) -> Filters:
    """Validate the caller's inputs, or raise :class:`DiscoveryError`.

    Every rule here is the note's input table (§5.2) plus the two defaults the
    plan pins: ``limit`` 50, ``kind`` ``document``.  Strict types on purpose —
    the MCP SDK does not validate against ``inputSchema``, so ``True`` is not a
    page size and the string ``"false"`` is not the boolean false.
    """
    if kind is None:
        kind = "document"
    if not isinstance(kind, str) or kind not in KINDS:
        raise _invalid(
            f"kind must be one of {', '.join(KINDS)}, got {kind!r}"
        )

    if limit is None:
        limit = DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise _invalid(f"limit must be an integer, got {type(limit).__name__}")
    if not 1 <= limit <= MAX_LIMIT:
        raise _invalid(f"limit must be between 1 and {MAX_LIMIT}, got {limit}")

    if include_stale is None:
        include_stale = False
    if not isinstance(include_stale, bool):
        raise _invalid(
            "include_stale must be a boolean, got "
            f"{type(include_stale).__name__}"
        )

    if query is not None:
        if not isinstance(query, str):
            raise _invalid(f"query must be a string, got {type(query).__name__}")
        if not query.strip():
            raise _invalid("query must be non-blank")

    if min_score is not None:
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
            raise _invalid(
                f"min_score must be a number, got {type(min_score).__name__}"
            )
        if not math.isfinite(float(min_score)):
            raise _invalid("min_score must be finite")
        if query is None:
            raise _invalid("min_score requires query")
        min_score = float(min_score)

    if domains is None:
        domain_ids: tuple[str, ...] = ()
    else:
        if not isinstance(domains, (list, tuple)):
            raise _invalid(
                f"domains must be a list of domain ids, got {type(domains).__name__}"
            )
        if len(domains) > MAX_DOMAINS:
            raise _invalid(
                f"domains takes at most {MAX_DOMAINS} ids, got {len(domains)}"
            )
        checked: list[str] = []
        for value in domains:
            parsed = domain_config.parse_domain_id(value)
            if isinstance(parsed, domain_config.CodecRefusal):
                raise _invalid(parsed.message)
            checked.append(parsed.id)
        domain_ids = tuple(checked)

    if domains is not None and kind == "corpus":
        # Assignments are per document and section; a corpus target carries
        # none (``note:437-440``).
        raise _invalid("domains does not filter kind 'corpus'")

    if query is not None and kind == "corpus":
        # Corpora carry no ranked text (P11).
        raise _invalid("query does not rank kind 'corpus'")

    if cursor is not None and not isinstance(cursor, str):
        raise _invalid(f"cursor must be a string, got {type(cursor).__name__}")

    return Filters(
        kind=kind,
        limit=limit,
        include_stale=include_stale,
        domains=domain_ids,
        query=query,
        min_score=min_score,
        cursor=cursor,
    )


# ---- cursor codec ---------------------------------------------------------


def cursor_digest(
    *,
    corpus: str | None,
    kind: str,
    domains: tuple[str, ...],
    include_stale: bool,
    query: str | None,
    min_score: float | None,
    generations: dict[str, str | None],
    taxonomy: tuple[int, tuple[tuple[str, str], ...]] | None,
) -> str:
    """A digest of the call **and the data** a cursor is bound to.

    The page size may change between pages; the filters, the query and the
    floor may not, so those are the digest's inputs (``note:421``).  The data
    may not move either: a position is only a position in one result order, so
    the digest also carries each corpus's index generation and the active
    taxonomy's identity — its version and its ``(id, label)`` set, because a
    label edit moves a score without an index run.  A cursor whose data moved
    is refused by :func:`decode_cursor`, which never continues a different
    result set.  For ``kind: corpus`` both are empty (``{}`` and ``None``):
    those rows come from the configuration, not from an index run or a taxonomy.
    """
    canonical = json.dumps(
        {
            "corpus": corpus,
            "kind": kind,
            "domains": sorted(domains),
            "include_stale": include_stale,
            "query": query,
            "min_score": None if min_score is None else float(min_score).hex(),
            "generations": generations,
            "taxonomy": None if taxonomy is None else list(taxonomy),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _hex_or_none(value: float | None) -> str | None:
    return None if value is None else float(value).hex()


def encode_cursor(digest: str, score: float | None, bm25: float | None,
                  target_id: str) -> str:
    """The opaque page position: ``{v, q, k}``, base64url, padding stripped."""
    body = {
        "v": _CURSOR_VERSION,
        "q": digest,
        "k": [_hex_or_none(score), _hex_or_none(bm25), target_id],
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, digest: str, *, ranked: bool
                  ) -> tuple[float | None, float | None, str]:
    """Decode a cursor strictly, or raise ``invalid_argument``.

    Strict means: base64, a JSON object, ``v == 1``, this call's digest, and a
    well-formed key.  A cursor is a position, not a capability, so nothing is
    signed; binding it to the digest is what keeps a page from silently
    continuing a different call.
    """
    failure = _invalid("cursor does not continue this call")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeError):
        raise failure
    if not isinstance(body, dict) or body.get("v") != _CURSOR_VERSION:
        raise failure
    if body.get("q") != digest:
        raise failure
    key = body.get("k")
    if not isinstance(key, list) or len(key) != 3:
        raise failure
    raw_score, raw_bm25, target_id = key
    if not isinstance(target_id, str) or not target_id:
        raise failure
    score = _decode_hex(raw_score)
    bm25 = _decode_hex(raw_bm25)
    if ranked and (score is None or bm25 is None):
        raise failure
    if not ranked and (score is not None or bm25 is not None):
        raise failure
    return score, bm25, target_id


def _decode_hex(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid("cursor does not continue this call")
    try:
        decoded = float.fromhex(value)
    except ValueError:
        raise _invalid("cursor does not continue this call")
    if not math.isfinite(decoded):
        raise _invalid("cursor does not continue this call")
    return decoded


# ---- rows -----------------------------------------------------------------


def row_domains(record: dict | None, taxonomy_version: int | None) -> list[dict]:
    """The §7.2 three-way ``domains`` rule, as one function.

    A stored list is returned as stored, an empty one included.  A document
    with no stored list under an active taxonomy gets the reserved ``default``
    report, naming the version its record was written under when the record
    carries one and the caller's live version otherwise; with no taxonomy
    active the array is empty.  No label is ever injected here — the stored
    entry is authoritative metadata, and a label reaches the response only
    through ``reasons``.
    """
    stored = record.get("domains") if isinstance(record, dict) else None
    if isinstance(stored, list):
        return list(stored)
    if taxonomy_version is not None:
        # guaipeca#262 F2a: a record carrying the version it was indexed under
        # names that one, so the row agrees with the reader across a bump.  A
        # record carrying none keeps the live version, and no live taxonomy
        # keeps the empty array — F2b/F2c, deliberately unchanged here.
        version = taxonomy_version
        if isinstance(record, dict):
            version = record.get("domain_taxonomy_version", taxonomy_version)
        return [
            {
                "id": f"dom:unknown@{version}",
                "provenance": domain_config.PROVENANCE_DEFAULT,
            }
        ]
    return []


def row(*, target_id: str, kind: str, descriptor: str, state: str,
        chunk_count: int | None, last_indexed: int | None,
        domains_list: list[dict], source_path: str | None = None) -> dict:
    """One §5.2 row: these seven keys, in this order, plus ``source_path``.

    ``source_path`` is emitted only when given, so a document row carries eight
    keys and every other kind carries the original seven: "kind == document"
    and "the row has source_path" stay the same predicate.
    """
    row = {
        "target_id": target_id,
        "kind": kind,
        "descriptor": descriptor,
        "state": state,
        "chunk_count": chunk_count,
        "last_indexed": last_indexed,
        "domains": domains_list,
    }
    if source_path is not None:
        row["source_path"] = source_path
    return row


# ---- scoring --------------------------------------------------------------


def cosine_reasons(query_vector, ids: tuple[str, ...], labels: dict[str, str],
                   matrix, entries: list[dict]) -> tuple[float, list[dict]]:
    """Max cosine over a candidate's known labels, plus the per-label reasons.

    A stored id that the active taxonomy does not hold contributes nothing: it
    is reported in the row's ``domains`` array and never refuses the page
    (P2).  ``matrix`` is the cached label matrix, normalised on the way in, so
    the inner product is the cosine.
    """
    import numpy as np

    if matrix is None or not entries or not len(ids):
        return 0.0, []
    positions = {domain_id: position for position, domain_id in enumerate(ids)}
    reasons = []
    for entry in entries:
        position = positions.get(entry.get("id"))
        if position is None:
            continue
        score = float(np.dot(matrix[position], query_vector))
        reasons.append(
            {
                "domain_id": entry["id"],
                "label": labels[entry["id"]],
                "score": score,
            }
        )
    reasons.sort(key=lambda reason: (-reason["score"], reason["domain_id"]))
    return (reasons[0]["score"] if reasons else 0.0), reasons


class Candidate:
    """One scorable row and the position keys ordering needs."""

    __slots__ = ("bm25", "corpus", "reasons", "row", "score", "stored_domains")

    def __init__(self, row: dict, corpus: str,
                 stored_domains: list[dict] | None = None):
        self.row = row
        self.corpus = corpus
        self.score = 0.0
        self.reasons: list[dict] = []
        self.bm25 = 0.0
        # The record's own array, or ``None`` when it has none.  The rendered
        # row's array is not the same thing: for a record with no stored list
        # it is the synthesized ``default`` report (``row_domains``), which a
        # ``domains`` filter must not treat as an assignment (F2).
        self.stored_domains = stored_domains

    def attach_reasons(self, score: float, reasons: list[dict]) -> None:
        self.score = score
        self.reasons = reasons


def _bm25_scores(query: str, texts: list[str]) -> list[float]:
    """BM25 scores for one tie group, or zeros when the dependency is unusable.

    A tie-break that fails must not fail the listing: zeros leave the page on
    the id order it would have had anyway.
    """
    try:
        import bm25s

        tokens = bm25s.tokenize(texts, show_progress=False)
        retriever = bm25s.BM25()
        retriever.index(tokens, show_progress=False)
        query_tokens = bm25s.tokenize([query], show_progress=False)
        results, scores = retriever.retrieve(
            query_tokens, k=len(texts), show_progress=False
        )
        out = [0.0] * len(texts)
        for index, score in zip(results[0], scores[0]):
            position = int(index)
            if 0 <= position < len(texts):
                out[position] = float(score)
        return out
    except Exception:
        return [0.0] * len(texts)


def order(candidates: list[Candidate], *, query: str | None
          ) -> list[Candidate]:
    """Order the candidates; BM25 only inside a group tied on the score.

    Without ``query`` the order is ``(corpus, target_id)``.  With it, the
    primary key is the score; BM25 is computed **only** for candidates that
    share a score, so it never reorders a non-tied pair.  Its cost is linear in
    that group — which for a shared top label, or no taxonomy, is the corpus.
    """
    if query is None:
        return sorted(
            candidates, key=lambda candidate: (
                candidate.corpus, candidate.row["target_id"]
            )
        )

    groups: dict[float, list[Candidate]] = {}
    for candidate in candidates:
        groups.setdefault(candidate.score, []).append(candidate)
    for score, group in groups.items():
        if len(group) < 2:
            continue
        scores = _bm25_scores(query, [item.row["descriptor"] for item in group])
        for item, bm25 in zip(group, scores):
            item.bm25 = bm25
        del score

    return sorted(
        candidates,
        key=lambda candidate: (
            -candidate.score, -candidate.bm25, candidate.row["target_id"]
        ),
    )


def ambiguity(ordered: list[Candidate], *, query: str | None) -> dict:
    """The explicit ambiguity object of the note's §5.6.

    ``ambiguous`` is a tie on the **primary score** at the top of the result
    set: two or more candidates that nothing but BM25 and the id can separate.
    No confidence reading exists, so none is produced.
    """
    candidates: list[dict] = []
    ambiguous = False
    if query is not None and len(ordered) >= 2:
        top = ordered[0].score
        tied = [item for item in ordered if item.score == top]
        if len(tied) >= 2:
            ambiguous = True
            candidates = [
                {
                    "target_id": item.row["target_id"],
                    "descriptor": item.row["descriptor"],
                }
                for item in tied[:10]
            ]
    return {
        "query": query,
        "ambiguous": ambiguous,
        "no_match": False,
        "candidates": candidates,
    }


def page(ordered: list[Candidate], *, digest: str, limit: int,
         cursor_key, ranked: bool):
    """Drop the rows at or before *cursor_key*, take *limit*, name the next.

    The key is a position, not an offset, and a position only means something
    inside one snapshot: ``digest`` carries the data identity the page was
    read from, so continuing a page after an index run or a taxonomy edit is
    refused rather than silently skipping a newly indexed row or repeating one
    whose score moved.  Within one snapshot the order is total
    ``(score, bm25, target_id)`` and the id never changes.
    """
    start = 0
    if cursor_key is not None:
        score, bm25, target_id = cursor_key
        if ranked:
            position = (-score, -bm25, target_id)
        else:
            from .target_id import parse_target_id

            parsed = parse_target_id(target_id)
            if hasattr(parsed, "code"):
                raise _invalid("cursor does not continue this call")
            position = (parsed.corpus, target_id)
        while start < len(ordered) and _position(
            ordered[start], ranked
        ) <= position:
            start += 1

    remaining = ordered[start:]
    page_rows = remaining[:limit]
    next_cursor = None
    if len(remaining) > limit and page_rows:
        last = page_rows[-1]
        next_cursor = encode_cursor(
            digest,
            last.score if ranked else None,
            last.bm25 if ranked else None,
            last.row["target_id"],
        )
    return page_rows, next_cursor


def _position(candidate: Candidate, ranked: bool):
    if ranked:
        return (-candidate.score, -candidate.bm25, candidate.row["target_id"])
    return (candidate.corpus, candidate.row["target_id"])
