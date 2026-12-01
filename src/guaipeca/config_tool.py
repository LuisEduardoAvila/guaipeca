"""Helpers for the ``guaipeca config`` command family.

The family is CLI-only (no MCP equivalent): ``config validate`` reports every
problem ``serve`` would trip on without starting the server, ``config get``
prints one value, and ``config set`` edits one value in place while preserving
every byte the edit does not target.
"""

from __future__ import annotations

import os
import re
import stat as stat_module
import tempfile

import yaml

from .config import GuaipecaConfig

# Sections ``config get`` / ``config set`` can address by dotted key. ``corpora``
# is a list of nested blocks, not scalars, so it is excluded on purpose: there
# is no single line to print or edit for it.
CONFIG_SECTIONS = ("embedding", "chunking", "indexing", "server", "upload", "search")

# A default config, used only to introspect which keys each section has.
_SECTION_DEFAULTS = {name: getattr(GuaipecaConfig(), name) for name in CONFIG_SECTIONS}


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

    Runs the structural errors a non-strict load collected first (a strict
    load raises on the first of them, before anything else ran), then
    ``type_errors()`` (what a config load raises), then the two
    pre-construction guards ``cmd_serve`` runs for transports that open a
    socket - same calls, same order, same messages. A config that loads clean
    but binds dangerously gets the guard message; a type-invalid config gets
    the type errors, because serve would have died in the load, earlier.
    """
    failures = list(config.structural_errors)
    failures.extend(config.type_errors())
    if failures:
        # serve would have died in the load, earlier: its strict from_yaml
        # raises the first type error before any guard runs, so a type-invalid
        # config gets the type errors and nothing after. Running the guards
        # anyway would also crash them on the very values the type checks
        # refused (an int host, an int origins list).
        return failures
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


# ---------------------------------------------------------------------------
# config set: targeted line editing
# ---------------------------------------------------------------------------


def settable_key(dotted: str) -> tuple[str, str] | None:
    """``(section, key)`` for a settable dotted key, else None.

    Only the six flat sections are settable (``corpora`` is a list of blocks)
    and only exactly two dotted parts are accepted, mirroring :func:`resolve_get`.
    """
    parts = dotted.split(".")
    if len(parts) != 2 or not parts[1]:
        return None
    section, key = parts
    if section not in CONFIG_SECTIONS or key.startswith("_"):
        return None
    if not hasattr(_SECTION_DEFAULTS[section], key):
        return None
    return section, key


def _render_for_file(value: object) -> str:
    """Render a value for writing into the config file.

    Unquoted when the plain form round-trips through a YAML parse (the common
    case, and what keeps the file readable); quoted via ``safe_dump`` when the
    plain form would mean something else (``123`` for the string "123", ``a: b``,
    the empty string, ...).
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        try:
            if yaml.safe_load(value) == value:
                return value
        except yaml.YAMLError:
            pass
        return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()
    if isinstance(value, list):
        return "[" + ", ".join(_render_for_file(item) for item in value) + "]"
    raise ValueError(f"cannot render value of type {type(value).__name__} for config set")


def _comment_start(text: str) -> int:
    """Index of the ``#`` that starts a YAML comment in *text*, else -1.

    A comment starts at a ``#`` at the start of the text or preceded by
    whitespace, outside single/double quotes.
    """
    quote: str | None = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return i
    return -1


def _rebuild_assignment(indent: str, key: str, tail: str, rendered: str) -> str:
    """Rebuild one ``key:`` line, replacing only the old value.

    *tail* is everything after the colon on the original line: the spacing
    before the value, the value itself, the gap, and any trailing comment.
    The spacing and the comment keep their columns when the rendered value is
    no wider than the old value plus its gap; only a wider value pushes the
    comment right, which no editor can avoid.
    """
    cut = _comment_start(tail)
    value_part = tail[:cut] if cut != -1 else tail
    lead_len = len(value_part) - len(value_part.lstrip(" \t"))
    lead = value_part[:lead_len] or " "
    old = value_part[lead_len:]
    gap = old[len(old.rstrip(" \t")) :] or " "
    if cut == -1:
        return f"{indent}{key}:{lead}{rendered}{gap if old != old.rstrip(' \t') else ''}"
    width = len(old.rstrip(" \t")) + len(gap)
    pad = " " * max(1, width - len(rendered))
    return f"{indent}{key}:{lead}{rendered}{pad}{tail[cut:]}"


def _indented_line_follows(body: list[str], start: int) -> bool:
    """True if indented content follows ``body[start]`` before the next
    top-level key.

    Used to decide whether a top-level comment still belongs to the section
    above it: a comment with indented content below it (and no top-level key
    in between) is part of that section's formatting, not a new section.
    Blank lines are transparent, further top-level comments keep the walk
    going, the first indented line ends it True, and the first top-level key
    ends it False.
    """
    for i in range(start, len(body)):
        stripped = body[i].strip()
        if not stripped:
            continue
        if body[i][:1] in (" ", "\t"):
            return True
        if not stripped.startswith("#"):
            return False
    return False


def set_value_in_text(text: str, section: str, key: str, value: object) -> str:
    """Return *text* with ``section.key`` set to *value*, or raise ValueError.

    Edits exactly one line - replaces an existing ``key:`` line, uncomments the
    ``# key:`` example line, or inserts a new one - and preserves every other
    byte: line endings, comments, spacing, encoding. Block-valued keys
    (multi-line lists and mappings) are refused: replacing them is a multi-line
    rewrite, and a one-line editor doing a multi-line rewrite is how configs
    get damaged.
    """
    data = yaml.safe_load(text) or {}
    current = data.get(section)
    current_value = current.get(key) if isinstance(current, dict) else None

    # Match on line bodies, keep the original endings: a CRLF file stays CRLF
    # (including on the edited line) and a final line without a newline keeps
    # that too.
    lines = text.splitlines(keepends=True)
    endings = [line[len(line.rstrip("\r\n")) :] for line in lines]
    body = [line.rstrip("\r\n") for line in lines]
    line_ending = "\r\n" if "\r\n" in endings else "\n"
    rendered = _render_for_file(value)

    def join() -> str:
        return "".join(b + e for b, e in zip(body, endings))

    section_re = re.compile(rf"^{re.escape(section)}[ \t]*:[ \t]*(#.*)?$")
    section_idx = next(
        (i for i, line in enumerate(body) if section_re.match(line)), None
    )
    if section_idx is None:
        # A section written as a flow value (``server: {port: 8090, ...}``)
        # is invisible to section_re: the value follows the colon, so the
        # line does not end at it. Treating it as "section absent" would
        # append a second top-level ``server:`` block, and PyYAML's last-wins
        # rule would silently discard the flow values - the write reports
        # success and the keys the flow held fall back to defaults. Refuse
        # it: turning a flow value into a block mapping is a multi-line
        # rewrite, not a one-line edit.
        flow_re = re.compile(rf"^{re.escape(section)}[ \t]*:[ \t]*[{{\[]")
        if any(flow_re.match(line) for line in body):
            raise ValueError(
                f"{section} holds a flow value; edit the file directly"
            )
        # Section absent: append it at the end. The file loaded (the caller
        # checked), so appending a well-formed section cannot break it.
        base = text if text.endswith("\n") else text + "\n"
        return f"{base}\n{section}:{line_ending}  {key}: {rendered}{line_ending}"

    # The section spans until the next top-level key. A top-level comment
    # does not end it while indented content follows the comment: the block
    # below the comment still belongs to the section, and stopping the span
    # at the comment would make set insert a duplicate of a key the section
    # already holds.
    end = len(body)
    for i in range(section_idx + 1, len(body)):
        if body[i].strip() and body[i][:1] not in (" ", "\t"):
            if body[i].strip().startswith("#") and _indented_line_follows(
                body, i
            ):
                continue
            end = i
            break

    key_re = re.compile(rf"^([ \t]+){re.escape(key)}[ \t]*:(.*)$")
    for i in range(section_idx + 1, end):
        match = key_re.match(body[i])
        if match is None:
            continue
        value_part = match.group(2)
        cut = _comment_start(value_part)
        value_only = value_part[:cut] if cut != -1 else value_part
        if isinstance(current_value, (list, dict)) and not value_only.strip():
            # The value continues on the following lines; this editor touches
            # one line at a time. A trailing comment on the key line does not
            # count as a value.
            raise ValueError(f"{section}.{key} holds a block value; edit the file directly")
        indent = match.group(1)
        body[i] = _rebuild_assignment(indent, key, value_part, rendered)
        return join()

    # No active line: the commented example line, if the file has one.
    # The comment must be indented: uncommenting a column-0 ``# key:`` line
    # would create a top-level key outside the section, which a one-line
    # editor inside the section must never do.
    commented_re = re.compile(rf"^([ \t]+)#[ \t]?{re.escape(key)}[ \t]*:(.*)$")
    for i in range(section_idx + 1, end):
        match = commented_re.match(body[i])
        if match is None:
            continue
        indent = match.group(1)
        body[i] = _rebuild_assignment(indent, key, match.group(2), rendered)
        return join()

    # Neither: insert. Indent like the section's existing keys; place after the
    # section's last non-blank line so the new key reads as the section's last.
    indent = "  "
    for i in range(section_idx + 1, end):
        stripped = body[i].lstrip(" \t")
        if stripped and not stripped.startswith("#") and body[i][:1] in (" ", "\t"):
            indent = body[i][: len(body[i]) - len(stripped)]
            break
    pos = section_idx + 1
    for i in range(end - 1, section_idx, -1):
        if body[i].strip():
            pos = i + 1
            break
    body.insert(pos, f"{indent}{key}: {rendered}")
    endings.insert(pos, endings[pos - 1] if pos > 0 else line_ending)
    return join()


def read_config_for_edit(path: str) -> tuple[str, str]:
    """Read a config for editing, returning ``(text, encoding)``.

    The file must load first - ``from_yaml`` is the authority on what a config
    file is - so an unloadable file is refused with its own error before any
    edit is even considered. The encoding is detected the same way the loader
    detects it, so a cp1252 file stays cp1252 and a BOM'd file keeps its BOM.
    """
    GuaipecaConfig.from_yaml(path)
    with open(path, "rb") as f:
        raw = f.read()
    # Detect the encoding to WRITE back with, not just to read with: the
    # loader decodes a BOM-less UTF-8 file fine as "utf-8-sig" (there is no BOM
    # to strip), but writing it that way would inject a BOM the file never had.
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    for encoding in ("utf-8", "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Cannot decode config file {path}")  # unreachable: from_yaml loaded it


def write_config_value(
    path: str, section: str, key: str, value: object
) -> str:
    """Set ``section.key`` to *value* in the file at *path*.

    Returns the rendered value for the caller's confirmation line. The edit is
    validated by loading the result from a temp file in the same directory
    before ``os.replace`` swaps it in: a refused value leaves the original
    file byte-identical. Raises ValueError (with the user-facing message) on
    every refusal; the file is untouched whenever this raises.
    """
    text, encoding = read_config_for_edit(path)
    new_text = set_value_in_text(text, section, key, value)
    mode = stat_module.S_IMODE(os.stat(path).st_mode)
    directory = os.path.dirname(os.path.abspath(path))
    tmp = tempfile.NamedTemporaryFile(
        "w", encoding=encoding, dir=directory, prefix=".guaipeca-set-", delete=False
    )
    name = tmp.name
    try:
        try:
            tmp.write(new_text)
            tmp.flush()
            os.fsync(tmp.fileno())
        except UnicodeEncodeError as exc:
            raise ValueError(
                f"value does not fit the file's {encoding} encoding: {exc}"
            ) from None
        finally:
            tmp.close()
        os.chmod(name, mode)
        try:
            GuaipecaConfig.from_yaml(name)
        except yaml.YAMLError as exc:
            # A structurally damaged file (a one-line edit cannot be expected
            # to produce one, but refuse rather than traceback if it does).
            raise ValueError(f"the edit produces invalid YAML: {exc}") from None
        os.replace(name, path)
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise
    return _render_for_file(value)
