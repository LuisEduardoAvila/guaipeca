"""Compose-span editor for the ``guaipeca config set`` command family.

``config set`` edits one ``section.key`` in a YAML config in place while
preserving every byte the edit does not target: comments, key order, the
quoting of other values, indentation, a BOM, LF versus CRLF, and whether the
file ends with a newline.

The edit is located with :func:`yaml.compose`, not line regexes. Keys are
compared by their decoded value, so ``port``, ``"port"``, ``'port'``,
``"p\\u006frt"`` and an explicit ``? port`` all resolve to the same key, and a
section may be a block or a flow mapping. Only the target value node's
``start_mark..end_mark`` span is rewritten; everything else is carried
through verbatim. A block scalar is replaced as one header-plus-body unit,
keeping the span's exact trailing terminator and any comment its header
carried.

The write is atomic and guarded by an advisory lock across the whole
read-modify-write: the file is staged in the target's directory, proven
(structurally unchanged outside the target, the target decodes to the
requested value, strict-loaded as written, and cleared of the four
value-shape defects serve would trip on), and only then swapped in with
:func:`os.replace`. A refused write leaves the original byte-identical
and leaves no temp file behind.

The public surface is deliberately small: :func:`read_config_for_edit`,
:func:`set_value_in_text` (pure text to text) and
:func:`write_config_value`.
"""

from __future__ import annotations

import difflib
import math
import os
import re
import stat as stat_module
import tempfile

import yaml
from yaml import MappingNode, ScalarNode, SequenceNode

from .config import GuaipecaConfig
from .file_lock import file_lock

# Advisory lock guarding the config read-modify-write, one per target dir.
CONFIG_LOCK_FILENAME = ".guaipeca-config.lock"

# The single insertion path: the commented auth_token sample line that ships in
# the config template and the README. Absent keys are otherwise a refusal.
_SAMPLE_SECTION = "server"
_SAMPLE_KEY = "auth_token"

# A block-scalar header: | or >, an optional chomping/indentation indicator in
# either order, an optional whitespace-separated comment.
_BLOCK_HEADER_RE = re.compile(r"^[|>][0-9+-]*[ \t]+(#[^\r\n]*)$")

# PyYAML's full line-break set (yaml.reader): a block-scalar span can end
# with any of these, and a re-emitted replacement must carry the same one
# back or the next line glues onto the value (review-146 E2).
_LINE_BREAKS = ("\r\n", "\r", "\n", "\u0085", "\u2028", "\u2029")
_LINE_BREAK_RE = re.compile(r"[\r\n\u0085\u2028\u2029]")


def _fmt(path: str, line: int, reason: str) -> str:
    """One line, ``path:line reason`` - the shape every content refusal uses."""
    return f"{path}:{line} {reason}"


def _render_for_file(value: object, *, in_flow: bool = False) -> str:
    """Render an already-typed Python value for writing into the config file.

    ``None`` -> ``null``; booleans -> ``true``/``false``; ints and finite
    floats -> their decimal form; strings bare when the plain form round-trips
    through a YAML parse and carries no newline, otherwise quoted via
    :func:`yaml.safe_dump`. The empty string is ``""`` (double-quoted), never
    ``null``. In a flow context every string is quoted, because a bare string
    there can inject a key on a comma or terminate the flow with ``...``.

    Newline strings, dates, mappings, lists, bytes and non-finite floats are
    refused with one Error line; rejecting newlines keeps the next ``set``
    addressable.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):  # before int: bool is an int subclass
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("value is not a finite number")
        text = repr(value)
        # PyYAML's float resolver requires a decimal point; repr(1e16) is
        # "1e+16", which would read back as a string. Give such forms a dot
        # (1e+16 -> 1.0e+16); the value gate checks the result decodes.
        if "e" in text and "." not in text:
            text = text.replace("e", ".0e", 1)
        return text
    if isinstance(value, str):
        # U+2028/U+2029 and U+0085 (NEL) are YAML line breaks too (the
        # plain-scalar reader splits on them), so a value carrying one is a
        # multi-line value the one-line check for \n and \r misses.
        if ("\n" in value or "\r" in value or "\u0085" in value
                or "\u2028" in value or "\u2029" in value):
            raise ValueError("value contains a newline; config set writes one line at a time")
        if value == "":
            return '""'
        if in_flow:
            return yaml.safe_dump(value, default_style='"', default_flow_style=True,
                                  width=10**6).strip()
        try:
            if yaml.safe_load(value) == value:
                return value
        except yaml.YAMLError:
            pass
        return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()
    if isinstance(value, (list, dict, bytes, bytearray)):
        kind = "a list" if isinstance(value, list) else (
            "a mapping" if isinstance(value, dict) else f"a {type(value).__name__}"
        )
        raise ValueError(f"value is {kind}; config set writes one scalar at a time")
    raise ValueError(f"value of type {type(value).__name__} cannot be set")


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise ValueError(f"Cannot read config file {path}: {e}") from e


def read_config_for_edit(path: str) -> tuple[str, str]:
    """Read a config for editing, returning ``(text, encoding)``.

    The gate is lenient: the file must be parseable by :func:`yaml.safe_load`
    to a non-empty mapping, not serveable. A file whose values a strict load
    refuses - a string port is the case ``set`` exists for - is exactly what
    ``set`` repairs, so a strict gate here would refuse the very repair it is
    for. The strict load still runs after the edit, on the staged result.

    The encoding is the one to WRITE back with, detected from the bytes: a BOM
    selects ``utf-8-sig`` (and is preserved), a BOM-less file is tried as
    ``utf-8`` then ``cp1252`` (a BOM-less UTF-8 file therefore stays BOM-less -
    never re-read through ``utf-8-sig``, which would inject a BOM).
    """
    raw = _read_bytes(path)
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            # A BOM promises UTF-8 but the body is not: a one-line refusal
            # anchored to the path, not the codec's byte-offset traceback.
            raise ValueError(f"Cannot decode config file {path}") from None
        encoding = "utf-8-sig"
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
    try:
        data = yaml.safe_load(text)
    except RecursionError:
        # Deeply nested files exceed the recursion limit: a plain refusal,
        # not a traceback.
        raise ValueError(f"{path}:1 is too deeply nested to edit") from None
    except yaml.YAMLError as e:
        # The parser's message carries a snippet of the file, which can hold
        # a token: report the location, never the text, and chain nothing.
        raise ValueError(f"{path}:{_error_line(e)} is not valid YAML") from None
    except (AttributeError, KeyError, TypeError, ValueError):
        # A scalar constructor (``!!int``, ``!!timestamp``) raises its own
        # error before the loader returns, and its message quotes the file
        # value. Keep the one-line, value-free refusal contract.
        raise ValueError(f"{path}:1 cannot read the config values") from None
    if not data:
        raise ValueError(f"Empty config file: {path}")
    if not isinstance(data, dict):
        raise ValueError(
            f"Top-level config must be a mapping of sections, got a {type(data).__name__}"
        )
    return text, encoding


def _count_identities(root: yaml.Node) -> dict[int, int]:
    """How many times each node object is reached, across the whole tree.

    A node reached at more than one path is an anchor the file aliases, so
    rewriting its span would leave a dangling ``*alias``.
    """
    counts: dict[int, int] = {}

    def walk(node: yaml.Node) -> None:
        counts[id(node)] = counts.get(id(node), 0) + 1
        if isinstance(node, MappingNode):
            for k, v in node.value:
                walk(k)
                walk(v)
        elif isinstance(node, SequenceNode):
            for item in node.value:
                walk(item)

    walk(root)
    return counts


def _block_header_comment(span: str, style: str) -> str | None:
    """The comment on a block-scalar header line (``| # note``), else None.

    The header token is ``|`` or ``>`` (*style*, from the node's style -
    never from the source character), optionally preceded on the line by a
    tag or anchor (``!!str | # keep``, ``&n >- # keep``); the pattern is
    matched from the style token, so the prefix does not hide the comment.
    """
    header_line = _LINE_BREAK_RE.split(span, 1)[0]
    # The first style character on the line can sit inside a verbatim tag
    # (!<tag:yaml.org,2002:str> >): try each occurrence in turn and keep the
    # one whose remainder is a real block header, so the tag's '>' cannot
    # hide the header comment.
    start = 0
    while True:
        i = header_line.find(style, start)
        if i == -1:
            return None
        m = _BLOCK_HEADER_RE.match(header_line[i:])
        if m:
            return m.group(1)
        start = i + 1


def _replace_span(text: str, value_node: yaml.Node, rendered: str) -> str:
    """Return *text* with the target value node's span replaced by *rendered*.

    A block scalar is a special unit: its span runs from the ``|``/``>`` header
    through the body, and it already carries the body's final line terminator,
    which is re-emitted so the next key stays on its own line. A comment the
    header carried is re-emitted before that terminator, never after it and
    never without a separator. Every other node type is replaced token-for-
    token; an empty (null) span gets a leading space so the colon keeps its
    separator (``a:`` -> ``a: value``, never ``a:value``).
    """
    start = value_node.start_mark.index
    end = value_node.end_mark.index
    span = text[start:end]
    if isinstance(value_node, ScalarNode) and value_node.style in ("|", ">"):
        # The body's final line break, over PyYAML's full set: \r\n first so
        # it is not cut to its \r half.
        terminator = ""
        for br in _LINE_BREAKS:
            if span.endswith(br):
                terminator = br
                break
        replacement = rendered
        comment = _block_header_comment(span, value_node.style)
        if comment:
            replacement = f"{rendered} {comment}"
        replacement = f"{replacement}{terminator}"
    else:
        replacement = f" {rendered}" if start == end else rendered
    return text[:start] + replacement + text[end:]


def _line_indent(line: str) -> int:
    """Leading-space count of a source line (YAML forbids tab indentation)."""
    return len(line) - len(line.lstrip(" "))


def _covered_lines(node: yaml.Node, text: str) -> set[int]:
    """The lines covered by the spans of *node*'s descendant nodes.

    *node*'s own span is not counted: a block mapping's end mark runs past
    its last entry, to the next lower-indented line, so the section node's
    own span would cover the trailing comment that sits between the
    section's last entry and the next top-level key - exactly where a
    commented sample line belongs.

    A descendant's span is counted because a comment inside it (a nested
    mapping, a block-scalar body) is part of that node's value, not a
    sample line for the section. But PyYAML points a block collection's or
    a block scalar's ``end_mark`` at the next token (or EOF), which can sit
    past a trailing comment at a lower indentation. Covering
    ``end_mark.line`` blindly would swallow that comment and refuse a real
    sample line after a block list, a nested mapping, or a block scalar.
    So a block node covers the lines from its start through the one before
    ``end_mark`` that are blank or indented at least as deep as the node
    itself; a block scalar covers its header and its body lines, judged
    from the first non-blank body line's indentation.
    """
    lines = text.splitlines(keepends=True)
    covered: set[int] = set()
    visited: set[int] = set()
    stack: list[yaml.Node] = []
    if isinstance(node, MappingNode):
        stack = [c for pair in node.value for c in pair]
    elif isinstance(node, SequenceNode):
        stack = list(node.value)
    while stack:
        n = stack.pop()
        # A node may be reached at more than one path (an anchor aliased
        # under several keys) and, with a self-referential alias, at no
        # new path at all. Walk each node object once: a cycle then ends,
        # and an alias DAG stays linear instead of exponential.
        if id(n) in visited:
            continue
        visited.add(id(n))
        if isinstance(n, ScalarNode) and n.style in ("|", ">"):
            covered.add(n.start_mark.line)
            body_indent = None
            for i in range(n.start_mark.line + 1, n.end_mark.line):
                body = lines[i].rstrip("\r\n") if i < len(lines) else ""
                if body.strip():
                    body_indent = _line_indent(body)
                    break
            for i in range(n.start_mark.line + 1, n.end_mark.line):
                if i >= len(lines):
                    break
                body = lines[i].rstrip("\r\n")
                if (body_indent is None or not body.strip()
                        or _line_indent(body) >= body_indent):
                    covered.add(i)
        elif isinstance(n, (MappingNode, SequenceNode)) and not n.flow_style:
            content_indent = n.start_mark.column
            last = n.end_mark.line - 1
            for i in range(n.start_mark.line, last + 1):
                if i >= len(lines):
                    break
                body = lines[i].rstrip("\r\n")
                if (i == n.start_mark.line or not body.strip()
                        or _line_indent(body) >= content_indent):
                    covered.add(i)
        else:
            covered.update(range(n.start_mark.line, n.end_mark.line + 1))
        if isinstance(n, MappingNode):
            stack.extend(c for pair in n.value for c in pair)
        elif isinstance(n, SequenceNode):
            stack.extend(n.value)
    return covered


def _sample_line(
    text: str,
    section_lines: tuple[int, int],
    key: str,
    rendered: str,
    covered: set[int],
) -> tuple[int, int, str] | None:
    """Rewrite the commented sample line for an absent *key*, or None.

    The line must sit inside the section's line span, read ``<indent>#<ws>
    <key>: <placeholder>[<ws>#<trailing comment>]``, and not be covered by
    *covered* (the lines a descendant node's span reaches: a comment inside
    a nested mapping or a block-scalar body is not a sample line). The
    leading comment marker and its following whitespace are dropped
    (uncommenting in place), the placeholder is replaced by *rendered*, and
    the indentation and the trailing comment are preserved. Nothing is
    appended. Returns ``(line index, new line without terminator,
    terminator)``.
    """
    first, last = section_lines
    lines = text.splitlines(keepends=True)
    pattern = re.compile(rf"^([ \t]*)#[ \t]?{re.escape(key)}[ \t]*:(.*)$")
    for i in range(first, min(last + 1, len(lines))):
        if i in covered:
            continue
        line = lines[i]
        # Match the line without its terminator: the placeholder capture
        # must not swallow the \r of a CRLF ending, or the re-emitted
        # ending would double it (\r\r\n). The terminator is carried
        # through as `ending`.
        body = line.rstrip("\r\n")
        m = pattern.match(body)
        if m is None:
            continue
        indent, tail = m.group(1), m.group(2)
        # Everything after "key:" is the placeholder plus, optionally, a
        # trailing comment. The placeholder itself may be quoted (the README
        # sample is), so find the comment start quote-aware, and extend it
        # left over its separating whitespace so that is carried through.
        # line_start=False: the tail follows a colon, so a # at its
        # position 0 is part of the placeholder, not a comment.
        cut = _comment_start(tail, line_start=False)
        if cut != -1:
            while cut > 0 and tail[cut - 1] in " \t":
                cut -= 1
        trailing = tail[cut:] if cut != -1 else ""
        new_line = f"{indent}{key}: {rendered}{trailing}"
        ending = line[len(body):]
        return i, new_line, ending
    return None


def _comment_start(text: str, *, line_start: bool = True) -> int:
    """Index of the ``#`` that starts a YAML comment in *text*, else -1.

    A comment starts at a ``#`` preceded by whitespace, outside
    single/double quotes - or at position 0 when *line_start*, i.e. the
    text can stand at the start of a line. A tail after ``key:`` cannot:
    the character before it is the colon, so a ``#`` at its position 0 is
    part of the value, not a comment.
    """
    quote: str | None = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 and line_start or (i > 0 and text[i - 1] in " \t")):
            return i
    return -1


def set_value_in_text(
    text: str,
    section: str,
    key: str,
    value: object,
    path: str = "<file>",
) -> tuple[str, str, tuple[int, int]]:
    """Return ``(new_text, rendered, (start, end))`` for ``section.key = value``.

    Pure: the original text in, the edited text out, with the rendered value
    and the byte span it replaced (in the original text; for the sample-line
    insertion, the span of the rewritten line in the new text). *path* only
    appears in the refusal messages. Every refusal the text itself triggers
    raises ValueError on one line naming ``path:line`` and the reason: an
    absent section or key (except the commented auth_token sample line), a
    decoded duplicate of either, a section that is not a mapping, a target
    that holds a block mapping or block sequence, a target shared by an anchor
    or alias, or a value that cannot be rendered.
    """
    try:
        root = yaml.compose(text)
    except RecursionError:
        # Deep nesting exceeds the recursion limit: a plain refusal.
        raise ValueError(_fmt(path, 1, "is too deeply nested to edit")) from None
    except yaml.YAMLError as e:
        line = _error_line(e)
        # from None: the parser's message carries a snippet of the file,
        # which can hold a token; the location is all the caller needs.
        raise ValueError(_fmt(path, line, "is not valid YAML")) from None
    if not isinstance(root, MappingNode) or not root.value:
        raise ValueError(_fmt(path, 1, "top-level config must be a non-empty mapping"))

    section_pairs = [(k, v) for (k, v) in root.value if k.value == section]
    if len(section_pairs) > 1:
        line = section_pairs[0][0].start_mark.line + 1
        raise ValueError(
            _fmt(path, line, f"duplicate {section} section; the loader keeps only the last one"))
    if not section_pairs:
        raise ValueError(
            _fmt(path, 1, f"{section} section not found; config set does not insert sections"))
    section_key_node, section_val_node = section_pairs[0]
    if not isinstance(section_val_node, MappingNode):
        line = section_key_node.start_mark.line + 1
        raise ValueError(_fmt(path, line,
                              f"{section} must be a mapping, not a {type(section_val_node).__name__}"))

    target_pairs = [(k, v) for (k, v) in section_val_node.value if k.value == key]
    if len(target_pairs) > 1:
        line = target_pairs[0][0].start_mark.line + 1
        raise ValueError(_fmt(path, line,
                              f"duplicate {section}.{key}; the loader keeps only the last one"))

    if not target_pairs:
        if section == _SAMPLE_SECTION and key == _SAMPLE_KEY:
            # The sample line is a comment, so it is outside the composed
            # value's line extent: the section's FILE extent runs from the
            # section key to the line before the next top-level key (or EOF),
            # which is where a commented sample may sit.
            sidx = next(i for i, (k, _) in enumerate(root.value) if k.value == section)
            first = section_key_node.start_mark.line
            if sidx + 1 < len(root.value):
                last = root.value[sidx + 1][0].start_mark.line - 1
            else:
                last = len(text.splitlines(keepends=True)) - 1
            rendered = _render_for_file(
                value, in_flow=section_val_node.flow_style)
            hit = _sample_line(
                text, (first, last), key, rendered,
                _covered_lines(section_val_node, text))
            if hit is not None:
                idx, new_line, ending = hit
                lines = text.splitlines(keepends=True)
                lines[idx] = new_line + ending
                start = sum(len(l) for l in lines[:idx])
                return "".join(lines), rendered, (start, start + len(new_line) + len(ending))
        line = section_key_node.start_mark.line + 1
        raise ValueError(_fmt(path, line,
                              f"{section}.{key} not found; config set does not insert keys"))

    target_key_node, value_node = target_pairs[0]
    line = target_key_node.start_mark.line + 1
    # Flow-ness comes from the composed node, never from the source
    # character: an anchor or tag sits between the colon and the `{`, so
    # the node's start_mark points at `&`/`!`, not at the flow opener.
    if isinstance(value_node, MappingNode) and not value_node.flow_style:
        raise ValueError(
            _fmt(path, line, f"{section}.{key} holds a block mapping; edit the file directly"))
    if isinstance(value_node, SequenceNode) and not value_node.flow_style:
        raise ValueError(
            _fmt(path, line, f"{section}.{key} holds a block sequence; edit the file directly"))

    try:
        shared = _count_identities(root).get(id(value_node), 0) > 1
    except RecursionError:
        # A self-referencing anchor (x: &a [*a]) composes into a cycle in
        # the node graph: walking it never ends, and the edit cannot be
        # proved. Refuse plainly, on one line.
        raise ValueError(_fmt(path, line,
                               "the file uses a recursive structure; "
                               "config set cannot prove the edit")) from None
    if shared:
        raise ValueError(_fmt(path, line,
                              f"{section}.{key} is shared by an anchor or alias; config set cannot "
                              "rewrite a node the file reaches at more than one path"))

    parent_is_flow = section_val_node.flow_style
    rendered = _render_for_file(value, in_flow=parent_is_flow)
    new_text = _replace_span(text, value_node, rendered)
    return new_text, rendered, (value_node.start_mark.index, value_node.end_mark.index)


def _error_line(e: yaml.YAMLError) -> int:
    """The 1-based line a YAML parse error points at, else 1."""
    mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
    return (mark.line + 1) if mark is not None else 1


def _prove_section(
    ov: MappingNode,
    nv: MappingNode,
    key: str,
    section: str,
    path: str,
    section_key_node: yaml.Node,
) -> None:
    """Prove the new section differs from the old only in the target key.

    Two modes, decided by whether the key composes in the original:

    - **Replace.** The key is present in both; it keeps its index, its key
      node is unchanged, and every other pair is type/tag/value-identical.
    - **Insert** (the commented sample line). The key is absent from the
      original and present exactly once in the new; the new pairs with that
      one removed match the original pairs one for one, in order.
    """
    orig_idx = [i for i, (k, _) in enumerate(ov.value) if k.value == key]
    new_idx = [i for i, (k, _) in enumerate(nv.value) if k.value == key]
    if len(orig_idx) == 1:
        if len(new_idx) != 1 or new_idx[0] != orig_idx[0] or len(nv.value) != len(ov.value):
            raise ValueError(_fmt(path, section_key_node.start_mark.line + 1,
                                  f"the edit would change the {section} section structure"))
        t = orig_idx[0]
        for i, ((ak, av), (bk, bv)) in enumerate(zip(ov.value, nv.value)):
            if i == t:
                if not _same_node(ak, bk):
                    raise ValueError(_fmt(path, ak.start_mark.line + 1,
                                          f"the edit would change the {section}.{key} key"))
                continue  # the value itself: the one allowed change
            if not (_same_node(ak, bk) and _same_node(av, bv)):
                raise ValueError(_fmt(path, ak.start_mark.line + 1,
                                      f"the edit would change {section}.{ak.value} "
                                      f"outside {section}.{key}"))
        return
    if len(orig_idx) != 0 or len(new_idx) != 1:
        raise ValueError(_fmt(path, section_key_node.start_mark.line + 1,
                              f"the edit would change the {section} section structure"))
    t = new_idx[0]
    reduced = [pair for i, pair in enumerate(nv.value) if i != t]
    if (len(reduced) != len(ov.value)
            or not all(_same_node(ak, bk) and _same_node(av, bv)
                       for (ak, av), (bk, bv) in zip(ov.value, reduced))):
        raise ValueError(_fmt(path, section_key_node.start_mark.line + 1,
                              f"the edit would change the {section} section "
                              f"outside {section}.{key}"))


def _same_node(a: yaml.Node, b: yaml.Node) -> bool:
    """Whether two composed nodes are identical in type, tag and value.

    Recursive, in order: a mapping pair list and a sequence item list must
    match element for element. Aliases compose to the anchor node object, so
    a shared node compares against itself and needs no special case.
    """
    if type(a) is not type(b) or a.tag != b.tag:
        return False
    if isinstance(a, ScalarNode):
        return a.value == b.value
    if isinstance(a, MappingNode):
        if len(a.value) != len(b.value):
            return False
        return all(_same_node(ak, bk) and _same_node(av, bv)
                   for (ak, av), (bk, bv) in zip(a.value, b.value))
    if isinstance(a, SequenceNode):
        if len(a.value) != len(b.value):
            return False
        return all(_same_node(x, y) for x, y in zip(a.value, b.value))
    return True


def _string_node(node: yaml.Node) -> bool:
    """Whether a composed node is a plain or quoted scalar (decoded: a string)."""
    return isinstance(node, ScalarNode) and node.style in (None, "'", '"')


# C0 controls, space, DEL, C1 controls, and every Unicode whitespace
# character: none can appear in a resolvable host (getaddrinfo), any of
# them in a decoded server.host means serve cannot bind it.
_UNSERVEABLE_HOST = re.compile(r"[\x00-\x20\x7f-\x9f\s]")


def _live_section(root: MappingNode, name: str) -> tuple[yaml.Node, MappingNode] | None:
    """The LAST top-level *name* mapping - the one the loader keeps - or None.

    PyYAML loads duplicate top-level keys last-wins, so a gate that reads
    the first section validates a section serve never sees while the live
    one passes unchecked (review-146 C4). Diagnostics must anchor to the
    live section's lines too: a refusal that points at a dead section sends
    the user to fix the wrong line.
    """
    found: tuple[yaml.Node, MappingNode] | None = None
    for k, v in root.value:
        if k.value == name and isinstance(v, MappingNode):
            found = (k, v)
    return found


def _field_node(section: MappingNode | None, name: str) -> yaml.Node | None:
    """The LAST ``name`` pair of *section* - the one the loader keeps.

    PyYAML loads duplicate mapping keys last-wins, the same reason
    ``_live_section`` reads the last top-level section: a gate that read
    the FIRST duplicate validated a pair serve never sees while the live
    one passes unchecked - and false-refused a serveable file at its dead
    line (review-146 P1, shape-gate-decoded-blind).
    """
    if section is None:
        return None
    found = None
    for k, v in section.value:
        if k.value == name:
            found = v
    return found


def _prove_structural(
    original_text: str,
    new_text: str,
    section: str,
    key: str,
    path: str,
) -> MappingNode:
    """Gate 1 of five: compose both texts and compare every node outside the target."""
    try:
        orig_root = yaml.compose(original_text)
        new_root = yaml.compose(new_text)
    except RecursionError:
        raise ValueError(_fmt(path, 1,
                               "the edit cannot be proved: the file is too deeply nested")) from None
    except yaml.YAMLError as e:
        raise ValueError(
            _fmt(path, _error_line(e), "the edit would produce invalid YAML")) from None
    if not isinstance(orig_root, MappingNode) or not isinstance(new_root, MappingNode):
        raise ValueError(_fmt(path, 1, "the edit would change the top-level structure"))
    if len(orig_root.value) != len(new_root.value):
        raise ValueError(_fmt(path, 1, "the edit would add or remove top-level keys"))
    s = next((i for i, (k, _) in enumerate(orig_root.value) if k.value == section), None)
    if s is None:
        raise ValueError(_fmt(path, 1, f"the edit would remove the {section} section"))
    try:
        for i, ((ok, ov), (nk, nv)) in enumerate(zip(orig_root.value, new_root.value)):
            if i != s:
                if not (_same_node(ok, nk) and _same_node(ov, nv)):
                    raise ValueError(_fmt(path, ok.start_mark.line + 1,
                                          f"the edit would change {ok.value} outside {section}.{key}"))
                continue
            if (not _same_node(ok, nk) or not isinstance(ov, MappingNode)
                    or not isinstance(nv, MappingNode)):
                raise ValueError(_fmt(path, ok.start_mark.line + 1,
                                      f"the edit would change the {section} section"))
            _prove_section(ov, nv, key, section, path, ok)
    except RecursionError:
        # A recursive alias makes _same_node's walk of the composed tree
        # never end: one plain refusal, not a traceback.
        raise ValueError(_fmt(path, 1,
                               "the file uses a recursive structure; "
                               "the edit cannot be proved")) from None
    return new_root


def _prove_shape(new_text: str, new_root: MappingNode, path: str) -> dict:
    """Gate 2 of five: the five weakly-typed fields serve depends on."""
    # Shape, judged on the composed result and its decoded form: the node
    # must be a plain/quoted scalar (a block scalar, mapping or sequence
    # here would crash serve), and the scalar must DECODE to a string
    # (``host: 1`` composes to a scalar but decodes to an int). A missing
    # section or key takes a loader default and is fine.
    #
    # The section read is the LIVE one - the LAST duplicate top-level
    # mapping, the one the loader keeps and serve reads (review-146 C4):
    # the first section may be dead, and a gate that validates it passes an
    # unserveable live value (a block-scalar host decodes to a string and
    # reaches getaddrinfo; a list host escapes as a guard traceback). A key
    # absent from the live section's pairs but present in the decoded value
    # arrived through a ``<<`` merge: the decoded value is still judged,
    # anchored to the section's key line.
    try:
        decoded = yaml.safe_load(new_text)
    except yaml.YAMLError:
        raise ValueError(f"{path}: is not valid YAML after the edit") from None
    if not isinstance(decoded, dict):
        raise ValueError(f"{path}: top-level config must be a mapping")

    def decoded_field(section: str, key: str):
        sec = decoded.get(section)
        return sec.get(key) if isinstance(sec, dict) else None

    def section_line(entry: tuple[yaml.Node, MappingNode] | None) -> int:
        return entry[0].start_mark.line + 1 if entry is not None else 1

    # serve binds server.host only for a transport that opens a socket:
    # transport: stdio never binds (run_sdk_stdio takes no host), so the
    # unserveable-host gate below is transport-conditional, like the serve
    # guards further down (review-146 r3 P1, host-gate-scope). Judged on
    # the DECODED transport, which serve reads: an absent transport keeps
    # the loader's default "both" and stays gated; an invalid transport
    # value is refused by the strict-load gate regardless.
    server_transport = decoded_field("server", "transport")

    for sec, fld in (("server", "host"), ("ui", "host"), ("embedding", "cache_dir"),
                     ("indexing", "data_dir")):
        entry = _live_section(new_root, sec)
        node = _field_node(entry[1], fld) if entry is not None else None
        val = decoded_field(sec, fld)
        if node is not None:
            if not _string_node(node):
                kind = ("a block scalar" if isinstance(node, ScalarNode)
                        else "a mapping" if isinstance(node, MappingNode)
                        else "a sequence")
                raise ValueError(_fmt(path, node.start_mark.line + 1,
                                      f"{sec}.{fld} must be a string, got {kind}; "
                                      "the edit would leave serve unable to start"))
            if not isinstance(val, str):
                raise ValueError(_fmt(path, node.start_mark.line + 1,
                                      f"{sec}.{fld} must be a string, got a "
                                      f"{type(val).__name__}; "
                                      "the edit would leave serve unable to start"))
        elif val is not None and not isinstance(val, str):
            # Merge-resolved: no direct pair, but serve reads the decoded one.
            raise ValueError(_fmt(path, section_line(entry),
                                  f"{sec}.{fld} must be a string, got a "
                                  f"{type(val).__name__}; "
                                  "the edit would leave serve unable to start"))
        # The decoded string itself, whatever node delivered it (direct,
        # merged, behind a dead duplicate): when a transport opens a
        # socket, serve hands server.host to getaddrinfo, which cannot
        # resolve a string carrying any whitespace or control character -
        # a quoted "127.0.0.1\n" or a merged block scalar decode to a str
        # that type checks pass but the bind fails on (review-146 P1,
        # shape-gate-decoded-blind). transport: stdio never binds, so it
        # is exempt (review-146 r3 P1, host-gate-scope). The path fields
        # keep any string: whitespace is legal in a path.
        host_field = (sec == "ui"
                      or (sec == "server" and server_transport != "stdio"))
        if (host_field and isinstance(val, str)
                and _UNSERVEABLE_HOST.search(val)):
            raise ValueError(_fmt(
                path, node.start_mark.line + 1 if node is not None
                else section_line(entry),
                f"{sec}.{fld} cannot be bound: the host string contains "
                "whitespace or control characters; the edit would leave "
                "serve unable to start"))
    entry = _live_section(new_root, "upload")
    node = _field_node(entry[1], "allowed_extensions") if entry is not None else None
    val = decoded_field("upload", "allowed_extensions")
    bad = (not isinstance(val, list) or not all(isinstance(e, str) for e in val))
    if node is not None:
        if (not isinstance(node, SequenceNode)
                or not all(_string_node(item) for item in node.value) or bad):
            raise ValueError(_fmt(path, node.start_mark.line + 1,
                                  "upload.allowed_extensions must be a sequence of strings; "
                                  "the edit would leave serve unable to start"))
    elif val is not None and bad:
        # Merge-resolved, as above.
        raise ValueError(_fmt(path, section_line(entry),
                              "upload.allowed_extensions must be a sequence of strings; "
                              "the edit would leave serve unable to start"))
    return decoded


def _prove_value(
    decoded: dict,
    new_root: MappingNode,
    section: str,
    key: str,
    value: object,
    path: str,
) -> None:
    """Gate 3 of five: the staged target must decode to the requested value."""
    # Value gate: the staged target must DECODE to the requested value,
    # judged on the decoded file, not on how it was rendered. Type-aware:
    # bool is not int, int is not float, str stays str, None stays None.
    entry = _live_section(new_root, section)
    tgt = _field_node(entry[1], key) if entry is not None else None
    vline = tgt.start_mark.line + 1 if tgt is not None else 1
    sec = decoded.get(section)
    if not isinstance(sec, dict) or key not in sec:
        raise ValueError(_fmt(path, vline,
                              f"the staged {section}.{key} did not survive decoding"))
    staged = sec[key]
    if type(staged) is not type(value) or staged != value:
        raise ValueError(_fmt(path, vline,
                              f"the staged {section}.{key} does not decode to the requested value"))


def _prove_strict_load(staged_path: str, path: str) -> GuaipecaConfig:
    """Gate 4 of five: the staged file must load as written, one fixed line if not."""
    try:
        cfg = GuaipecaConfig.from_yaml(staged_path, apply_env_token=False)
    except yaml.YAMLError:
        raise ValueError(f"{path}: is not valid YAML after the edit") from None
    except (AttributeError, TypeError, KeyError, RecursionError):
        # A value shape the loader cannot walk (a string corpus, an int
        # section, a missing key) would otherwise escape as a traceback.
        # Fixed text, no type name and no loader message: both can echo a
        # file value (a token) back into a refusal for an unrelated edit.
        raise ValueError(f"{path}: the edited config could not be loaded") from None
    except ValueError:
        # The loader embeds file values in its messages (e.g. "got: '...'"),
        # which would leak a token through an edit of an unrelated key.
        # Fixed, value-free text, and chain nothing.
        raise ValueError(
            f"{path}: the edited config would not load with the current checks") from None
    return cfg


def _prove_serve_guards(cfg: GuaipecaConfig, path: str) -> None:
    """Gate 5 of five: the pre-construction server and UI serve guards."""
    from .mcp_sdk.http import (
        _allowed_origin_patterns,
        _check_bind_exposure_and_announce,
        _validate_allowed_hosts,
    )

    if cfg.server.transport in ("http", "both"):
        # announce=False: the editor is not starting a server, so the
        # loopback-without-auth announcement would say something untrue; the
        # refusal itself is identical. Each guard gets a fixed string: the
        # origin/host guards name the offending entry in their own message,
        # and that entry can be a file value (a token).
        try:
            _check_bind_exposure_and_announce(
                cfg.server.host, cfg.server.auth_token, announce=False)
        except ValueError:
            raise ValueError(
                f"{path}: refusing to serve an unauthenticated public bind") from None
        try:
            _allowed_origin_patterns(cfg.server.allowed_origins)
        except ValueError:
            raise ValueError(
                f"{path}: server.allowed_origins is invalid for serve: an entry "
                "contains '*' and origin matching is exact") from None
        try:
            _validate_allowed_hosts(cfg.server.allowed_hosts)
        except ValueError:
            raise ValueError(
                f"{path}: server.allowed_hosts is invalid for serve: an entry "
                "carries a scheme or an '*' that is not a trailing ':*' wildcard") from None

    # The UI opens its own socket regardless of server.transport, so the same
    # bind and Host guards are proved unconditionally, with a fixed,
    # value-free refusal for the same reason as the server guards above.
    try:
        _check_bind_exposure_and_announce(
            cfg.ui.host,
            cfg.effective_ui_auth_token,
            announce=False,
            section="ui",
            env_var="GUAIPECA_UI_AUTH_TOKEN",
        )
    except ValueError:
        raise ValueError(
            f"{path}: refusing to serve an unauthenticated public UI bind") from None
    try:
        _validate_allowed_hosts(cfg.ui.allowed_hosts, key="ui.allowed_hosts")
    except ValueError:
        raise ValueError(
            f"{path}: ui.allowed_hosts is invalid: an entry carries a scheme "
            "or an '*' that is not a trailing ':*' wildcard") from None


def _prove_result(
    original_text: str,
    new_text: str,
    section: str,
    key: str,
    value: object,
    staged_path: str,
    path: str,
) -> None:
    """Prove the staged edit before it may replace the original.

    Five gates, each a refusal on one line anchored to *path*:

    1. **Structural.** Compose both texts; every node outside the target
       ``section.key`` value must be identical in type, tag, value and order.
    2. **Shape.** The five weakly-typed fields serve depends on must hold a
       shape it accepts in the composed result: a plain/quoted scalar (a
       string) for ``server.host``, ``ui.host``, ``embedding.cache_dir`` and
       ``indexing.data_dir``; a sequence of such scalars for
       ``upload.allowed_extensions``. A missing section or key is fine: the
       loader fills a default.
    3. **Value.** The staged target must decode to the requested *value*,
       type-aware: bool is not int, int is not float, str stays str, None
       stays None. This is independent of rendering: a corrupted render -
       a comma or quote swallowed by the surrounding context - fails here
       even when every other gate reads the composed tree fine.
    4. **Strict load.** The staged file must load as a ``GuaipecaConfig``
       with the environment token override off - the file as written, not the
       calling shell.
    5. **Serve guards.** When the staged transport opens a socket, the three
       pre-construction server guards (bind exposure, origin and host
       allowlists) must pass on it; the UI bind and `ui.allowed_hosts` guards
       always run because `guaipeca ui` binds regardless of `server.transport`.
    """
    new_root = _prove_structural(original_text, new_text, section, key, path)
    decoded = _prove_shape(new_text, new_root, path)
    _prove_value(decoded, new_root, section, key, value, path)
    cfg = _prove_strict_load(staged_path, path)
    _prove_serve_guards(cfg, path)


def write_config_value(
    path: str,
    section: str,
    key: str,
    value: object,
    *,
    dry_run: bool = False,
) -> str:
    """Stage, prove and atomically write ``section.key = value`` into *path*.

    The whole read-modify-write happens under the advisory lock on
    ``<target dir>/.guaipeca-config.lock`` (acquired before the first read and
    held through :func:`os.replace`): the file is read, the edit computed, a
    ``.guaipeca-set-*`` temp staged in the target's directory with the
    original's encoding and mode, the staged result proven, and only then
    swapped in. A refusal raises ValueError on one line, leaves the original
    byte-identical and leaves no temp behind.

    Returns the rendered value on a real write. With ``dry_run=True`` the
    edit is proven but not applied: no lock is taken (nothing is written),
    the proof temp is staged in the system temp dir and removed, the
    target's directory is left untouched, and the return value is the
    unified diff the write would have made.

    No message may carry file text: parser errors are reported as a line
    number only and never chained (``from None``), so a token in the file
    cannot leak into a refusal for any target.
    """
    real = os.path.realpath(path)
    try:
        # A FIFO or device would block the read (or the lock open) with no
        # error: the target must be a regular file, full stop.
        if not stat_module.S_ISREG(os.stat(real).st_mode):
            raise ValueError(f"{real}: is not a regular file")
        if dry_run:
            return _dry_run(real, section, key, value)
        target_dir = os.path.dirname(real) or "."
        lock_path = os.path.join(target_dir, CONFIG_LOCK_FILENAME)
        with file_lock(lock_path, raise_on_open_error=True, no_follow=True):
            return _apply(real, target_dir, section, key, value)
    except OSError as e:
        # Lock open, stage, chmod or replace failed: one clean line anchored
        # to the config file, original left untouched.
        raise ValueError(f"{real}: {e.strerror or e}") from e


def _detect_config_encoding(raw: bytes) -> str | None:
    """The encoding the loader's cascade (:func:`_read_config_text`) picks.

    Mirrors ``GuaipecaConfig``'s order - ``utf-8-sig`` (which decodes a
    BOM-less file too) then ``cp1252`` - and returns None when neither
    decodes, which is the loader's own failure case.
    """
    for enc in ("utf-8-sig", "cp1252"):
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return None


def _encoding_regime(enc: str | None) -> str | None:
    """BOM-less UTF-8 and UTF-8-with-BOM are one decoding regime."""
    return "utf-8" if enc in ("utf-8", "utf-8-sig") else enc


def _read_and_render(real: str, section: str, key: str, value: object):
    """Read the file, compute the edit, and the bytes to stage."""
    text, encoding = read_config_for_edit(real)
    new_text, rendered, _span = set_value_in_text(text, section, key, value, path=real)
    try:
        payload = new_text.encode(encoding)
    except UnicodeEncodeError:
        # from None: the codec error names the offending character,
        # which for a token target is the value itself.
        raise ValueError(
            f"{real}: the new value cannot be encoded in the file's "
            f"{encoding} encoding") from None
    # The loader re-detects the encoding from the bytes it reads. An edit
    # can flip that detection: a cp1252 file whose only invalid-UTF-8 byte
    # sat in the edited value becomes valid UTF-8 once the value is gone,
    # and the loader would silently re-decode an untouched leaf under the
    # new regime (review-146 C3: '/tmp/caf\u00c3\u00a9' -> '/tmp/café').
    # No leaf outside the target subtree may differ, so a regime change is
    # refused - the safe fail-closed choice; re-saving the file as UTF-8 in
    # one edit at a time is the user's way out.
    staged_regime = _encoding_regime(_detect_config_encoding(payload))
    if staged_regime != _encoding_regime(encoding):
        staged = _detect_config_encoding(payload)
        raise ValueError(
            f"{real}: the edited file would be read as "
            f"{staged or 'no known encoding'} instead of {encoding}; refusing "
            "so no value outside the edit changes its decoding")
    return text, new_text, rendered, payload


def _is_merge_key(k: yaml.Node) -> bool:
    """Whether a composed key is a merge key - by TAG, like the loader.

    PyYAML's flatten_mapping dispatches on the key TAG
    ``tag:yaml.org,2002:merge`` - the tag compose assigns both to a plain
    ``<<`` (via the implicit resolver) and to an explicit ``!!merge`` on
    any key, including an explicit-key ``? !!merge t`` pair. Detecting
    merges by key VALUE (``k.value == "<<"``) missed every tagged form,
    while following quoted ``"<<"`` keys the loader never merges
    (review-146 r4 P0, mask-merge-bypass).
    """
    return k.tag == "tag:yaml.org,2002:merge"


def _merge_targets(value: yaml.Node):
    """Yield the mapping nodes a merge-key value contributes.

    PyYAML flattens merge keys at load time - dispatched by key TAG, see
    ``_is_merge_key`` - and keeps the pair as-is in the composed tree, so
    an alias composes to the anchor node itself. Anything that reads
    composed pairs must follow every merge key the loader would flatten:
    a mapping node, or a sequence of mapping nodes (PyYAML accepts both).
    """
    if isinstance(value, MappingNode):
        yield value
    elif isinstance(value, SequenceNode):
        for item in value.value:
            yield from _merge_targets(item)


def _collect_auth_token_spans(
    mnode: MappingNode,
    tokens: set[str],
    spans: set[tuple[int, int]],
    seen: set[int],
) -> None:
    """Collect the ``auth_token`` values and source spans of one section mapping.

    Direct pairs and pairs reached through merge keys (plain ``<<`` or
    tagged, dispatched by key TAG, see ``_is_merge_key``), with a cycle
    guard for self-referential anchors. A scalar value is masked at its own
    span and its decoded string (and its line-break-stripped form, for a
    block scalar) is collected for literal redaction; a NON-scalar value -
    a dead duplicate's list or mapping - is masked as one whole span,
    because its items can carry the live token's literal. A missing or
    empty scalar carries nothing to hide.
    """
    if id(mnode) in seen:
        return
    seen.add(id(mnode))
    for k, v in mnode.value:
        # MERGE FIRST, exactly like the loader: flatten_mapping dispatches
        # on the key TAG and DELETES a merge-tagged pair, so such a key can
        # never also be the live auth_token pair. Testing the literal name
        # first let a merge-tagged key whose text is "auth_token" take the
        # token branch and never follow the merge (review-146 r5 P0).
        if _is_merge_key(k):
            for target in _merge_targets(v):
                _collect_auth_token_spans(target, tokens, spans, seen)
        elif k.value == "auth_token":
            if isinstance(v, ScalarNode):
                if v.value not in (None, ""):
                    tokens.add(v.value)
                    stripped = v.value.rstrip()
                    if stripped and stripped != v.value:
                        tokens.add(stripped)
                    spans.add((v.start_mark.index, v.end_mark.index))
            else:
                # A non-scalar auth_token (a dead duplicate's list or
                # mapping): mask the whole value, its items can carry the
                # live token's literal.
                spans.add((v.start_mark.index, v.end_mark.index))


def _root_named_sections(root: MappingNode, name: str, seen: set[int]):
    """Yield every top-level *name* mapping the loader can reach.

    Direct pairs of the root mapping, plus sections reached through any
    root-level merge key (plain ``<<`` or tagged, see ``_is_merge_key``):
    PyYAML flattens merges at load time and keeps the pair as-is in the
    composed tree, so a document-level merge supplying ``server:`` or
    ``ui:`` leaves no literal section pair at the composed root even though
    the loader keeps the merged section (review-146 P0, mask-merge-bypass).
    The merge value is a mapping or a sequence of mappings, and a merge
    target may itself carry further ``<<`` keys (merge-of-merge). The seen set
    is the WALK'S OWN cycle guard and must not be shared with
    ``_collect_auth_token_spans``: a mark registered here would silence
    collection of the same anchor from inside a section (review-146 r3 P0).
    """
    if id(root) in seen:
        return
    seen.add(id(root))
    for k, v in root.value:
        # MERGE FIRST, like the loader (review-146 r5 P0): flatten_mapping
        # dispatches on the key TAG and deletes a merge-tagged pair, so a
        # merge-tagged key whose text is "server" supplies a section through
        # the merge and is never itself the live server pair. Testing the
        # literal name first yielded the merge SOURCE as if it were the
        # section and never followed the merge.
        if _is_merge_key(k):
            for target in _merge_targets(v):
                yield from _root_named_sections(target, name, seen)
        elif k.value == name and isinstance(v, MappingNode):
            yield v


def _mask_token_for_display(text: str) -> str:
    """A display copy of *text* with every ``server``/``ui`` auth_token masked.

    Used only for the dry-run diff: the real write, the proof and the staged
    payload keep the true text. Each text is composed independently, so an
    offset shift from the edit cannot misplace the mask.

    The loader resolves ``<<`` merge keys and keeps the LAST duplicate
    top-level ``server:`` (or ``ui:``) section, so the live token is not
    necessarily the first section's first pair - and the same literal can sit
    in a comment, another key's value, or an anchor definition outside any
    section mapping (README: the token is masked "wherever it appears in a
    diff - including as context of an unrelated edit"). Redaction is therefore
    by VALUE, in two passes over every top-level ``server:``/``ui:`` mapping
    the loader can reach - direct pairs and root-level merges (plain ``<<`` or
    tagged, by key TAG) - with merges inside each section resolved. Each walk
    keeps a SEPARATE cycle guard: a root walk's marks must not silence the
    collector (review-146 r3 P0), and collecting a node twice is idempotent:

    1. span-mask every ``auth_token`` value node (scalar or not) so the key
       itself reads ``(hidden)``;
    2. literal-replace every collected decoded token string anywhere in the
       copy, which catches the comment, other-key and anchor-site copies.

    A text with no ``auth_token`` value - or one that does not compose - is
    returned unchanged. Spans are masked back-to-front so offsets stay valid;
    the mask text is display-only, so collapsing a block-scalar span into it
    is acceptable.
    """
    try:
        root = yaml.compose(text)
    except (yaml.YAMLError, RecursionError):
        return text
    if not isinstance(root, MappingNode):
        return text
    tokens: set[str] = set()
    spans: set[tuple[int, int]] = set()
    # TWO guards per walk, never one set (review-146 r3 P0, mask-merge-bypass):
    # the root walk marks every root-level << merge target it visits, and a
    # shared set let those marks make the collector skip the SAME anchor
    # when a section merged it in-section - the live token then printed
    # verbatim in an unrelated diff. A double collection costs nothing.
    collect_seen: set[int] = set()
    for name in ("server", "ui"):
        root_seen: set[int] = set()
        for section in _root_named_sections(root, name, root_seen):
            _collect_auth_token_spans(section, tokens, spans, collect_seen)
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + "(hidden)" + text[end:]
    # Longest first: a shorter token that is a substring of a longer one
    # must not cut the longer match apart.
    for tok in sorted(tokens, key=len, reverse=True):
        if tok in text:
            text = text.replace(tok, "(hidden)")
    return text


def _dry_run(real: str, section: str, key: str, value: object) -> str:
    """Prove the edit without touching the target's directory.

    No lock - nothing is written, so there is nothing to serialise - and
    the proof temp lives in the system temp dir, so a dry run succeeds in
    a read-only directory and leaves no lock file or temp behind.
    Returns the unified diff the write would have made. The diff never
    carries ``server.auth_token`` or ``ui.auth_token``: its value span is
    masked in both display copies before the diff is computed, whatever key
    is being edited.
    """
    text, new_text, _rendered, payload = _read_and_render(real, section, key, value)
    fd, tmp = tempfile.mkstemp(prefix=".guaipeca-set-", dir=tempfile.gettempdir())
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        _prove_result(text, new_text, section, key, value, tmp, real)
    finally:
        os.remove(tmp)
    # Redact AFTER the proof, on display copies only: the diff may show the
    # token as context or inside a rewritten line even when the edited key
    # is unrelated.
    text = _mask_token_for_display(text)
    new_text = _mask_token_for_display(new_text)
    diff = difflib.unified_diff(
        text.splitlines(),
        new_text.splitlines(),
        fromfile=real, tofile=real, lineterm="")
    # Every diff line gets its own terminator: splitlines() drops the file's
    # final-newline state, and without this a file that lacked one glued the
    # last "-" and "+" lines together ("-  port: 8090+  port: 9000").
    return "".join(f"{line}\n" for line in diff)


def _apply(real: str, target_dir: str, section: str, key: str, value: object) -> str:
    """Stage in the target's directory, prove, and swap in with os.replace."""
    text, new_text, rendered, payload = _read_and_render(real, section, key, value)
    fd, tmp = tempfile.mkstemp(prefix=".guaipeca-set-", dir=target_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat_module.S_IMODE(os.stat(real).st_mode))
        _prove_result(text, new_text, section, key, value, tmp, real)
        os.replace(tmp, real)
        return rendered
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
