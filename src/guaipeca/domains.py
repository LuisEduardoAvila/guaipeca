"""Index-time domain metadata: taxonomy, overrides and the payload contract.

This module implements ``docs/domain-target-model-design.md`` §7 for
guaipeca#257. It owns four things and nothing else:

* the identifier codec (:func:`parse_domain_id`) — grammar §7.1, a value-based
  refusal in the convention :mod:`guaipeca.target_id` already sets;
* the closed taxonomy loader (:func:`load_taxonomy`) — one active version,
  §7.5, refusing a file it cannot trust with a message that names the file and
  the offending value;
* the per-corpus override parser and merger (:func:`load_overrides`,
  :func:`merge_assignments`, :func:`chunk_view`) plus the payload contract as
  predicates (:func:`validate_payload`) — §7.4's authored-first, dedupe, 8-cap,
  deterministic tie-break, and §7.2/§7.3 as checks a test can call;
* the producer seam's implementation, :class:`DomainAssigner`, built by
  :func:`load_assigner` from those two files.

The taxonomy instance is deployment data (ruling D3): the repository ships
fixtures, not a domain list. A taxonomy lives beside the active config file
(``domains.yaml``); the overrides live in the corpus data dir
(``domains.override.yaml``) beside ``target_registry.json``. Both are read once,
by the caller that builds the index, before the per-file loop: a broken
deployment file refuses the index run and never becomes a per-document failure.

Both files are closed at entry level, so a hand-typed typo cannot be discarded
in silence. A taxonomy domain entry may carry only ``id``, ``label``,
``parent``, ``reserved`` and ``description``; a document entry in the override
file may carry only ``domains`` and ``clear_inferred``. Anything else is
refused with :class:`DomainConfigError` naming the key, at ``R2a`` in
:func:`load_taxonomy` and at ``O6`` in :func:`load_overrides`: a key the parser
does not read is otherwise dropped, so the taxonomy and the override file must
answer the same way to the same class of mistake. ``description`` is in the
taxonomy set because the product's own generator writes it; the loader admits
it, does not require it, and does not keep it on :class:`Domain`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .target_id import INVALID_ARGUMENT, CodecRefusal

logger = logging.getLogger(__name__)

TAXONOMY_FILENAME = "domains.yaml"
OVERRIDE_FILENAME = "domains.override.yaml"

# §7.2: an assignment list is ordered, at most 8 entries, duplicate-free, first
# entry primary. The ceiling applies to the reported list; inferred entries past
# it are dropped, authored input over it is refused (never truncated).
MAX_ASSIGNMENTS = 8

PROVENANCE_AUTHORED = "authored"
PROVENANCE_INHERITED = "inherited"
PROVENANCE_INFERRED = "inferred"
PROVENANCE_DEFAULT = "default"

_STORED_PROVENANCES = (
    PROVENANCE_AUTHORED,
    PROVENANCE_INHERITED,
    PROVENANCE_INFERRED,
)

# §7.1 grammar: ``dom:<namespace>(.<segment>)*@<taxonomy_version>``, lowercase
# ASCII, each segment ``[a-z0-9][a-z0-9-]*``. The version is part of the id, so
# ``dom:finance@1`` and ``dom:finance@2`` are different strings.
#
# Anchored with ``\Z``, not ``$``: ``$`` also matches before a final newline, so
# a YAML block scalar (``id: |``) would smuggle an id outside the grammar into a
# taxonomy that then refuses every override naming the true id (adjudication
# F2).
_DOMAIN_ID_RE = re.compile(
    r"^dom:([a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)*)@([1-9][0-9]*)\Z"
)

# Why codes: ``validate_payload`` returns a list of them, empty meaning valid,
# so a test asserts one code instead of matching prose.
ID_MISSING = "id_missing"
PROVENANCE_INVALID = "provenance_invalid"
DUPLICATE_ID = "duplicate_id"
TOO_MANY_ENTRIES = "too_many_entries"
CONFIDENCE_REQUIRES_INFERRED = "confidence_requires_inferred"
METHOD_REQUIRED = "method_required"
METHOD_FORBIDDEN = "method_forbidden"
ORDERING = "ordering"
TAXONOMY_VERSION_INVALID = "taxonomy_version_invalid"
CONFIDENCE_INVALID = "confidence_invalid"


class DomainConfigError(ValueError):
    """A deployment file the loader refuses.

    Carries the file it came from and the offending value in the message, so
    the index run's refusal names both (``<path>: <message>``). The path is a
    resolved deployment path, never a value read out of the file: a refusal is
    about this file, not about a path the file names.
    """

    def __init__(self, path: str | os.PathLike, message: str):
        self.path = Path(path)
        self.message = message
        super().__init__(f"{self.path}: {message}")


@dataclass(frozen=True)
class DomainId:
    """A parsed ``dom:<namespace>@<version>`` id."""

    id: str
    namespace: str
    version: int


@dataclass(frozen=True)
class Domain:
    """One taxonomy entry, as the file declared it."""

    id: str
    label: str
    parent: str | None = None
    reserved: bool = False


@dataclass(frozen=True)
class Taxonomy:
    """A validated, closed taxonomy: version, members, reserved unknown id."""

    version: int
    ids: frozenset[str]
    entries: tuple[Domain, ...]
    unknown_id: str
    source_path: Path


@dataclass(frozen=True)
class Overrides:
    """A parsed override file: version plus the authored documents, file order."""

    version: int
    documents: dict[str, dict] = field(default_factory=dict)
    source_path: Path | None = None
    # False for the "taxonomy present, no override file" case
    # (``load_assigner``), which is a legitimate way to install a taxonomy with
    # nothing classified: the key-form guard only judges keys a file actually
    # wrote.
    source_exists: bool = True


def labels_by_id(taxonomy: Taxonomy | None) -> dict[str, str]:
    """The active taxonomy's id to label map; ``{}`` when none is active.

    A label is not part of a stored assignment (guaipeca#257 stores the id and
    its provenance, never the label), so a reader that wants one has to join
    the stored id against the taxonomy loaded beside the config.  This is that
    join, and it is deliberately total: a stored id the taxonomy no longer
    holds is simply absent from the map, which lets the caller report the id
    without a label instead of refusing the read (guaipeca#252, P2).
    """
    if taxonomy is None:
        return {}
    return {entry.id: entry.label for entry in taxonomy.entries}


def parse_domain_id(value: Any) -> DomainId | CodecRefusal:
    """Parse a domain id, or return a :class:`CodecRefusal` (never raise)."""
    if not isinstance(value, str) or not value:
        return CodecRefusal(INVALID_ARGUMENT, "domain id is empty")
    match = _DOMAIN_ID_RE.match(value)
    if match is None:
        return CodecRefusal(
            INVALID_ARGUMENT,
            "domain id must be 'dom:<namespace>@<version>' with lowercase "
            f"[a-z0-9-] segments: {value!r}",
        )
    return DomainId(
        id=value, namespace=match.group(1), version=int(match.group(2))
    )


def _is_version(value: Any) -> bool:
    # ``bool`` is an ``int`` subclass; ``taxonomy_version: true`` is not a version.
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_confidence(value: Any) -> bool:
    # §7.3 gives ``confidence`` as a number; ``bool`` is an ``int`` subclass and
    # is not one. A validator must report the malformed value it exists to
    # describe, never raise on it (adjudication I1).
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _unknown_keys_message(unknown_keys: Iterable[Any], entry_name: str) -> str:
    """The one refusal both closed files give for a key the parser does not read.

    R2a and O6 have to answer the same class of mistake the same way, so the
    sentence is written once. A YAML mapping key is not necessarily a string
    (``1:``, ``on:`` and ``null:`` load as ``int``, ``bool`` and ``None``), and
    ``", ".join`` raises ``TypeError`` on one — neither the documented refusal
    nor a :class:`DomainConfigError`, and only that type is caught above the
    loader (guaipeca#263, P2-1). ``str`` renders every scalar key PyYAML can
    construct as readable text (``True`` and ``None`` included, as the parser
    resolved them), so the refusal names the key instead of raising.
    """
    named = ", ".join(sorted(str(key) for key in unknown_keys))
    return f"unknown key(s) {named} in the entry for {entry_name}"


def load_taxonomy(path: str | os.PathLike) -> Taxonomy:
    """Load and validate the active taxonomy, or raise :class:`DomainConfigError`.

    The file is read as one plain read, with no atomicity of its own: keep it
    quiescent while an index runs, and replace it atomically (write a new file,
    then rename) — a valid prefix of a taxonomy is indistinguishable from a
    completed write, so a half-written file that happens to parse would be
    accepted.
    """
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise DomainConfigError(path, f"cannot read the taxonomy: {e}") from e
    except yaml.YAMLError as e:
        raise DomainConfigError(path, f"the taxonomy is not valid YAML: {e}") from e

    # R1 — top-level mapping, integer version >= 1, non-empty domains list.
    if not isinstance(raw, dict):
        raise DomainConfigError(path, "the taxonomy must be a mapping")
    version = raw.get("taxonomy_version")
    if not _is_version(version):
        raise DomainConfigError(
            path,
            "'taxonomy_version' must be an integer >= 1: "
            f"{raw.get('taxonomy_version')!r}",
        )
    raw_domains = raw.get("domains")
    if not isinstance(raw_domains, list) or not raw_domains:
        raise DomainConfigError(path, "'domains' must be a non-empty list")

    entries: list[Domain] = []
    seen: set[str] = set()
    for raw_entry in raw_domains:
        # R2 — every entry a mapping with string id and label.
        if not isinstance(raw_entry, dict):
            raise DomainConfigError(
                path, f"a domain entry must be a mapping: {raw_entry!r}"
            )
        # R2a — no unknown keys inside a taxonomy domain entry (typo safety).
        # The rule and its key set are stated once, in this module's docstring.
        unknown_keys = set(raw_entry) - {
            "id",
            "label",
            "parent",
            "reserved",
            "description",
        }
        if unknown_keys:
            # A well-formed entry is named by its id, exactly as before. One whose
            # id is missing or not a string has no name, and ``None`` locates no
            # entry, so the whole mapping is rendered instead (guaipeca#263, P3-1).
            entry_id = raw_entry.get("id")
            entry_name = (
                repr(entry_id) if isinstance(entry_id, str) else repr(raw_entry)
            )
            raise DomainConfigError(
                path, _unknown_keys_message(unknown_keys, entry_name)
            )
        domain_id = raw_entry.get("id")
        label = raw_entry.get("label")
        if not isinstance(domain_id, str) or not isinstance(label, str):
            raise DomainConfigError(
                path,
                "a domain entry needs a string 'id' and 'label': "
                f"{raw_entry!r}",
            )
        # R3 — the §7.1 grammar.
        parsed = parse_domain_id(domain_id)
        if isinstance(parsed, CodecRefusal):
            raise DomainConfigError(path, parsed.message)
        # R4 — the id's version is the file's version.
        if parsed.version != version:
            raise DomainConfigError(
                path,
                f"domain id {domain_id!r} carries version {parsed.version} but "
                f"the taxonomy version is {version}",
            )
        # R5 — unique ids.
        if domain_id in seen:
            raise DomainConfigError(path, f"duplicate domain id: {domain_id!r}")
        seen.add(domain_id)
        reserved = raw_entry.get("reserved", False)
        if not isinstance(reserved, bool):
            raise DomainConfigError(
                path, f"'reserved' must be a boolean: {domain_id!r}"
            )
        parent = raw_entry.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise DomainConfigError(
                path, f"'parent' must be a domain id: {domain_id!r}"
            )
        entries.append(
            Domain(id=domain_id, label=label, parent=parent, reserved=reserved)
        )

    # R6 — the reserved ``unknown`` member exists exactly once per version.
    reserved_entries = [entry for entry in entries if entry.reserved]
    expected_unknown = f"dom:unknown@{version}"
    if not reserved_entries:
        raise DomainConfigError(
            path,
            f"exactly one domain must be reserved: true, none is; the reserved "
            f"member is {expected_unknown!r}",
        )
    if len(reserved_entries) > 1:
        named = ", ".join(entry.id for entry in reserved_entries)
        raise DomainConfigError(
            path, f"exactly one domain may be reserved: true, found {named}"
        )
    if reserved_entries[0].id != expected_unknown:
        raise DomainConfigError(
            path,
            f"the reserved domain must be {expected_unknown!r}: "
            f"{reserved_entries[0].id!r}",
        )

    # R7 — a parent names a member of this file and is a strict dotted ancestor.
    by_id = {entry.id: entry for entry in entries}
    for entry in entries:
        if entry.parent is None:
            continue
        parent = by_id.get(entry.parent)
        if parent is None:
            raise DomainConfigError(
                path,
                f"parent {entry.parent!r} of {entry.id!r} is not a domain in "
                "this taxonomy",
            )
        child = parse_domain_id(entry.id)
        parent_parsed = parse_domain_id(parent.id)
        if not child.namespace.startswith(parent_parsed.namespace + "."):
            raise DomainConfigError(
                path,
                f"parent {entry.parent!r} is not a dotted ancestor of "
                f"{entry.id!r}",
            )

    return Taxonomy(
        version=version,
        ids=frozenset(seen),
        entries=tuple(entries),
        unknown_id=expected_unknown,
        source_path=path,
    )


def load_overrides(path: str | os.PathLike, taxonomy: Taxonomy) -> Overrides:
    """Load and validate the authored overrides, or raise :class:`DomainConfigError`."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise DomainConfigError(path, f"cannot read the overrides: {e}") from e
    except yaml.YAMLError as e:
        raise DomainConfigError(
            path, f"the override file is not valid YAML: {e}"
        ) from e

    if not isinstance(raw, dict):
        raise DomainConfigError(path, "the override file must be a mapping")
    # O1 — the file's version is the active taxonomy's version (§7.5): an id
    # from another version is not a member of the active taxonomy.
    version = raw.get("taxonomy_version")
    if not _is_version(version):
        raise DomainConfigError(
            path,
            "'taxonomy_version' must be an integer >= 1: "
            f"{raw.get('taxonomy_version')!r}",
        )
    if version != taxonomy.version:
        raise DomainConfigError(
            path,
            f"taxonomy_version {version} does not match the active taxonomy "
            f"version {taxonomy.version} ({taxonomy.source_path})",
        )

    raw_documents = raw.get("documents", {})
    # O2 — a mapping of non-empty string paths to mappings.
    if not isinstance(raw_documents, dict):
        raise DomainConfigError(path, "'documents' must be a mapping")
    documents: dict[str, dict] = {}
    for source_path, raw_entry in raw_documents.items():
        if not isinstance(source_path, str) or not source_path:
            raise DomainConfigError(
                path, f"a document path must be a non-empty string: {source_path!r}"
            )
        if not isinstance(raw_entry, dict):
            raise DomainConfigError(
                path, f"a document entry must be a mapping: {source_path!r}"
            )
        # O6 — no unknown keys inside a document entry (typo safety; same rule
        # as R2a).
        unknown_keys = set(raw_entry) - {"domains", "clear_inferred"}
        if unknown_keys:
            raise DomainConfigError(
                path, _unknown_keys_message(unknown_keys, repr(source_path))
            )
        raw_ids = raw_entry.get("domains")
        # O3 — a list of strings; empty is legal and means "none applies".
        if not isinstance(raw_ids, list):
            raise DomainConfigError(
                path,
                f"'domains' must be a list of domain ids for {source_path!r}: "
                f"{raw_ids!r}",
            )
        authored: list[str] = []
        for value in raw_ids:
            # O4 — every id parses and is a member of the closed taxonomy.
            parsed = parse_domain_id(value)
            if isinstance(parsed, CodecRefusal):
                raise DomainConfigError(path, parsed.message)
            if value not in taxonomy.ids:
                raise DomainConfigError(
                    path,
                    f"domain id {value!r} for {source_path!r} is not a member "
                    "of the active taxonomy",
                )
            if value == taxonomy.unknown_id:
                raise DomainConfigError(
                    path,
                    f"domain id {value!r} is the reserved default report, not "
                    f"a stored classification: {source_path!r}",
                )
            # O5 — duplicate-free; authored input is never silently truncated.
            if value in authored:
                raise DomainConfigError(
                    path,
                    f"duplicate domain id {value!r} for {source_path!r}",
                )
            authored.append(value)
        if len(authored) > MAX_ASSIGNMENTS:
            raise DomainConfigError(
                path,
                f"{len(authored)} authored domain ids for {source_path!r} "
                f"exceed the {MAX_ASSIGNMENTS}-entry ceiling; authored input is "
                "refused, not truncated",
            )
        clear_inferred = raw_entry.get("clear_inferred", False)
        if not isinstance(clear_inferred, bool):
            raise DomainConfigError(
                path, f"'clear_inferred' must be a boolean: {source_path!r}"
            )
        documents[source_path] = {
            "domains": authored,
            "clear_inferred": clear_inferred,
        }

    return Overrides(
        version=version, documents=documents, source_path=path, source_exists=True
    )


def merge_assignments(
    authored: list[dict], inferred: list[dict]
) -> list[dict]:
    """The §7.4 reported list: authored in file order, then inferred.

    Authored entries are never dropped or reordered — an authored claim outranks
    an inference for the same id, so an inferred duplicate is discarded. Retained
    inferred entries keep their own ``provenance`` and ``confidence``. The 8-cap
    drops inferred entries only. Equal confidence breaks by id ascending (D6).
    """
    merged = [dict(entry) for entry in authored]
    claimed = {entry.get("id") for entry in merged}
    candidates = [
        entry for entry in inferred if entry.get("id") not in claimed
    ]
    candidates.sort(
        key=lambda entry: (
            -float(entry.get("confidence") or 0.0),
            str(entry.get("id") or ""),
        )
    )
    for entry in candidates:
        if len(merged) >= MAX_ASSIGNMENTS:
            break
        merged.append(dict(entry))
        claimed.add(entry.get("id"))
    return merged


def chunk_view(entries: list[dict]) -> list[dict]:
    """A document's entries as the chunk inherits them (§7.6).

    ``provenance`` becomes ``inherited``, ``method`` is dropped and
    ``confidence`` is forced to ``None`` — §7.3's rule then holds on the chunk
    too. ``id``, ``taxonomy_version`` and ``assigned_at_unix`` are carried from
    the document's entry, because the chunk makes no assignment of its own.
    """
    return [
        {
            "id": entry.get("id"),
            "provenance": PROVENANCE_INHERITED,
            "confidence": None,
            "taxonomy_version": entry.get("taxonomy_version"),
            "assigned_at_unix": entry.get("assigned_at_unix"),
        }
        for entry in entries
    ]


def validate_payload(entries: Any) -> list[str]:
    """§7.2/§7.3 as predicates: the list of violations, empty meaning valid.

    One code per broken rule, so a test names the rule it checks.

    **The trust boundary this function sits on (adjudication F6, ruling D1).**
    Nothing on the write path calls this: a provider payload is persisted as the
    provider returned it. What *is* enforced in production is everything an
    operator can get wrong, by the two loaders — §7.1's grammar, closed
    membership and id-version equality, and §7.2's duplicate-free/8-entry rules
    (``load_taxonomy`` R3/R4, ``load_overrides`` O3-O5, refused with the file
    and the offending value named) — while provenance, ordering and §7.3's
    confidence/method rules hold by construction because the only in-tree
    producer is :class:`DomainAssigner`, whose entries come from
    :func:`merge_assignments`. The seam itself enforces none of this: a payload
    that violates §7.2/§7.3 reaches ``document_records.json`` unchanged.

    That is acceptable only while ``DomainAssigner`` is the sole producer, which
    is ruling D1's shape (an injected ``inferred`` list in tests, no shipped
    classifier). **A future producer — a classifier, #252's discovery — must
    not reach storage through this seam unvalidated:** either its entries must
    pass this function (empty result) before they are returned, or the indexer
    must gain a refusal and a per-document failure policy for a payload that
    does not. Until then this is a test helper, deliberately, not an unenforced
    promise.
    """
    violations: list[str] = []
    if not isinstance(entries, list):
        return ["not_a_list"]
    if len(entries) > MAX_ASSIGNMENTS:
        violations.append(TOO_MANY_ENTRIES)

    seen: set[str] = set()
    last_inferred_confidence: float | None = None
    seen_non_authored = False
    for entry in entries:
        if not isinstance(entry, dict):
            violations.append(ID_MISSING)
            continue
        domain_id = entry.get("id")
        if not isinstance(domain_id, str) or not domain_id:
            violations.append(ID_MISSING)
            continue
        if domain_id in seen:
            violations.append(DUPLICATE_ID)
            continue
        seen.add(domain_id)

        provenance = entry.get("provenance")
        if provenance not in _STORED_PROVENANCES:
            violations.append(PROVENANCE_INVALID)
            continue

        version = entry.get("taxonomy_version")
        if not _is_version(version):
            violations.append(TAXONOMY_VERSION_INVALID)

        confidence = entry.get("confidence")
        method = entry.get("method")
        if provenance == PROVENANCE_INFERRED:
            if confidence is None:
                # §7.3 requires a confidence on an inference; a null one is
                # indistinguishable from an authored entry's.
                violations.append(CONFIDENCE_REQUIRES_INFERRED)
            elif not _is_confidence(confidence):
                violations.append(CONFIDENCE_INVALID)
            if not isinstance(method, str) or not method:
                violations.append(METHOD_REQUIRED)
        else:
            if confidence is not None:
                violations.append(CONFIDENCE_REQUIRES_INFERRED)
            if method is not None:
                violations.append(METHOD_FORBIDDEN)

        # §7.4 order: authored entries first, then inferred by descending
        # confidence. A stored list is reported in this order.
        if provenance != PROVENANCE_AUTHORED:
            seen_non_authored = True
        elif seen_non_authored:
            violations.append(ORDERING)
        if provenance == PROVENANCE_INFERRED and _is_confidence(confidence):
            if last_inferred_confidence is not None and \
                    float(confidence) > last_inferred_confidence:
                violations.append(ORDERING)
            last_inferred_confidence = float(confidence)

    return violations


def _stamped_entries(
    ids: list[str], taxonomy: Taxonomy, assigned_at_unix: int
) -> list[dict]:
    """The authored entries for one document's override list, in file order."""
    return [
        {
            "id": domain_id,
            "provenance": PROVENANCE_AUTHORED,
            "confidence": None,
            "taxonomy_version": taxonomy.version,
            "assigned_at_unix": assigned_at_unix,
        }
        for domain_id in ids
    ]


class DomainAssigner:
    """The producer seam's domain implementation (§7.4), one per corpus.

    ``__call__(handle, source_path)`` returns ``{"domains": [...]}`` for a
    document the override file names, and ``None`` for every other document —
    no stored list, which the reader reports as ``default`` (§7.2). It never
    raises: a provider that raises aborts the entire ``index()`` call, so a
    document that cannot be classified returns nothing and the run publishes
    the rest.
    """

    def __init__(self, taxonomy: Taxonomy, overrides: Overrides):
        self.taxonomy = taxonomy
        self.overrides = overrides

    @property
    def taxonomy_version(self) -> int:
        return self.taxonomy.version

    def authored_ids(self, source_path: str) -> list[str] | None:
        entry = self.overrides.documents.get(source_path)
        if entry is None:
            return None
        return list(entry["domains"])

    def __call__(self, handle: str, source_path: str) -> dict | None:
        try:
            return self._payload(source_path)
        except Exception as e:
            # Deliberately blind: the seam must not abort index().
            logger.warning(
                f"Cannot classify {source_path} for domains: {e}; "
                "leaving the document unclassified"
            )
            return None

    def _payload(self, source_path: str) -> dict | None:
        authored_ids = self.authored_ids(source_path)
        if authored_ids is None:
            # No override entry: no stored list at all. An empty authored list
            # is a different fact and still produces a payload.
            return None
        stamped = int(time.time())
        authored = _stamped_entries(authored_ids, self.taxonomy, stamped)
        return {"domains": merge_assignments(authored, [])}

    def chunk_metadata(self, payload: dict, handle: str) -> dict:
        """The §7.6 chunk-side view of a document payload (the seam's hook).

        The indexer copies a payload opaque unless the provider supplies this
        method (guaipeca#259's contract). Here the document's entries become
        ``inherited`` on every chunk it owns: same ids, no confidence, no method
        (§7.6, §7.3).
        """
        metadata = dict(payload)
        entries = metadata.get("domains")
        if isinstance(entries, list):
            metadata["domains"] = chunk_view(entries)
        return metadata

    def fingerprint(self, source_path: str) -> str:
        """A digest of *this document's assignment inputs* (§7.4, T7).

        ``(taxonomy_version, override entry or null)`` — ids are in it because
        any change that can alter a stored id must reclassify; labels are not,
        so a label typo fix does not reindex a corpus. ``json.dumps`` with sorted
        keys keeps the digest stable across machines and dict ordering.
        """
        entry = self.overrides.documents.get(source_path)
        canonical = json.dumps(
            [self.taxonomy.version, entry],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def report_unmatched(self, scanned: Iterable[str]) -> None:
        """Warn about override paths the run that just finished did not scan.

        ``scanned`` is that run's scan — not "the documents the provider was
        called for". A document the incremental branch skipped was scanned and
        its override key matches it, so it must never be reported as unmatched
        (adjudication F1); that comparison is what makes this warning honest on
        a no-change reindex.

        A relative/absolute mismatch is a no-match by design (keys are compared
        verbatim to the scanned path), so the warning is the only way to see a
        typo: it names the entries that matched no scanned document — a typo, a
        deleted file, or an entry in a corpus whose scan found nothing. Called
        per corpus after its index run, with that run's scanned paths.
        """
        unmatched = sorted(set(self.overrides.documents) - set(scanned))
        if unmatched:
            logger.warning(
                "domains.override.yaml names %d path(s) no scanned document "
                "matched (paths are compared to the scanned path verbatim): %s",
                len(unmatched),
                ", ".join(unmatched),
            )


def _other_form_hint(key: str, corpus_root: str) -> str | None:
    """Name the key form a key was probably written in, when it is not the walked one.

    Only a hint for the refusal message: the comparison itself is verbatim, and
    nothing downstream normalises. Each branch is one of the three forms a
    hand-written override takes (guaipeca#292, check-environment §6.2):
    corpus-relative, absolute, or the walked form with a ``./`` prefix.
    """
    root = corpus_root.rstrip("/")
    if os.path.isabs(key):
        return (
            "an absolute path (the walk emits the corpus path as configured, "
            "which may be relative)"
        )
    if key.startswith("./"):
        return f"the walked form with a './' prefix; write {key[2:]!r}"
    if root and root != "." and not key.startswith(root + "/") and "/" in key:
        relative = key.split("/", 1)[1]
        return f"corpus-relative; write {os.path.join(root, relative)!r}"
    return None


def _nearest_scanned(key: str, scanned: set[str]) -> str | None:
    """The scanned path closest to ``key``: longest shared suffix, then name.

    Trailing components first (a typo in a directory still finds the file), then
    a common-prefix count on the basename, so ``cc.md``'s nearest is ``c.md``
    and not the first file in the corpus. A key identical to no path but in a
    wrong form shares its whole tail, so the first rule alone finds it.
    """
    key_parts = [part for part in key.replace(os.sep, "/").split("/") if part]
    key_name = key_parts[-1] if key_parts else ""
    best: str | None = None
    best_score: tuple[int, int] = (-1, -1)
    for path in sorted(scanned):
        parts = [part for part in path.replace(os.sep, "/").split("/") if part]
        score = 0
        for left, right in zip(reversed(key_parts), reversed(parts)):
            if left != right:
                break
            score += 1
        name = parts[-1] if parts else ""
        shared = 0
        for left, right in zip(key_name, name):
            if left != right:
                break
            shared += 1
        candidate = (score, shared)
        if candidate > best_score:
            best, best_score = path, candidate
    return best


def check_override_keys(
    overrides: Overrides,
    corpus_root: str | os.PathLike,
    scanned: Iterable[str],
    *,
    require_complete: bool = False,
) -> dict | None:
    """Refuse an override whose keys are not the strings this scan emitted.

    A pre-flight, run where the scan is known and before any document is
    classified: a key form the walk did not emit matches **nothing**, and
    without this check that is a log line — the run exits 0 and publishes a
    payload whose every metric is zero (guaipeca#292, check-environment §6.1).

    Every authored key must match this scan: a partially typo'd override that
    matched "some" would silently leave the page a row needs unclassified.
    ``require_complete`` adds the other direction — every scanned document must
    be named — and defaults to **off**, because an override that names a subset
    is legal: the rest report ``dom:unknown`` (guaipeca#257), and the fixture's
    own smoke run relies on it. A projection that emits one key per live page
    has no such excuse, so it checks with ``require_complete=True``: the loader
    cannot tell an author that a document was forgotten, and that check can.

    The comparison is **verbatim** against ``scanned`` as walked: the walk emits
    ``os.path.join(root, filename)`` from ``corpus.path`` as configured
    (``index.py`` ``_scan_files``), never resolved, so a resolved or
    corpus-relative key is a mismatch by design. Returns ``None`` when the
    override agrees with the scan, else the structured mismatch
    ``{wrong_form, missing, examples}`` — a pure value, so this is testable
    without an index.
    """
    if not overrides.source_exists:
        # A taxonomy with no override file classifies nothing by design
        # (``load_assigner``); there are no keys to judge.
        return None
    scanned_set = set(scanned)
    authored = set(overrides.documents)
    unmatched = sorted(authored - scanned_set)
    if not unmatched:
        # A key form that is right for every key still has to cover the corpus:
        # an override that names nothing the walk found is refused below; this
        # side refuses an override that leaves a scanned document out.
        missing = sorted(scanned_set - authored) if require_complete else []
        if missing:
            return {
                "wrong_form": 0,
                "missing": len(missing),
                "examples": [(None, path, None) for path in missing[:3]],
            }
        return None

    examples = [
        (
            key,
            _nearest_scanned(key, scanned_set),
            _other_form_hint(key, os.fspath(corpus_root)),
        )
        for key in unmatched[:3]
    ]
    return {
        "wrong_form": len(unmatched),
        "missing": 0,
        "examples": examples,
    }


def override_key_refusal(
    overrides: Overrides,
    corpus_root: str | os.PathLike,
    mismatch: dict,
) -> DomainConfigError:
    """The :class:`DomainConfigError` a key-form mismatch is refused with.

    Same shape as the loaders' refusals (file, then the offending value), so the
    index run reports it as ``refused_reason: "domain_config"`` and nothing is
    published (``index.py``). Names the override, the walked root it was
    compared against, the count in each wrong form, and up to three
    key/nearest-path pairs.
    """
    source = overrides.source_path or Path(OVERRIDE_FILENAME)
    root = os.fspath(corpus_root)
    if mismatch["wrong_form"]:
        examples = "; ".join(
            f"{key!r} has no scanned match (nearest scanned path "
            f"{nearest!r}" + (f"; it looks like {hint}" if hint else "") + ")"
            for key, nearest, hint in mismatch["examples"]
        )
        message = (
            f"{mismatch['wrong_form']} document key(s) match no scanned path "
            f"in {root!r} (compared verbatim to the walked root, which is the "
            f"corpus path as configured). {examples}"
        )
    else:
        missing = "; ".join(repr(path) for _, path, _ in mismatch["examples"])
        more = (
            f" and {mismatch['missing'] - len(mismatch['examples'])} more"
            if mismatch["missing"] > len(mismatch["examples"])
            else ""
        )
        message = (
            f"{mismatch['missing']} scanned document(s) under {root!r} have no "
            f"entry in this override (compared verbatim to the walked root): "
            f"{missing}{more}. Every corpus page needs exactly one key; the "
            "reserved dom:unknown id is a report, not a way to leave a page out."
        )
    return DomainConfigError(source, message)


def taxonomy_path_for(
    config_path: str | os.PathLike | None,
) -> Path | None:
    """Where the deployment taxonomy lives: beside the active config file.

    ``None`` for a programmatically constructed config, which has no file to
    sit beside (ruling D3: the feature is off, with no file reads at all). The
    path is returned whether or not it exists, so a caller can name the file it
    looked for in a refusal.
    """
    if config_path is None:
        return None
    return Path(config_path).resolve().parent / TAXONOMY_FILENAME


def load_assigner(
    config_path: str | os.PathLike | None,
    corpus_dir: str | os.PathLike,
    *,
    taxonomy: Taxonomy | None = None,
) -> DomainAssigner | None:
    """Build the corpus's assigner, or ``None`` when the feature is off.

    The taxonomy is discovered by convention next to the *active config file*
    (one active version, §7.5; copies per corpus would let corpora drift onto
    different versions). ``config_path`` is ``None`` for a programmatically
    constructed config, which gets the feature off with no file reads at all.

    ``taxonomy`` is an already-loaded taxonomy for a caller that serves several
    corpora in one run: it is parsed once and handed to each, so one run cannot
    classify two corpora under two reads of the same file (adjudication F3). It
    is the parsed object, never a path; ``None`` means "load it here".

    Raises :class:`DomainConfigError` when the taxonomy is present and invalid,
    or when an override file exists without a taxonomy (its membership cannot
    be checked). The caller reports that refusal on the index path and keeps
    every read route working: a broken deployment file is not a query error.
    """
    corpus_dir = Path(corpus_dir)
    override_path = corpus_dir / OVERRIDE_FILENAME
    taxonomy_path = taxonomy_path_for(config_path)
    if taxonomy is None:
        if taxonomy_path is None:
            if override_path.exists():
                raise DomainConfigError(
                    override_path,
                    "an override file needs an active taxonomy: "
                    + TAXONOMY_FILENAME
                    + " was not found (no config file to resolve it beside)",
                )
            return None
        if not taxonomy_path.exists():
            if override_path.exists():
                raise DomainConfigError(
                    override_path,
                    "an override file needs an active taxonomy: "
                    f"{taxonomy_path} does not exist",
                )
            return None
        taxonomy = load_taxonomy(taxonomy_path)
    if override_path.exists():
        overrides = load_overrides(override_path, taxonomy)
    else:
        overrides = Overrides(
            version=taxonomy.version, documents={}, source_exists=False
        )
    return DomainAssigner(taxonomy, overrides)
