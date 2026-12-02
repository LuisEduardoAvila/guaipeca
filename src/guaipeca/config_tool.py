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
    socket - same checks, same order, same messages, but with the bind
    guard's announcement suppressed: validate reports, it does not start a
    service, and the unauthenticated-loopback line (and the ``_BIND_ANNOUNCED``
    flag it sets) belongs to serve's start of service, not to a check.
    A config that loads clean but binds dangerously gets the guard message;
    a type-invalid config gets the type errors, because serve would have died
    in the load, earlier.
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
        from .mcp_sdk.http import (
            _allowed_origin_patterns,
            _check_bind_exposure_and_announce,
        )

        for check in (
            lambda: _check_bind_exposure_and_announce(
                config.server.host, config.server.auth_token, announce=False
            ),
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


# A block-scalar header: | or >, an optional chomping/indentation indicator,
# an optional comment. The indicator and the chomping sign are legal in
# either order (``|2-`` as well as ``|-2``), and either may be absent. Such a
# value continues on the following lines, so the header line alone does not
# hold the value - replacing it orphans the block.
_BLOCK_SCALAR_RE = re.compile(r"^[|>](?:[+-]?\d?|\d?[+-]?)(?:[ \t]+#.*)?$")

# One mapping line inside a section span: indentation, the key (plain or
# quoted, and not a list item or comment), the colon, and the rest of the
# line. Used to count how many times each key the file gives the section.
_KEY_LINE_RE = re.compile(
    r"^([ \t]+)(\"[^\"]*\"|'[^']*'|[^:#\s-][^:]*?)[ \t]*:(.*)$"
)

# A mapping line at any indent (including column 0): optional indent, the key
# (plain or quoted, and not a list item, an explicit key, or a comment), the
# colon, and the rest of the line. The file-shape gate reads the value of
# every line with it, wherever the line sits: a dangerous construct (an
# anchor, a tag, a multi-line quoted scalar) anywhere in the file makes the
# file unsafe for a one-line editor, not only in the section being edited.
_ANY_KEY_LINE_RE = re.compile(
    r"^[ \t]*(\"[^\"]*\"|'[^']*'|[^\s:#\-?][^:]*?)[ \t]*:(.*)$"
)


def _is_block_scalar_header(value_part: str) -> bool:
    """True if *value_part* is a block-scalar header (``|``, ``>-``, ...)."""
    return bool(_BLOCK_SCALAR_RE.match(value_part.strip()))


def _section_key_lines(
    body: list[str], start: int, end: int
) -> tuple[list[tuple[int, str, str]], list[tuple[int, str]]]:
    """The section's own mapping lines in the span, and the block content.

    ``keys`` is ``(line index, key, raw key text)`` for the lines at the
    section's key indent - the indent of the span's first mapping line,
    which in valid YAML is always a direct child of the section. Only those
    are the section's keys: a line indented deeper is a key of a nested
    mapping or text of a block scalar, and counting it would make set
    rewrite a nested key under the section's name, refuse a nested key as a
    duplicate of the section's, or land an edit inside a block. The raw key
    text keeps the key's own quoting when the line is rebuilt.

    ``shadows`` is ``(line index, key)`` for the mapping-shaped lines
    inside a block-scalar value: they are the block's text, not keys, but
    they carry names the operator may take for the section's, so an edit of
    one of them is refused, named, instead of inserted next to a line that
    looks like it. Comment lines in the content are not shadows: a comment
    is where the commented-example line the editor may uncomment lives.
    """
    key_indent = None
    for i in range(start, end):
        if not body[i].strip() or _KEY_LINE_RE.match(body[i]) is None:
            continue
        key_indent = len(body[i]) - len(body[i].lstrip(" \t"))
        break
    if key_indent is None:
        return [], []

    found: list[tuple[int, str, str]] = []
    shadows: list[tuple[int, str]] = []
    i = start
    while i < end:
        line = body[i]
        match = _KEY_LINE_RE.match(line)
        if match is None:
            i += 1
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if indent != key_indent:
            i += 1
            continue
        raw_key = match.group(2)
        key = raw_key[1:-1] if raw_key[:1] in "\"'" else raw_key
        found.append((i, key, raw_key))
        if _is_block_scalar_header(match.group(3)):
            i += 1
            while i < end:
                nxt = body[i]
                if nxt.strip() and len(nxt) - len(nxt.lstrip(" \t")) <= key_indent:
                    break
                cmatch = _KEY_LINE_RE.match(nxt)
                if cmatch is not None:
                    ckey = cmatch.group(2)
                    shadows.append(
                        (i, ckey[1:-1] if ckey[:1] in "\"'" else ckey)
                    )
                i += 1
            continue
        i += 1
    return found, shadows


def _cannot_safely_edit(reason: str) -> ValueError:
    """The user-facing refusal for a file the editor will not touch.

    One clean line, always the same shape, whatever the reason: the file is
    left byte-identical, and the operator is pointed at the file itself.
    """
    return ValueError(
        f"config set cannot safely edit this file: {reason}. Edit it by hand."
    )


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


def _mapping_value(line: str) -> str | None:
    """The value part of a ``key: value`` line, stripped of leading space.

    None when the line is not a mapping line: a list item (``- foo``), an
    explicit-key line (``? foo``), a comment, or a bare value. The gate reads
    the start of this value to name the construct the line introduces.
    """
    match = _ANY_KEY_LINE_RE.match(line)
    if match is None:
        return None
    return match.group(2).lstrip(" \t")


def _is_multiline_quoted(value: str) -> bool:
    """True if *value* opens a quoted scalar that does not close on the line.

    A quoted value that runs past the line the editor reads is multi-line: the
    editor sees an opening quote and no closing one, and cannot tell where the
    value ends, so a key it inserts or replaces could land inside the quoted
    text. A quote that closes on the line is a single-line scalar and is safe.
    In a double-quoted scalar a backslash escapes the next character; in a
    single-quoted scalar a doubled quote (``''``) is the escape.
    """
    quote = value[:1]
    if quote not in ('"', "'"):
        return False
    j, n = 1, len(value)
    while j < n:
        ch = value[j]
        if quote == '"' and ch == "\\":
            j += 2
            continue
        if ch == quote:
            if quote == "'" and j + 1 < n and value[j + 1] == "'":
                j += 2  # '' is the escape, not the close
                continue
            return False  # the quote closes on this line
        j += 1
    return True  # the quote never closes on this line


def _file_shape_gate(body: list[str]) -> None:
    """Refuse a file the one-line editor cannot address, before any edit.

    A line-by-line pass that names the first construct the editor cannot
    reason about: an explicit key, an anchor, an alias, a tag, or a multi-line
    quoted scalar. Each is refused with its line, in the cannot-safely-edit
    shape, the file left byte-identical. The block-scalar check is not here:
    it depends on which key the edit targets, so it runs where the target is
    known (the section's own keys).
    """
    for i, line in enumerate(body):
        stripped = line.lstrip(" \t")
        if stripped == "?" or (
            stripped[:1] == "?" and (len(stripped) == 1 or stripped[1] in " \t")
        ):
            raise _cannot_safely_edit(f"the file uses an explicit key on line {i + 1}")
        value = _mapping_value(line)
        if value is None:
            continue
        if value.startswith("&"):
            raise _cannot_safely_edit(f"the file uses an anchor on line {i + 1}")
        if value.startswith("*"):
            raise _cannot_safely_edit(f"the file uses an alias on line {i + 1}")
        if value.startswith("!"):
            raise _cannot_safely_edit(f"the file uses a tag on line {i + 1}")
        if _is_multiline_quoted(value):
            raise _cannot_safely_edit(
                f"the file uses a multi-line quoted scalar on line {i + 1}"
            )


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

    # The file-shape gate, before any edit: a file that carries a construct
    # the line search cannot tell from keys (an explicit key, an anchor, an
    # alias, a tag, a multi-line quoted scalar) is refused whole, named with
    # the line, in the cannot-safely-edit shape. The file is left
    # byte-identical. The block-scalar case is decided below, where the
    # target key is known: a block scalar the edit does not target is the
    # file's text, while the target's own is the "holds a block value" case.
    _file_shape_gate(body)

    # The loader sees the section in every form that names it at the top
    # level: the block form (``server:``, value on the following lines), a
    # flow value (``server: {..}``), any other scalar (``server: 5``,
    # ``server: null``), an alias (``server: *srv``), and the explicit-key
    # form (``? server`` / ``:``). A header may carry matching quotes around
    # the name ("server:"): YAML compares keys by value, so a quoted header
    # is the section the dotted key addresses.
    #
    # The editor can address only the block form: the block's keys are the
    # section's keys, in place. A ``null``/``~`` line is the absent section
    # to the loader, but the line is a dead one the moment an append exists
    # (last-wins keeps the append), so it is refused rather than appended.
    # The remaining forms hold the value where a one-line edit cannot follow
    # - or in a line the search above cannot parse at all - and are refused,
    # named, with the file byte-identical: treating any of them as absent
    # would append a second top-level block, and PyYAML's last-wins rule
    # would make the append win over what the loader kept.
    name_re = rf'(?:["\']?){re.escape(section)}(?:["\']?)'
    block_re = re.compile(rf"^{name_re}[ \t]*:[ \t]*(#.*)?$")
    flow_re = re.compile(rf"^{name_re}[ \t]*:[ \t]*[{{\[]")
    valued_re = re.compile(rf"^{name_re}[ \t]*:[ \t]*(\S.*)?$")
    explicit_re = re.compile(rf"^\?[ \t]*{name_re}[ \t]*(#.*)?$")
    form_rejected = (
        f"{section} is written in a form config set cannot address; "
        f"edit the file directly"
    )
    header_idxs = [
        i
        for i, line in enumerate(body)
        if (
            block_re.match(line)
            or flow_re.match(line)
            or valued_re.match(line)
            or explicit_re.match(line)
        )
    ]
    if len(header_idxs) > 1:
        # PyYAML's last-wins rule keeps only the final block, so every key
        # the earlier blocks hold is dead: editing one would patch a dead
        # line, appending would add a third block. A one-line editor cannot
        # repair a duplicated section; name it. The count spans every
        # header form - a flow second block is a duplicate as much as a
        # block one.
        raise ValueError(
            f"the file has {len(header_idxs)} top-level {section} sections; "
            f"the loader would keep only the last one. Remove the duplicate "
            f"section and retry."
        )
    section_idx = header_idxs[0] if header_idxs else None
    append = False
    if section_idx is None:
        if current is not None:
            # The parser reads a section but no line names it: a key form
            # the search above cannot parse (an explicit key, a quoted key
            # whose escapes decode to the name). Refuse rather than append
            # a second block the loader would keep over this one.
            raise ValueError(form_rejected)
        append = True
    else:
        line = body[section_idx]
        if block_re.match(line):
            pass  # editable: the block's keys are the section's keys
        elif explicit_re.match(line):
            raise ValueError(form_rejected)
        elif flow_re.match(line):
            raise ValueError(
                f"{section} holds a flow value; edit the file directly"
            )
        else:
            # A scalar on the line. null and ~ are the absent section to the
            # loader, but the line is a dead one the moment an append exists
            # (last-wins keeps the append, the null line is left claiming the
            # section): refusing it is the only edit that leaves no dead line.
            # Anything else (an alias, a real scalar) is refused too: turning
            # it into a block mapping is a multi-line rewrite, not a one-line
            # edit.
            tail = valued_re.match(line).group(1) or ""
            cut = _comment_start(tail)
            token = (tail[:cut] if cut != -1 else tail).strip()
            if token in ("null", "Null", "NULL", "~"):
                raise _cannot_safely_edit(
                    f"the {section} section is written as null, and an append "
                    f"next to it would leave a dead section"
                )
            elif token.startswith("*"):
                raise ValueError(form_rejected)
            else:
                raise ValueError(
                    f"{section} holds a scalar value; edit the file directly"
                )
    if append:
        # Section absent: append it at the end. The file loaded (the caller
        # checked), so appending a well-formed section cannot break it. The
        # separator the new section needs is added even when the file has
        # no final newline, but no newline is appended after the new last
        # line: the file's final-newline state is preserved.
        if text.endswith("\n"):
            return f"{text}\n{section}:{line_ending}  {key}: {rendered}{line_ending}"
        return f"{text}{line_ending}\n{section}:{line_ending}  {key}: {rendered}"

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

    # Any key the section gives twice leaves a value the loader ignores
    # (PyYAML keeps the last occurrence): editing next to such a duplicate
    # would report success while the file still carries dead values, and a
    # one-line editor cannot remove them. Name the first duplicate.
    key_lines, shadows = _section_key_lines(body, section_idx + 1, end)
    key_counts: dict[str, int] = {}
    for _, line_key, _ in key_lines:
        key_counts[line_key] = key_counts.get(line_key, 0) + 1
    for dup_key, dup_n in key_counts.items():
        if dup_n > 1:
            raise ValueError(
                f"{section}.{dup_key} appears {dup_n} times in the file; the "
                f"loader would keep only the last one. Remove the duplicate "
                f"key and retry."
            )
    # A name that appears only as block-scalar content is the block's text,
    # not a key the edit could address: the edit used to land on that line,
    # destroying the stored text while the key it named was never written.
    # Refuse it, named, with the file byte-identical - inserting next to a
    # line that looks like the key would leave the operator's own line
    # claiming the name inside the block.
    if any(shadow_key == key for _, shadow_key in shadows):
        raise ValueError(
            f"{section}.{key} appears inside a block-scalar value in the "
            f"{section} section; the editor cannot tell that text from the "
            f"key it names. Edit the file directly."
        )

    # A block scalar the edit does not target is the file's text, not a key
    # the editor can address: the editor's line search cannot tell the block's
    # content from the section's keys, so an insert or a replace could land
    # inside the block, next to a line that looks like the key. Refuse it,
    # named with the header's line, file byte-identical. The target's own
    # block scalar is the "holds a block value" case below, which names the
    # key instead.
    for i, line_key, _ in key_lines:
        if line_key == key:
            continue
        if _is_block_scalar_header(_mapping_value(body[i]) or ""):
            raise _cannot_safely_edit(
                f"the file uses a block scalar on line {i + 1}"
            )

    # The edit target, if the section already holds it: at most one line by
    # the check above.
    target = next(((i, raw) for i, line_key, raw in key_lines if line_key == key), None)
    if target is not None:
        i, raw_key = target
        match = re.match(rf"^([ \t]+){re.escape(raw_key)}[ \t]*:(.*)$", body[i])
        value_part = match.group(2)
        cut = _comment_start(value_part)
        value_only = value_part[:cut] if cut != -1 else value_part
        stripped = value_only.strip()
        if (
            _is_block_scalar_header(stripped)
            or (isinstance(current_value, (list, dict)) and not stripped)
        ):
            # The value continues on the following lines; this editor touches
            # one line at a time. A trailing comment on the key line does not
            # count as a value.
            raise ValueError(f"{section}.{key} holds a block value; edit the file directly")
        indent = match.group(1)
        body[i] = _rebuild_assignment(indent, raw_key, value_part, rendered)
        return join()

    # No active line: the commented example line, if the file has one.
    # The comment must be indented: uncommenting a column-0 ``# key:`` line
    # would create a top-level key outside the section, which a one-line
    # editor inside the section must never do. And when the section holds
    # keys, the comment must sit at the section's own key indent: a comment
    # nested in a deeper mapping belongs to that mapping (uncommenting it
    # would create a nested key), and one inside a block scalar is the
    # block's content (uncommenting it would rewrite the stored text).
    key_indent = None
    if key_lines:
        first_line = body[key_lines[0][0]]
        key_indent = len(first_line) - len(first_line.lstrip(" \t"))
    commented_re = re.compile(rf"^([ \t]+)#[ \t]?{re.escape(key)}[ \t]*:(.*)$")
    for i in range(section_idx + 1, end):
        match = commented_re.match(body[i])
        if match is None:
            continue
        if (
            key_indent is not None
            and len(match.group(1)) != key_indent
        ):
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
    # The line above the insertion point may be the file's last line without
    # a trailing newline: copying its (empty) ending would splice the new
    # key onto that line - into its trailing comment. Give that line the
    # file's ending as the separator the new line needs, and let the new
    # line carry the final-newline state (none) instead.
    prev_ending = endings[pos - 1] if pos > 0 else line_ending
    if pos > 0 and prev_ending == "":
        endings[pos - 1] = line_ending
        new_ending = ""
    else:
        new_ending = prev_ending
    body.insert(pos, f"{indent}{key}: {rendered}")
    endings.insert(pos, new_ending)
    return join()


def read_config_for_edit(path: str) -> tuple[str, str]:
    """Read a config for editing, returning ``(text, encoding)``.

    The gate before the edit is lenient: the file must be parseable (a
    non-empty mapping to ``yaml.safe_load``), not serveable. A file whose
    values a strict load refuses - a string port is the case set exists for -
    is exactly what set is there to repair, and a strict gate before editing
    refused the repair of the very defect serve trips on. The strict load
    still runs, after the edit, on the result (``write_config_value``): a
    write is reported only for a file serve would accept. Unparseable files
    and non-mapping top levels are refused here with the same errors the
    loader raises.

    The encoding is detected the same way the loader detects it, so a cp1252
    file stays cp1252 and a BOM'd file keeps its BOM.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        # The loader turns the same failure into the ValueError its Error
        # line prints; a file the OS will not give up (mode 000, a /proc
        # entry that opens but refuses the read) must refuse the same way
        # here - a bare OSError would traceback out of config set.
        raise ValueError(f"Cannot read config file {path}: {e}") from e
    # Detect the encoding to WRITE back with, not just to read with: the
    # loader decodes a BOM-less UTF-8 file fine as "utf-8-sig" (there is no BOM
    # to strip), but writing it that way would inject a BOM the file never had.
    if raw.startswith(b"\xef\xbb\xbf"):
        text, encoding = raw.decode("utf-8-sig"), "utf-8-sig"
    else:
        text = None
        for encoding in ("utf-8", "cp1252"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError(f"Cannot decode config file {path}")
    data = yaml.safe_load(text)
    if not data:
        raise ValueError(f"Empty config file: {path}")
    if not isinstance(data, dict):
        # Same message the loader raises: a top-level scalar or list is not a
        # config, and there is no section for a one-line edit to land in.
        raise ValueError(
            f"Top-level config must be a mapping of sections, got a "
            f"{type(data).__name__}"
        )
    return text, encoding


def write_config_value(
    path: str, section: str, key: str, value: object
) -> str:
    """Set ``section.key`` to *value* in the file at *path*.

    Returns the rendered value for the caller's confirmation line. The result
    is validated from a temp file in the same directory before ``os.replace``
    swaps it in, and only then is the write reported: the file is strict-loaded
    exactly as written (the GUAIPECA_AUTH_TOKEN override is not applied - a
    token in the calling shell must not mask the token the file carries, or
    lacks, when the result is judged), the written value must be the value the
    file reads back, and for socket transports serve's own bind and origin
    guards must pass it. A refused write leaves the original file
    byte-identical. Raises ValueError (with the user-facing message) on every
    refusal; the file is untouched whenever this raises. An OS failure on the
    write side - a directory that cannot stage the temp file, a rename the
    OS refuses - is refused as a file the editor cannot safely touch, the
    same shape as every other refusal.
    """
    text, encoding = read_config_for_edit(path)
    new_text = set_value_in_text(text, section, key, value)
    try:
        mode = stat_module.S_IMODE(os.stat(path).st_mode)
        directory = os.path.dirname(os.path.abspath(path))
        tmp = tempfile.NamedTemporaryFile(
            "w", encoding=encoding, dir=directory, prefix=".guaipeca-set-",
            delete=False,
        )
    except OSError as e:
        # A directory the OS will not let us stage a temp file in (a
        # read-only directory, a vanished file) raises a bare
        # PermissionError out of config set: refuse it the way every other
        # un-editable file is refused, file untouched.
        raise _cannot_safely_edit(f"the write could not be prepared: {e}") from e
    name = tmp.name

    def _remove_tmp(tmp_name: str) -> None:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            # A read-only directory keeps the temp file behind it: the
            # Error line already names the failure, and a second error
            # here would mask it.
            pass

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
            # Strict, as written: a type-invalid or structurally damaged
            # result (a one-line edit cannot be expected to produce one, but
            # refuse rather than traceback if it does) is reported the way
            # serve would report it. apply_env_token=False judges the file
            # the way serve runs it in a clean environment: a token in the
            # calling shell is not the file's.
            result = GuaipecaConfig.from_yaml(name, apply_env_token=False)
        except yaml.YAMLError as exc:
            raise ValueError(f"the edit produces invalid YAML: {exc}") from None
        # Success means the written value is the value that takes effect:
        # the file the edit produced must read back what was written, not a
        # default, a duplicate's value, or something the parser folded
        # differently. The comparison runs the written value through the
        # section's own __post_init__ first: the loader normalizes some
        # values on the way in (expanduser on a directory, dot-and-lower on
        # an extension list), and that normalized form IS the value that
        # takes effect - comparing it against the raw argument refused every
        # ~ path and [MD, TXT] list although the write was exactly what the
        # loader turns them into.
        effective, error = resolve_get(result, f"{section}.{key}")
        if error is not None:
            raise ValueError(
                f"{section}.{key} would not take effect as written: the "
                f"file could not be read back. The file was not modified."
            )
        normalized = getattr(type(getattr(result, section))(**{key: value}), key)
        if effective != normalized:
            raise ValueError(
                f"{section}.{key} would not take effect as written: the file "
                f"would read back {effective!r}, not {value!r}. The file was "
                f"not modified."
            )
        # And, for the transports that open a socket, the file must be one
        # serve would start: the same guards, with the announcement
        # suppressed - set does not start a service, and a tokenless public
        # bind is not written silently.
        if result.server.transport in ("http", "both"):
            from .mcp_sdk.http import (
                _allowed_origin_patterns,
                _check_bind_exposure_and_announce,
            )

            _check_bind_exposure_and_announce(
                result.server.host, result.server.auth_token, announce=False
            )
            _allowed_origin_patterns(result.server.allowed_origins)
        os.replace(name, path)
    except OSError as e:
        _remove_tmp(name)
        # A failure in the write region itself - the rename onto a
        # directory the OS will not let us write, a disk-full flush - is
        # an un-editable file like the prepare failures: refuse it the
        # same way, original file untouched.
        raise _cannot_safely_edit(
            f"the write could not be completed: {e}"
        ) from e
    except BaseException:
        _remove_tmp(name)
        raise
    return _render_for_file(value)
