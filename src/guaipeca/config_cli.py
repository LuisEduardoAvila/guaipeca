"""Config inspection helpers for ``guaipeca config validate`` / ``config get``.

``validate`` loads the file the way ``serve`` does (including the
``GUAIPECA_AUTH_TOKEN`` override), reports every type violation and every HTTP
startup-guard refusal, and treats :meth:`GuaipecaConfig.validate` items as
warnings. ``get`` reads the same effective config but never validates it, so it
still works on a file ``config set`` is repairing.

The module deliberately does not import ``guaipeca.mcp_sdk.http`` at import
time: ``tests/test_lazy_imports.py`` requires importing ``guaipeca.cli`` to stay
light, and the guard is only needed once ``validate`` actually runs.
"""

from __future__ import annotations

import dataclasses
import json

import yaml

from .config import GuaipecaConfig, _zone_scoped_host_error


class ConfigDecodeError(Exception):
    """A config could not be decoded; the message is safe to print verbatim."""


class ConfigKeyError(Exception):
    """A ``config get`` key could not be resolved."""


_LineBreak = ("\n", "\r", "\u0085", "\u2028", "\u2029")


def _one_line(text: str) -> str:
    """Collapse whitespace so a refusal is always a single line."""
    collapsed = " ".join(text.split())
    return collapsed or "unknown error"


def decode_detail(exc: BaseException) -> str:
    """Turn a loader exception into a value-free, one-line explanation.

    A YAML parser message quotes the offending line, which can carry a token,
    so it is reduced to ``problem_mark`` only. ``KeyError``'s ``str`` is just
    the key name, so it is phrased for the operator. A ``TypeError`` or
    ``AttributeError`` reports its class plus fixed text: the exception's
    ``str`` quotes the value that had the wrong shape, which may be a secret.
    """
    if isinstance(exc, KeyError):
        missing = exc.args[0] if exc.args else "?"
        return f"a corpora entry is missing the required key {missing!r}"
    if isinstance(exc, yaml.YAMLError):
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            return (
                f"invalid YAML at line {mark.line + 1}, column {mark.column + 1}"
            )
        return "invalid YAML"
    if isinstance(exc, RecursionError):
        # Past the parser's recursion budget: same refusal the editor gives
        # ("too deeply nested to edit"), in the ``invalid YAML`` family.
        return "invalid YAML: document is too deeply nested"
    if isinstance(exc, (TypeError, AttributeError)):
        # Never str(exc): it quotes the offending value, which may be a token
        # the caller is repairing. The class name is all the operator needs.
        return f"{type(exc).__name__}: invalid config value"
    return _one_line(str(exc))


def decode_config(path: str) -> GuaipecaConfig:
    """Load *path* without type validation, or raise :class:`ConfigDecodeError`.

    Type validation is deferred to :func:`validate_config` so it can report
    every violation. Values that could not be decoded cannot be checked, so a
    decode failure stops here with one error.
    """
    try:
        return GuaipecaConfig.from_yaml(path, validate_types=False)
    except (
        ValueError,
        KeyError,
        yaml.YAMLError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        raise ConfigDecodeError(decode_detail(exc)) from None


def _type_ok(values) -> bool:
    return values is None or (
        isinstance(values, list) and all(isinstance(v, str) for v in values)
    )


def validate_config(
    config: GuaipecaConfig, transport: str | None = None
) -> tuple[list[str], list[str]]:
    """Return ``(errors, warnings)`` for *config*, mirroring what ``serve`` checks.

    Type errors come first, then the HTTP startup guards. Server guards run
    only for a transport that opens a socket, and each is collected
    independently so one refusal does not hide another; the UI guards run
    unconditionally because the UI process always binds. A guard is skipped
    when its input is the wrong type: the type error above already names it,
    and calling the guard would turn that report into a crash.

    *transport* is the ``serve --transport`` override when one was given; it is
    resolved with the same ``override or config.server.transport`` expression
    ``serve`` uses, so ``validate --transport http`` judges the process that
    command would actually start rather than the file as written.
    """
    errors = config.type_errors()
    warnings = config.validate()

    effective_transport = transport or config.server.transport
    # type_errors() gates the zone refusal on the file's transport; a
    # --transport http override of a stdio file must still report it (#227).
    if (
        effective_transport != "stdio"
        and isinstance(config.server.host, str)
        and "%" in config.server.host
    ):
        zone_error = _zone_scoped_host_error(config.server.host)
        if zone_error not in errors:
            errors.append(zone_error)
    from .mcp_sdk.http import (
        _allowed_origin_patterns,
        _check_bind_exposure_and_announce,
        _validate_allowed_hosts,
    )

    if effective_transport in ("http", "both"):
        if isinstance(config.server.host, str):
            try:
                _check_bind_exposure_and_announce(
                    config.server.host,
                    config.server.auth_token,
                    announce=False,
                )
            except ValueError as exc:
                errors.append(str(exc))

        if _type_ok(config.server.allowed_origins):
            try:
                _allowed_origin_patterns(config.server.allowed_origins)
            except ValueError as exc:
                errors.append(str(exc))

        if _type_ok(config.server.allowed_hosts):
            try:
                _validate_allowed_hosts(config.server.allowed_hosts)
            except ValueError as exc:
                errors.append(str(exc))

    # The UI opens its own socket regardless of server.transport, so its bind
    # guard and Host allowlist are checked unconditionally. The effective token
    # is ui.auth_token, falling back to server.auth_token.
    if isinstance(config.ui.host, str):
        try:
            _check_bind_exposure_and_announce(
                config.ui.host,
                config.effective_ui_auth_token,
                announce=False,
                section="ui",
                env_var="GUAIPECA_UI_AUTH_TOKEN",
            )
        except ValueError as exc:
            errors.append(str(exc))

    if _type_ok(config.ui.allowed_hosts):
        try:
            _validate_allowed_hosts(config.ui.allowed_hosts, key="ui.allowed_hosts")
        except ValueError as exc:
            errors.append(str(exc))

    return errors, warnings


def _section_names(config: GuaipecaConfig) -> list[str]:
    """Section names derived from the config dataclass, sorted."""
    return sorted(
        f.name
        for f in dataclasses.fields(config)
        if dataclasses.is_dataclass(getattr(config, f.name))
    )


def _field_names(section) -> list[str]:
    return sorted(f.name for f in dataclasses.fields(section))


def _render(value) -> str:
    """Render an effective value for a script: bare scalar, JSON composite.

    Total on every value PyYAML can decode. ``json.dumps`` alone is not: YAML
    turns an unquoted date into ``datetime.date`` (a ``TypeError``), and a
    recursive anchor makes the structure itself unencodable (``ValueError``).
    A read-only command must not answer either with a traceback, so non-JSON
    leaves render as their string form and a cycle falls back to ``repr``,
    which marks the loop with ``[...]`` and stays on one line.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value, default=str)
        except (TypeError, ValueError):
            return repr(value)
    return str(value)


def get_value(config: GuaipecaConfig, raw_key: str) -> str:
    """Resolve ``section.field`` and return its rendered effective value.

    Raises :class:`ConfigKeyError` with a one-line, value-free message for an
    unknown section/key or a malformed key. ``server.auth_token`` and
    ``ui.auth_token`` are never rendered: each prints ``(set, value hidden)``
    or ``null``.
    """
    section, sep, key = raw_key.partition(".")
    if (
        not sep
        or not section
        or not key
        or any(ch in section or ch in key for ch in _LineBreak)
    ):
        raise ConfigKeyError("key must be section.key")

    sections = _section_names(config)
    if section not in sections:
        raise ConfigKeyError(
            f"unknown config section: {section!r} "
            f"(valid: {', '.join(sections)})"
        )

    target = getattr(config, section)
    fields = _field_names(target)
    if key not in fields:
        raise ConfigKeyError(
            f"unknown config key: {section}.{key} "
            f"(valid: {', '.join(fields)})"
        )

    value = getattr(target, key)
    if key == "auth_token" and section in ("server", "ui"):
        # Any configured token, including the empty string that `get` can see
        # because it skips validation, is "set" - never the value itself.
        return "(set, value hidden)" if value is not None else "null"
    return _render(value)
