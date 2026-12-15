"""Guard the schema-to-config-surface coupling (issue #116, test-only).

The config dataclasses in :mod:`guaipeca.config` are the single source of
truth for sections, fields and defaults, but three surfaces next to them are
still hand-written and can drift when a field is added:

- ``from_yaml``'s ``known_sections`` literal warns about a section it parsed,
- ``type_errors()`` validates a hand-written list of fields, so a new field
  can take a wrong-typed value without any check,
- ``config get``/``config set`` resolve keys through derived paths that a
  rewrite could narrow without any test noticing.

None of these tests changes production code. ``PINNED_GAPS`` freezes the
gaps that exist today so a *new* unvalidated field fails the guard while the
known ones are visible and deletable one line at a time.
"""

from __future__ import annotations

import dataclasses
import logging

import pytest
import yaml

from guaipeca.config import GuaipecaConfig
from guaipeca.config_cli import ConfigKeyError, get_value
from guaipeca.config_editor import write_config_value

# Fields that accept a wrong-typed value today, with the reason. This is a
# freeze, not an approval: fixing a gap means deleting its line, not
# loosening the assertion. One entry per line so the diff of a fix is one
# deletion. #109 N5 tracks some of these; #116 is the guard only.
PINNED_GAPS: dict[str, str] = {
    "embedding.model": "str: no type_errors() branch",
    "embedding.preprocess": "bool: no type_errors() branch",
    "embedding.cache_ttl_seconds": "int: no type_errors() branch",
    "embedding.cache_max_entries": "int: no type_errors() branch",
    "chunking.table_aware": "bool: no type_errors() branch",
    "chunking.split_on_headings": "bool: no type_errors() branch",
    "indexing.incremental": "bool: no type_errors() branch",
    "indexing.exclude_dirs": "list: no type_errors() branch",
    "upload.allowed_extensions": (
        "list: no type_errors() branch; __post_init__ silently coerces a string"
    ),
    "embedding.cache_dir": "TypeError: expanduser on a non-str before validation",
    "indexing.data_dir": "TypeError: expanduser on a non-str before validation",
}


def _sections(config: GuaipecaConfig) -> list[str]:
    """Addressable section names: the dataclass-valued fields, sorted."""
    return sorted(
        f.name
        for f in dataclasses.fields(config)
        if dataclasses.is_dataclass(getattr(config, f.name))
    )


def _fields(section) -> list[str]:
    """Field names of one section dataclass, sorted."""
    return sorted(f.name for f in dataclasses.fields(section))


def _config_dict(tmp_path) -> dict:
    """A YAML mapping with every derived section field set to its default."""
    config = GuaipecaConfig()
    data: dict = {
        "corpora": [{"name": "docs", "path": str(tmp_path / "corpus")}],
    }
    for section in _sections(config):
        values: dict = {}
        for f in dataclasses.fields(getattr(config, section)):
            if f.default is not dataclasses.MISSING:
                values[f.name] = f.default
            else:
                values[f.name] = f.default_factory()
        data[section] = values
    return data


def _write(tmp_path, data: dict, name: str = "guaipeca.yaml") -> str:
    path = tmp_path / name
    path.write_text(yaml.dump(data), encoding="utf-8")
    return str(path)


def _bad_value(field: dataclasses.Field) -> object:
    """A value of the wrong shape for *field*, chosen from its annotation.

    Containers are tested before ``str`` because ``list[str]`` contains both,
    and ``bool`` before ``int`` because a bool annotation is the narrower
    check. Optional annotations (``int | None``) still contain the scalar
    name, so they get the same wrong scalar.
    """
    annotation = str(field.type)
    if "list" in annotation or "dict" in annotation:
        return "not-a-container"
    if "bool" in annotation:
        return "not-a-bool"
    if "int" in annotation:
        return "not-an-int"
    if "float" in annotation:
        return "not-an-float"
    return 123


def _unknown_section_warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "guaipeca.config"
        and "Unknown top-level config key" in record.getMessage()
    ]


# ---------------------------------------------------------------------------
# P2: the loader's hand-written known_sections must cover the schema
# ---------------------------------------------------------------------------


def test_loader_does_not_warn_about_known_sections(tmp_path, caplog):
    """A config setting every schema section must load without a warning.

    ``known_sections`` in ``from_yaml`` is hand-written, so a section added to
    the dataclass is parsed but warned about as "Unknown top-level config
    key". Building the YAML from ``dataclasses.fields`` is what makes that
    drift fail here: hand-written fixtures (``test_config.py``'s
    ``_full_config_dict``) simply omit a new section and never trip the
    literal. ``test_unknown_top_level_key_warns`` is the positive control for
    the same warning text.
    """
    path = _write(tmp_path, _config_dict(tmp_path))
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        cfg = GuaipecaConfig.from_yaml(path, apply_env_token=False)

    assert [c.name for c in cfg.corpora] == ["docs"]
    unknown = _unknown_section_warnings(caplog)
    assert unknown == [], (
        "from_yaml warned about a top-level section it parsed: its "
        f"hand-written known_sections has drifted from the schema: {unknown}"
    )


# ---------------------------------------------------------------------------
# P3: every schema field is validated, or pinned as a known gap
# ---------------------------------------------------------------------------


def test_every_field_is_validated_or_pinned(tmp_path):
    """A wrong-typed value for any schema field must be refused or pinned.

    For each derived ``(section, field)`` the siblings stay at their defaults
    and only that field gets ``_bad_value()``, then the file is loaded exactly
    as written (``apply_env_token=False``). A refusal may come from the parse
    tier (``ValueError`` naming the field, e.g. a dataclass constructor
    failure) or from ``type_errors()``; a ``TypeError`` is accepted only for a
    pinned field, because ``__post_init__`` raises before a config exists.
    Anything else is an unchecked field and is reported by name.
    """
    pinned = set(PINNED_GAPS)
    config = GuaipecaConfig()
    derived = {
        f"{section}.{f.name}"
        for section in _sections(config)
        for f in dataclasses.fields(getattr(config, section))
    }
    stale = sorted(pinned - derived)
    assert stale == [], (
        "PINNED_GAPS names fields that are not in the schema any more; delete "
        f"those lines: {stale}"
    )

    offenders: list[str] = []
    for section in _sections(config):
        for f in dataclasses.fields(getattr(config, section)):
            key = f"{section}.{f.name}"
            data = _config_dict(tmp_path)
            data[section][f.name] = _bad_value(f)
            try:
                loaded = GuaipecaConfig.from_yaml(
                    _write(tmp_path, data), apply_env_token=False
                )
            except ValueError as exc:
                if key in str(exc):
                    continue  # parse tier refused it, naming the field
                offenders.append(
                    f"{key}: from_yaml raised ValueError {str(exc)!r}, "
                    f"which does not name {key}"
                )
                continue
            except TypeError as exc:
                if key in pinned:
                    continue  # pinned: raises before a config exists
                offenders.append(
                    f"{key}: from_yaml raised TypeError {str(exc)!r} and "
                    f"{key} is not in PINNED_GAPS"
                )
                continue

            errors = loaded.type_errors()
            if any(key in message for message in errors):
                continue
            if key in pinned:
                continue
            offenders.append(
                f"{key}: a wrong-typed value loads and type_errors() does not "
                f"name it (errors: {errors!r})"
            )

    assert offenders == [], (
        "These schema fields take a wrong-typed value without validation. Add "
        "a type_errors() branch for the field, or pin the gap in PINNED_GAPS "
        "with a one-line reason:\n" + "\n".join(offenders)
    )


# ---------------------------------------------------------------------------
# P4: every schema field resolves through config get and config set
# ---------------------------------------------------------------------------


def test_get_and_set_reach_every_schema_field(tmp_path):
    """``get_value`` and ``write_config_value`` must resolve every schema field.

    Both surfaces derive their section/key lists from the dataclasses today,
    so this is a regression guard: it fails the day a rewrite drops a field or
    mishandles a dtype, without any production symbol being equal to a
    hand-written list. ``write_config_value`` runs with ``dry_run=True`` so the
    fixture stays byte-identical, and a refusal is accepted as long as it is
    not "not found" - that message is what an unreachable section/key produces,
    while the composite fields refuse a block container only after the
    section/key has resolved.
    """
    config = GuaipecaConfig()

    # Anti-vacuity control: the get path really does refuse unknown keys, so a
    # loop that silently resolved nothing could not pass below.
    with pytest.raises(ConfigKeyError):
        get_value(config, "server.nope")

    for section in _sections(config):
        for name in _fields(getattr(config, section)):
            key = f"{section}.{name}"
            try:
                rendered = get_value(config, key)
            except ConfigKeyError as exc:
                pytest.fail(f"config get does not resolve {key}: {exc}")
            assert isinstance(rendered, str), (
                f"config get returned a {type(rendered).__name__} for {key}"
            )
            if key == "server.auth_token":
                # The token resolves but is never rendered: any configured
                # value (including the empty string get can see) is "set".
                assert rendered in {"null", "(set, value hidden)"}

    path = _write(tmp_path, _config_dict(tmp_path))
    loaded = GuaipecaConfig.from_yaml(path, apply_env_token=False)
    baseline_errors = loaded.type_errors()
    assert baseline_errors == [], (
        "the fixture must strict-load, so a set refusal below is about the "
        f"field and not the baseline: {baseline_errors}"
    )
    before = (tmp_path / "guaipeca.yaml").read_bytes()

    for section in _sections(loaded):
        for name in _fields(getattr(loaded, section)):
            key = f"{section}.{name}"
            current = getattr(getattr(loaded, section), name)
            try:
                result = write_config_value(
                    path, section, name, current, dry_run=True
                )
            except ValueError as exc:
                assert "not found" not in str(exc), (
                    f"config set cannot resolve {key}: {exc}"
                )
                continue
            assert isinstance(result, str), (
                f"config set returned a {type(result).__name__} for {key}"
            )

    # The dry run proved every edit without writing one.
    assert (tmp_path / "guaipeca.yaml").read_bytes() == before
