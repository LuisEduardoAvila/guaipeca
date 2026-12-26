"""Index-time domain metadata: the taxonomy and its identifier codec.

This module implements the taxonomy half of ``docs/domain-target-model-design.md``
§7 for guaipeca#257:

* the identifier codec (:func:`parse_domain_id`) — grammar §7.1, a value-based
  refusal in the convention :mod:`guaipeca.target_id` already sets;
* the closed taxonomy loader (:func:`load_taxonomy`) — one active version,
  §7.5, refusing a file it cannot trust with a message that names the file and
  the offending value.

The taxonomy instance is deployment data (ruling D3): the repository ships
fixtures, not a domain list. It lives beside the active config file
(``domains.yaml``) and is read once, by the caller that builds the index, before
the per-file loop: a broken deployment file refuses the index run and never
becomes a per-document failure.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .target_id import INVALID_ARGUMENT, CodecRefusal

TAXONOMY_FILENAME = "domains.yaml"

PROVENANCE_DEFAULT = "default"

# §7.1 grammar: ``dom:<namespace>(.<segment>)*@<taxonomy_version>``, lowercase
# ASCII, each segment ``[a-z0-9][a-z0-9-]*``. The version is part of the id, so
# ``dom:finance@1`` and ``dom:finance@2`` are different strings.
_DOMAIN_ID_RE = re.compile(
    r"^dom:([a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)*)@([1-9][0-9]*)$"
)


class DomainConfigError(ValueError):
    """A deployment file the loader refuses.

    Carries the file it came from and the offending value in the message, so
    the index run's refusal names both (``<path>: <message>``). The path is the
    deployment path, never a value read out of the file: a refusal is about this
    file, not about a path the file names.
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

    def unknown_report(self) -> list[dict]:
        """The §7.2 ``default`` report: a report about a target, not a claim.

        It carries no ``taxonomy_version``/``assigned_at_unix`` because §7.3
        timestamps what was *written*; nothing was written for this document.
        """
        return [{"id": self.unknown_id, "provenance": PROVENANCE_DEFAULT}]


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


def load_taxonomy(path: str | os.PathLike) -> Taxonomy:
    """Load and validate the active taxonomy, or raise :class:`DomainConfigError`."""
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
            "exactly one domain must be reserved: true, none is; the reserved "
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
