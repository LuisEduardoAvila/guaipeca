"""Corpus-level target registry: minted document handles and section targets.

The registry is the durable half of the target model (``docs/domain-target-model-design.md``
§3.2): one JSON document beside ``current.json`` — never inside a ``gen-<id>`` folder,
because that folder is replaced on every build — holding, per corpus:

* every minted document handle, with its current path, its aliases, its sha256 and its
  persisted state (``live`` / ``missing``);
* the current ``##`` section targets of each document, keyed by heading;
* the alias map that makes an old section handle resolve after a heading rename whose
  section body (heading line excluded) is unchanged.

It deliberately owns no domain data: the payload #257 writes is stored opaque elsewhere.
The id format is :mod:`guaipeca.target_id`; this module decides *which* handle a path gets
on a given scan, which is the lifecycle the note's five cases describe.

Writes reuse the caller's atomic writer (``CorpusIndex._atomic_write_json``) so the
registry inherits the same temp-file + ``os.replace`` + directory-fsync guarantees as the
generation artefacts, without a second publish primitive.

Loading degrades: a missing file is a corpus that predates this change, and an unreadable
one is left behind rather than raised, so an old index still loads (R2#4).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time

from . import layout
from . import target_id as tid

logger = logging.getLogger(__name__)

REGISTRY_VERSION = 1

# The one key under which a chunk's ``metadata`` carries its owning document
# handle.  The chunk-metadata producer and its tests both import this name, so a
# rename cannot drift between them.
DOC_HANDLE_KEY = "document_target_id"

_STATE_LIVE = "live"
_STATE_MISSING = "missing"


class TargetError(Exception):
    """A structured target failure.

    ``code`` is one of the design note's error codes (``target_not_found``,
    ``invalid_argument``); ``message`` is for humans.
    """

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _empty_registry() -> dict:
    return {
        "version": REGISTRY_VERSION,
        "documents": {},
        "paths": {},
        "section_aliases": {},
    }


class TargetRegistry:
    """The persisted handle/alias/state store for one corpus."""

    def __init__(self, data: dict | None = None):
        self._data = data if data is not None else _empty_registry()

    # ---- load / save ---------------------------------------------------

    @classmethod
    def load(cls, corpus_dir: str | os.PathLike) -> TargetRegistry:
        """Load the registry for *corpus_dir*, degrading to an empty one.

        * no file — a fresh or pre-change corpus, silently empty;
        * unreadable / not JSON / wrong shape / unknown version — logged and
          treated as empty, because refusing to index because a sidecar is
          damaged would trade a lost id for a stopped build.
        """
        path = layout.registry_path(corpus_dir)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        except OSError as e:
            logger.warning("Ignoring unreadable target registry %s: %s", path, e)
            return cls()
        try:
            data = json.loads(raw)
        except ValueError as e:
            logger.warning("Ignoring malformed target registry %s: %s", path, e)
            return cls()

        if not isinstance(data, dict) or data.get("version") != REGISTRY_VERSION:
            logger.warning(
                "Ignoring target registry %s: unsupported format %r",
                path, data.get("version") if isinstance(data, dict) else type(data),
            )
            return cls()
        for key in ("documents", "paths", "section_aliases"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return cls(data)

    def save(self, corpus_dir: str | os.PathLike, writer) -> None:
        """Persist atomically through *writer* (a ``(path, data)`` callable)."""
        writer(layout.registry_path(corpus_dir), self._data)

    # ---- read helpers --------------------------------------------------

    @property
    def documents(self) -> dict:
        return self._data["documents"]

    def document(self, handle: str) -> dict | None:
        return self._data["documents"].get(handle)

    def handle_for_path(self, path: str) -> str | None:
        return self._data["paths"].get(path)

    def section_document(self, section_handle: str) -> str | None:
        """The document handle owning a current section target, if any."""
        for handle, entry in self._data["documents"].items():
            for info in entry.get("sections", {}).values():
                if info.get("handle") == section_handle:
                    return handle
        return None

    def canonical_section(self, section_handle: str) -> tuple[str, str] | None:
        """Resolve a section handle through its alias chain.

        Returns ``(canonical_handle, resolved_via)`` where ``resolved_via`` is
        ``"id"`` for a current handle and ``"alias"`` when at least one hop was
        taken, or ``None`` when the handle has no current section target.

        A **current holder wins before any alias hop**. Sections are derived
        from ``(document handle, heading)``, so a recycled heading re-mints the
        handle an old alias points away from; following the alias first would
        return a different section under a current id, which the note forbids
        (``note:355-359``). The write-time prune in :meth:`set_sections` keeps
        such an edge out of the store, and this guard keeps a stored one from
        shadowing the holder.
        """
        if self.section_document(section_handle) is not None:
            return section_handle, "id"
        target = section_handle
        via = "id"
        seen = set()
        while target in self._data["section_aliases"]:
            if target in seen:
                return None
            seen.add(target)
            target = self._data["section_aliases"][target]
            via = "alias"
        if self.section_document(target) is None:
            return None
        return target, via

    # ---- lifecycle -----------------------------------------------------

    def apply_scan(self, scan: dict[str, str]) -> dict[str, str]:
        """Reconcile the registry with one scan; return ``path -> handle``.

        *scan* is the set of source paths this run scanned, mapped to their
        sha256.  The rules are the note's five cases:

        * same path (with changed bytes or not) — the handle is carried
          forward, because the path is the document's identity;
        * absent old path whose sha256 appears at exactly one new path — a
          move: the handle is carried forward and the old path becomes an
          alias;
        * anything else new — a copy, a move whose bytes also changed, or an
          ambiguous hash — mints its own handle and the original keeps its own;
        * absent old path with no matching hash — a deletion: state
          ``missing``, entry and handle reserved;
        * a reappearing path or hash matches its reserved entry by the first
          two rules, so the same id comes back.
        """
        now = int(time.time())
        documents = self._data["documents"]
        paths = self._data["paths"]
        current = set(scan)

        assigned: dict[str, str] = {}
        for handle, entry in documents.items():
            recorded_path = entry.get("path")
            if recorded_path in current:
                assigned[recorded_path] = handle
                entry["state"] = _STATE_LIVE
                # Matched by its own recorded path: the handle is the caller's
                # id, not an aliased one.
                entry["last_matched_via"] = "id"
                # The new sha256 is *not* stored here. The scan runs before the
                # per-file loop, so writing it now would mark a file indexed
                # that a later conversion or embedding failure skips: the
                # document would turn ``stale`` -> ``live`` while the previous
                # version's record and chunks are still what the generation
                # serves (guaipeca#259, F-2). ``commit_indexed`` records the
                # hash for the paths this run actually finished.
                paths[recorded_path] = handle

        vacant = [
            handle
            for handle, entry in documents.items()
            if entry.get("path") not in current
        ]

        unmatched = [path for path in sorted(current) if path not in assigned]
        hash_counts: dict[str, int] = {}
        for path in unmatched:
            hash_counts[scan[path]] = hash_counts.get(scan[path], 0) + 1

        used_vacant: set[str] = set()
        for path in unmatched:
            digest = scan[path]
            if hash_counts[digest] == 1:
                candidates = [
                    handle
                    for handle in vacant
                    if handle not in used_vacant
                    and documents[handle].get("sha256") == digest
                ]
                if len(candidates) == 1:
                    handle = candidates[0]
                    entry = documents[handle]
                    old_path = entry.get("path")
                    aliases = entry.setdefault("aliases", [])
                    if old_path and old_path != path and old_path not in aliases:
                        aliases.append(old_path)
                    entry["path"] = path
                    entry["state"] = _STATE_LIVE
                    entry["sha256"] = digest
                    entry["updated_at"] = now
                    # Carried forward through the hash match: the next resolve
                    # of this id reports the alias hop rather than hiding it.
                    entry["last_matched_via"] = "alias"
                    paths[path] = handle
                    assigned[path] = handle
                    used_vacant.add(handle)
                    continue

            handle = tid.mint_document_handle()
            while handle in documents:
                handle = tid.mint_document_handle()
            documents[handle] = {
                "path": path,
                "aliases": [],
                "sha256": digest,
                "state": _STATE_LIVE,
                "last_matched_via": "id",
                "created_at": now,
                "updated_at": now,
                "sections": {},
            }
            paths[path] = handle
            assigned[path] = handle

        for handle in vacant:
            if handle in used_vacant:
                continue
            entry = documents[handle]
            if entry.get("state") != _STATE_MISSING:
                entry["state"] = _STATE_MISSING
                entry["updated_at"] = now

        # Drop path-index entries that point at a handle the documents no
        # longer hold (only possible on a hand-edited file).
        for path, handle in list(paths.items()):
            if handle not in documents:
                paths.pop(path, None)

        return assigned

    def commit_indexed(self, hashes: dict[str, str]) -> None:
        """Record the sha256 of the paths this run finished indexing.

        The success half of :meth:`apply_scan`'s same-path rule. A path this
        run scanned but did not finish keeps its previous hash, so
        :func:`document_state` still derives ``stale`` for it and its previous
        record keeps serving its previous text (guaipeca#259, F-2).
        """
        now = int(time.time())
        for path, digest in hashes.items():
            handle = self._data["paths"].get(path)
            entry = self._data["documents"].get(handle) if handle is not None else None
            if entry is None:
                continue
            entry["sha256"] = digest
            entry["state"] = _STATE_LIVE
            entry["updated_at"] = now

    # ---- record backfill bookkeeping -----------------------------------
    #
    # A document indexed before document records existed gets its record by
    # converting the source once outside the normal per-file pass. When that
    # conversion fails the file is unchanged, so the next incremental run takes
    # the same skip branch and would convert it again forever. The entry keeps
    # the failure, keyed to the content it failed for, so the retry happens
    # when the file changes (or on ``--force``, which never takes the skip
    # branch) and not on every run (guaipeca#259, F-11).

    def backfill_failure(self, handle: str, file_hash: str) -> str | None:
        """The recorded backfill error for this content, if the last try failed."""
        entry = self.document(handle)
        failure = (entry or {}).get("backfill_failure")
        if not isinstance(failure, dict) or failure.get("sha256") != file_hash:
            return None
        return failure.get("error") or "conversion failed"

    def note_backfill_failure(self, handle: str, file_hash: str, error: str) -> None:
        """Remember a failed one-time record backfill for this content."""
        entry = self.document(handle)
        if entry is None:
            return
        entry["backfill_failure"] = {
            "sha256": file_hash,
            "error": error,
            "at": int(time.time()),
        }

    def clear_backfill_failure(self, handle: str) -> None:
        """Forget a backfill failure: the record now exists."""
        entry = self.document(handle)
        if entry is not None:
            entry.pop("backfill_failure", None)

    def set_sections(self, handle: str, sections: list[tuple[str, str]]) -> None:
        """Replace one document's section targets.

        *sections* is ``(heading, body)`` for every ``##`` heading that is
        unique in the document, in document order, with the heading line
        excluded from ``body``.  A heading that survives keeps its handle; a
        heading that disappeared is retired, and the registry records an alias
        to a new heading only when exactly one new section has the same body
        digest — the note's "the two sections are the same content" proof.
        """
        entry = self._data["documents"].get(handle)
        if entry is None:
            return
        old = entry.get("sections", {})
        incoming = {
            heading: hashlib.sha256(body.encode("utf-8")).hexdigest()
            for heading, body in sections
        }

        new_sections: dict[str, dict] = {}
        for heading, digest in incoming.items():
            if heading in old:
                info = old[heading]
                info["body_sha256"] = digest
            else:
                info = {
                    "handle": tid.section_handle(handle, heading),
                    "body_sha256": digest,
                }
            new_sections[heading] = info

        retired = [info for heading, info in old.items() if heading not in incoming]
        minted = [
            info
            for heading, info in new_sections.items()
            if heading not in old
        ]

        still_used = {info["handle"] for info in new_sections.values()}

        # An alias whose *source* is a current section handle is dead by
        # construction: a current holder answers before any hop
        # (``canonical_section``), so the edge could only shadow it. Dropping
        # it here keeps the stored table honest and stops the rename-undo
        # sequence from leaving a two-way cycle at rest (guaipeca#259, F-1).
        for current_handle in still_used:
            self._data["section_aliases"].pop(current_handle, None)

        used_retired: set[str] = set()
        for info in minted:
            candidates = [
                retired_info
                for retired_info in retired
                if retired_info["handle"] not in used_retired
                and retired_info.get("body_sha256") == info["body_sha256"]
                and retired_info["handle"] not in still_used
            ]
            if len(candidates) == 1:
                old_handle = candidates[0]["handle"]
                used_retired.add(old_handle)
                self._data["section_aliases"][old_handle] = info["handle"]

        # A retired section with no alias must not keep resolving through a
        # stale chain; forget aliases that pointed at it.
        for retired_info in retired:
            if retired_info["handle"] in used_retired:
                continue
            for old_handle, new_handle in list(
                self._data["section_aliases"].items()
            ):
                if new_handle == retired_info["handle"]:
                    self._data["section_aliases"].pop(old_handle, None)

        entry["sections"] = new_sections


def document_state(registry: TargetRegistry, handle: str) -> str:
    """The state of a document target: ``live``, ``stale`` or ``missing``.

    ``missing`` is what the last index run recorded.  ``stale`` is an overlay
    derived here and never persisted: the source is present at the recorded
    path and its sha256 no longer matches the one the record carries.  A
    registry entry with no record at all is ``missing`` too — the note folds
    "no record exists" into the same state.
    """
    entry = registry.document(handle)
    if entry is None:
        return _STATE_MISSING
    if entry.get("state") == _STATE_MISSING:
        return _STATE_MISSING
    path = entry.get("path")
    expected = entry.get("sha256")
    if path and expected:
        try:
            if os.path.exists(path):
                from .hashing import sha256_file

                if sha256_file(path) != expected:
                    return "stale"
        except OSError:
            pass
    return entry.get("state") or _STATE_LIVE
