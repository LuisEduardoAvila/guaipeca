"""Per-result evidence identity for the retrieval report (#275).

Why this exists
---------------
The harness scores by file and throws the delivered identifiers away, so a
finished run cannot say *which piece of evidence* arrived at rank n. This
module is the single place that renders that statement: one row per returned
result, carrying the identity the query set declared it reports on. It is
delivered inert -- nothing in this repository reads the record yet, and the
first measurement that does arrives with #274 or #268.

The grain -> field mapping (the only copy of it)
-----------------------------------------------
=========  =============  ==================================================
``grain``  field read     ``identity_id``
=========  =============  ==================================================
``chunk``  ``chunk_id``   the id with exactly one leading ``<corpus>:``
                          stripped, then re-prefixed once with the corpus.
``section``  ``section_id``  ``<corpus>:<section_id>``. The bare id may itself
                          be ``unstructured:<hex>`` (chunking.py emits that
                          for a document with no heading path), so a section
                          identity legitimately carries two colons. It is
                          never rewritten.
``file``   ``source_path``  ``source_path`` verbatim: no prefix, not
                          colon-checked.
=========  =============  ==================================================

Rule 1 -- strip once, never twice
---------------------------------
``chunk_id`` is already corpus-qualified (``index.py`` emits
``f"{corpus.name}:{chunk.id}"``) while ``section_id`` is bare. Composing
``f"{corpus}:{chunk_id}"`` would therefore yield ``<corpus>:<corpus>:<hex>``.
:func:`identity_id` removes every leading ``<corpus>:`` the id carries and adds
exactly one back, so a bare id, a once-prefixed id and a twice-prefixed id all
compose to the same ``<corpus>:<hex>``. A doubled prefix is *normalised*, not
rejected: the value still names the delivered chunk, and refusing would turn a
report run into a failure over a string that was recoverable. The negative case
is pinned in ``tests/test_evidence_identity.py``.

Rule 2 -- a missing field is ``null``, never a guess
---------------------------------------------------
When the field the grain names is absent or ``None``, the row records ``None``
(JSON ``null``) for that field and ``identity_id`` is the literal
``"missing"``. Never a fabricated id, never another grain's field, and never
``"<corpus>:None"``.

``"missing"`` is an absence marker, not an identity. It carries no corpus, no
rank and no hash, so two rows can carry it for two different results and
normally will -- that is intended, not a collision to repair. Do not compare,
deduplicate or count on it; use ``rank`` within the query, or exclude the row.
Adding a suffix, prefix, rank or hash to the literal would change the naming
table, and Rule 2's own "never a fabricated id" forbids it.

The check is ``is None``, so an **empty string does not count as absent**: a
``""`` field composes as-is, yielding ``"<corpus>:"`` at chunk and section grain
and ``""`` at file grain. That is the reachable shape rather than a hypothetical:
``index.py`` builds every result dict with all three keys set, ``None`` never
arrives from it, and a chunker that produced an empty ``source_path`` or
``section_id`` reaches the composer as ``""``. It is stated here rather than
treated as missing so the reader knows which the code does; nothing in the row
distinguishes ``"<corpus>:"`` from an id that legitimately ends that way, and a
consumer should treat it as a defective result, not a usable identity.

The corpus
-----------
The result dict carries its own ``corpus`` name (``index.py``), which is the
correct source when a query spans corpora. The caller's corpus name is the
fallback for a result that does not carry one, so a row is never composed with
a corpus read off ``chunk_id.split(":")[0]`` -- tempting, and wrong the moment
the id is bare.

The fallback is a path no shipped builder takes, and it is not free: the harness
passes ``""`` when the searcher has no corpora (``eval_retrieval.py``), so a
result dict that carries neither its own ``corpus`` nor a non-empty caller corpus
composes ``":<hex>"`` at chunk and section grain -- a colon with nothing before
it, which looks like an id and is not one. Every builder in ``index.py`` sets
``corpus``, so this is unreachable from a real run; it is documented so that a
caller introducing a new result source knows the price of omitting the key.

Staleness -- stated, not guarded
---------------------------------
A recorded identity is **valid only within the index it was recorded against**.
Chunk and section ids are derived from chunking the source files; re-chunking
changes them. Nothing here detects that: there is no content hash in the row,
no index marker, and no guard that refuses a row recorded against an older
generation. A consumer that compares a record across runs must first establish
that the index did not change, and this tree gives it nothing that makes that
check cheap. That is a deliberate limit of an instrument whose first consumer
does not exist yet.

Row shape
---------
Six keys, in this order (fixed by the issue's naming table): ``rank``,
``identity_id``, ``grain``, ``source_path``, ``section_id``, ``chunk_id``.
``rank`` is 1-based and follows the same numbering ``first_hit_rank`` uses, so
"rank n" in a row and "rank n" in ``per_query[i]["rank"]`` are the same n.
"""

from __future__ import annotations

__all__ = ["GRAIN_FIELDS", "identity_id", "row"]

# grain -> the result-dict field that grain's identity is built from.
GRAIN_FIELDS = {
    "chunk": "chunk_id",
    "section": "section_id",
    "file": "source_path",
}

MISSING_ID = "missing"

ROW_FIELDS = ("rank", "identity_id", "grain", "source_path", "section_id", "chunk_id")


def _bare_chunk_id(chunk_id: str, corpus: str) -> str:
    """The chunk id with the corpus prefix removed, however many times it repeats.

    A well-formed ``chunk_id`` carries it once (``index.py``), but a doubled
    one composes to the same identity rather than to ``<corpus>:<corpus>:``.
    An id with no colon is already bare.
    """
    prefix = f"{corpus}:"
    while chunk_id.startswith(prefix):
        chunk_id = chunk_id[len(prefix):]
    return chunk_id


def identity_id(result: dict, *, grain: str, corpus: str) -> str:
    """Compose the ``identity_id`` for one result dict at one grain."""
    field = GRAIN_FIELDS[grain]
    value = result.get(field)
    if value is None:
        return MISSING_ID
    value = str(value)
    if grain == "chunk":
        return f"{corpus}:{_bare_chunk_id(value, corpus)}"
    if grain == "section":
        return f"{corpus}:{value}"
    return value


def row(result: dict, *, grain: str, corpus: str, rank: int) -> dict:
    """Render one row for one returned result, keys in the fixed order.

    ``corpus`` is the caller's corpus name; a result that carries its own
    ``corpus`` wins, because that is the right answer for a query spanning
    corpora.
    """
    return {
        "rank": rank,
        "identity_id": identity_id(
            result, grain=grain, corpus=result.get("corpus") or corpus
        ),
        "grain": grain,
        "source_path": result.get("source_path"),
        "section_id": result.get("section_id"),
        "chunk_id": result.get("chunk_id"),
    }
