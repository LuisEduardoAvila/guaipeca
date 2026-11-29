"""Helpers for the ``guaipeca config`` command family.

The family is CLI-only (no MCP equivalent): ``config validate`` reports every
problem ``serve`` would trip on without starting the server, ``config get``
prints one value, and ``config set`` edits one value in place while preserving
every byte the edit does not target.
"""

from __future__ import annotations

from .config import GuaipecaConfig

# Sections ``config get`` / ``config set`` can address by dotted key. ``corpora``
# is a list of nested blocks, not scalars, so it is excluded on purpose: there
# is no single line to print or edit for it.
CONFIG_SECTIONS = ("embedding", "chunking", "indexing", "server", "upload", "search")


def render_value(value: object) -> str:
    """Render a scalar or flat list for display (get output, set confirmation).

    Booleans and null use YAML spelling so the output can be pasted back into
    the config file unchanged; strings are printed raw.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(render_value(item) for item in value) + "]"
    return str(value)


def resolve_get(config: GuaipecaConfig, dotted: str) -> tuple[object, str | None]:
    """Resolve a dotted ``section.key`` to a config value.

    Returns ``(value, error)``; exactly one is None. Only the six flat sections
    are addressable, only exactly two dotted parts are accepted, and mappings
    are refused so a get prints one value, not a nested dump.
    """
    parts = dotted.split(".")
    if len(parts) != 2 or parts[0] not in CONFIG_SECTIONS or not parts[1]:
        return None, f"Unknown config key: {dotted}"
    section = getattr(config, parts[0])
    key = parts[1]
    if key.startswith("_") or not hasattr(section, key):
        return None, f"Unknown config key: {dotted}"
    value = getattr(section, key)
    if isinstance(value, dict):
        return None, "config get supports scalars and lists, not mappings"
    return value, None


def collect_failures(config: GuaipecaConfig) -> list[str]:
    """Every error ``serve`` would refuse to start with, without raising.

    Runs ``type_errors()`` first (what a config load raises), then the two
    pre-construction guards ``cmd_serve`` runs for transports that open a
    socket - same calls, same order, same messages. A config that loads clean
    but binds dangerously gets the guard message; a type-invalid config gets
    the type errors, because serve would have died in the load, earlier.
    """
    failures = list(config.type_errors())
    if config.server.transport in ("http", "both"):
        from .mcp_sdk.http import _allowed_origin_patterns, _check_bind_exposure

        for check in (
            lambda: _check_bind_exposure(config.server.host, config.server.auth_token),
            lambda: _allowed_origin_patterns(config.server.allowed_origins),
        ):
            try:
                check()
            except ValueError as exc:
                failures.append(str(exc))
    return failures
