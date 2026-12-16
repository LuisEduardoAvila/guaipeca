"""The compose-span editor for ``config set`` (issue #129, P1).

``config set`` edits one ``section.key`` in a YAML config in place while
preserving every byte the edit does not target. These tests are written
against the desired behaviour of the P1 editor core:

- location via ``yaml.compose`` (decoded key comparison, block and flow
  sections, quoted/escaped/explicit keys), not line regexes;
- replacement of only the target value node's span;
- the render rules (null/bool/int/float/string, flow-context quoting);
- block-scalar replacement as one header-plus-body unit;
- the single insertion path (the commented ``server.auth_token`` sample
  line) and the ``server.auth_token ''`` refusal;
- the pre-write proof (structure outside the target, strict load of the
  staged file, the four value-shape checks, the three serve guards);
- the atomic locked write (staged temp, fsync, mode, ``os.replace``,
  no temp left, original byte-identical on refusal) and ``dry_run``.
"""

from __future__ import annotations

import os
import time
import traceback

import pytest
import yaml

from guaipeca.config import GuaipecaConfig
from guaipeca.config_editor import (
    read_config_for_edit,
    set_value_in_text,
    write_config_value,
)

TEMPLATE = (
    "# MCP Server configuration\n"
    "server:\n"
    "  transport: both                # stdio | http | both\n"
    "  port: 8090                     # HTTP port (if http or both)\n"
    "  host: 127.0.0.1                # HTTP bind address\n"
    "  # auth_token: <your-secret-token>  # Optional: set to require Bearer token auth on HTTP\n"
    "  # allowed_hosts:                   # Optional: extra exact Host header values the\n"
    "  #   # DNS-rebinding check accepts\n"
    "upload:\n"
    "  allow: [\"epm-docs\"]\n"
)


def _write(tmp_path, text: str, name: str = "c.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


# ---- location: compose, decoded keys, block and flow ---------------------


def test_plain_scalar_replace_preserves_everything_around(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090  # the port\n  host: 127.0.0.1\n")
    new_text, rendered, (start, end) = set_value_in_text(
        open(p).read(), "server", "port", 9000)
    assert new_text == "server:\n  port: 9000  # the port\n  host: 127.0.0.1\n"
    assert rendered == "9000"
    assert (start, end) == (16, 20)
    # bytes outside the span are carried through verbatim
    original = open(p).read()
    assert new_text[:start] == original[:start]
    assert new_text[end:] == original[end:]


def test_quoted_and_escaped_keys_compare_by_decoded_value(tmp_path):
    for text in ('server:\n  "port": 8090\n',
                 "server:\n  'port': 8090\n",
                 r'server: {port: 8090}',
                 'server:\n  "p\\u006frt": 8090\n'):
        new_text, _, _ = set_value_in_text(text, "server", "port", 1)
        # the key line keeps its own quoting; the decoded value is what changed
        assert yaml.safe_load(new_text) == {"server": {"port": 1}}


def test_explicit_key_form(tmp_path):
    text = "server:\n  ? \"port\"\n  : 8090\n"
    new_text, _, _ = set_value_in_text(text, "server", "port", 9000)
    assert new_text == 'server:\n  ? "port"\n  : 9000\n'


def test_flow_section_mapping_and_flow_value_quoting(tmp_path):
    new_text, rendered, _ = set_value_in_text(
        "server: {port: 8090, host: 127.0.0.1}\n", "server", "port", "a b")
    assert new_text == 'server: {port: "a b", host: 127.0.0.1}\n'
    assert rendered == '"a b"'


def test_section_below_column_zero_comment(tmp_path):
    text = (
        "# top comment\n"
        "#\n"
        "server:\n"
        "  port: 8090\n"
        "upload:\n"
        "  allow: [a]\n"
    )
    new_text, _, _ = set_value_in_text(text, "server", "port", 1)
    assert new_text.startswith("# top comment\n#\nserver:\n  port: 1\n")


# ---- refusals on the text --------------------------------------------------


def test_absent_section_refused():
    with pytest.raises(ValueError, match="server section not found"):
        set_value_in_text("a: 1\n", "server", "port", 3)


def test_absent_key_refused():
    with pytest.raises(ValueError, match="server.nope not found"):
        set_value_in_text("server:\n  port: 1\n", "server", "nope", 3)


def test_duplicate_section_refused_with_line():
    with pytest.raises(ValueError, match=r":1 duplicate server section"):
        set_value_in_text("server:\n  a: 1\nserver:\n  b: 2\n", "server", "a", 3)


def test_duplicate_key_refused_with_line():
    with pytest.raises(ValueError, match=r":2 duplicate server.port"):
        set_value_in_text("server:\n  port: 1\n  port: 2\n", "server", "port", 3)


def test_decoded_duplicate_keys_refused():
    with pytest.raises(ValueError, match="duplicate server.port"):
        set_value_in_text('server:\n  "port": 1\n  port: 2\n', "server", "port", 3)


def test_section_not_a_mapping_refused():
    with pytest.raises(ValueError, match="server must be a mapping"):
        set_value_in_text("server: 5\n", "server", "port", 3)


def test_block_mapping_target_refused():
    with pytest.raises(ValueError, match="holds a block mapping"):
        set_value_in_text("server:\n  x:\n    a: 1\n", "server", "x", 3)


def test_block_sequence_target_refused():
    with pytest.raises(ValueError, match="holds a block sequence"):
        set_value_in_text("server:\n  x:\n    - 1\n", "server", "x", 3)


def test_flow_mapping_target_replaced():
    new_text, _, _ = set_value_in_text("server: {x: {a: 1}}\n", "server", "x", "v")
    assert new_text == 'server: {x: "v"}\n'


@pytest.mark.parametrize("header", ["&s ", "!!map "])
def test_anchored_or_tagged_flow_section_quotes_flow_hostile_value(tmp_path, header):
    # `server: &s {...}` puts the section node's start mark on the anchor,
    # not the `{`: flow-ness must come from the node, and a value with a
    # comma must be quoted or the flow context eats it after the comma.
    p = _write(tmp_path, f'server: {header}{{transport: stdio, port: 8090, auth_token: "x"}}\n')
    rendered = write_config_value(str(p), "server", "auth_token", "s3cret,")
    assert rendered == '"s3cret,"'  # quoted for the flow context
    assert yaml.safe_load(p.read_text())["server"]["auth_token"] == "s3cret,"
    assert 'auth_token: "s3cret,"}' in p.read_text()


def test_alias_shared_target_refused():
    with pytest.raises(ValueError, match="shared by an anchor or alias"):
        set_value_in_text("server:\n  port: &p 1\n  host: *p\n", "server", "port", 3)


def test_anchored_target_without_alias_is_editable(tmp_path):
    text = "server:\n  port: &p 8090\n  other: 1\n"
    new_text, _, _ = set_value_in_text(text, "server", "port", 9000)
    assert new_text == "server:\n  port: 9000\n  other: 1\n"


def test_anchor_on_non_target_node_preserved():
    text = "server:\n  port: 8090\n  other: &x 5\n"
    new_text, _, _ = set_value_in_text(text, "server", "port", 9000)
    assert "other: &x 5" in new_text


def test_tagged_non_target_node_preserved():
    text = "server:\n  port: 8090\n  other: !!str 5\n"
    new_text, _, _ = set_value_in_text(text, "server", "port", 9000)
    assert "other: !!str 5" in new_text


def test_invalid_yaml_refused():
    with pytest.raises(ValueError, match="is not valid YAML"):
        set_value_in_text("server:\n  port: [1\n", "server", "port", 3)


def test_top_level_not_a_mapping_refused():
    with pytest.raises(ValueError, match="non-empty mapping"):
        set_value_in_text("- a\n- b\n", "server", "port", 3)


# ---- rendering -------------------------------------------------------------


def test_render_null_bool_int_float(tmp_path):
    assert set_value_in_text("a:\n  k: 1\n", "a", "k", None)[0] == "a:\n  k: null\n"
    assert set_value_in_text("a:\n  k: 1\n", "a", "k", True)[0] == "a:\n  k: true\n"
    assert set_value_in_text("a:\n  k: 1\n", "a", "k", False)[0] == "a:\n  k: false\n"
    assert set_value_in_text("a:\n  k: 1\n", "a", "k", 5)[0] == "a:\n  k: 5\n"
    assert set_value_in_text("a:\n  k: 1\n", "a", "k", 0.5)[0] == "a:\n  k: 0.5\n"


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
def test_render_non_finite_float_refused(bad):
    v = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf")}[bad]
    with pytest.raises(ValueError, match="finite"):
        set_value_in_text("a:\n  k: 1\n", "a", "k", v)


def test_render_string_bare_when_roundtrip_safe():
    for value in ("plain word", "127.0.0.1", "tok-123"):
        new_text, rendered, _ = set_value_in_text("a:\n  k: 1\n", "a", "k", value)
        assert f"k: {value}\n" in new_text
        assert rendered == value


def test_render_string_quoted_when_meaning_would_change():
    cases = {
        "8080": "bare would decode to an int",
        "yes": "YAML 1.1 boolean",
        "a: b": "bare would decode to a mapping",
        "# c": "bare would vanish into a comment",
        "null": "bare would decode to None",
    }
    for value, why in cases.items():
        new_text, rendered, _ = set_value_in_text("a:\n  k: 1\n", "a", "k", value)
        # quoted (single or double), and the round-trip must be lossless
        assert rendered[0] in "'\"", (why, value, rendered)
        assert yaml.safe_load(rendered) == value, (why, value, rendered)
        assert f"k: {rendered}\n" in new_text


def test_render_empty_string_is_double_quoted_not_null():
    new_text, rendered, _ = set_value_in_text("a:\n  k: 1\n", "a", "k", "")
    assert rendered == '""'
    assert new_text == 'a:\n  k: ""\n'


def test_render_exponent_float_reads_back_as_float():
    # PyYAML resolves a float only when it carries a decimal point;
    # "1e+16" without one reads back as a string
    for v in (1e16, 1e-7, -2.5e20):
        _new_text, rendered, _ = set_value_in_text("a:\n  k: 5\n", "a", "k", v)
        decoded = yaml.safe_load(rendered)
        assert isinstance(decoded, float), (v, rendered)
        assert decoded == v
    _new_text, rendered, _ = set_value_in_text("a:\n  k: 5\n", "a", "k", 0.1)
    assert rendered == "0.1"


@pytest.mark.parametrize("v", [1e16, 1e-7, 0.1])
def test_exponent_float_roundtrips_through_write(tmp_path, v):
    p = _write(tmp_path, "embedding:\n  cache_ttl_seconds: 3600\n")
    write_config_value(str(p), "embedding", "cache_ttl_seconds", v)
    decoded = yaml.safe_load(p.read_text())["embedding"]["cache_ttl_seconds"]
    assert isinstance(decoded, float)
    assert decoded == v


def test_render_newline_string_refused():
    with pytest.raises(ValueError, match="newline"):
        set_value_in_text("a:\n  k: 1\n", "a", "k", "a\nb")


@pytest.mark.parametrize("ch", ["\u2028", "\u2029", "\u0085"])
def test_render_unicode_line_break_string_refused(ch):
    # U+2028/U+2029 and U+0085 (NEL) are YAML line breaks: PyYAML would
    # split the plain scalar on them, so the value would land on two lines
    with pytest.raises(ValueError, match="newline"):
        set_value_in_text("a:\n  k: 1\n", "a", "k", "a" + ch + "b")


@pytest.mark.parametrize("value", [[1], {"a": 1}, b"bytes"])
def test_render_composite_values_refused(value):
    with pytest.raises(ValueError):
        set_value_in_text("a:\n  k: 1\n", "a", "k", value)


def test_null_target_gets_leading_space_never_colon_glue(tmp_path):
    new_text, _, (start, end) = set_value_in_text("a:\n  k:\nb: 1\n", "a", "k", "x")
    assert start == end  # the null value had an empty span
    assert new_text == "a:\n  k: x\nb: 1\n"


# ---- block scalars ----------------------------------------------------------


def test_block_scalar_replaced_as_one_unit(tmp_path):
    text = "server:\n  note: |\n    l1\n    l2\n  port: 1\n"
    new_text, _, (start, end) = set_value_in_text(text, "server", "note", "hello")
    assert new_text == "server:\n  note: hello\n  port: 1\n"
    assert text[start:end] == "|\n    l1\n    l2\n"  # header + body, incl. final newline


def test_block_scalar_header_comment_reemitted_before_terminator():
    text = "server:\n  note: | # keep\n    l1\n    l2\n  port: 1\n"
    new_text, _, _ = set_value_in_text(text, "server", "note", "hello")
    assert "note: hello # keep\n  port: 1\n" in new_text


@pytest.mark.parametrize("header", ["!!str |", "&n |", "!!str >-"])
def test_block_scalar_tagged_or_anchored_header_comment_kept(header):
    # A tag or anchor before the | / > header token must not hide the
    # header's comment: the style comes from the node, the comment is
    # found at the header token within the header line.
    text = f"server:\n  note: {header} # keep\n    l1\n    l2\n  port: 1\n"
    new_text, _, _ = set_value_in_text(text, "server", "note", "hello")
    assert "note: hello # keep\n  port: 1\n" in new_text


def test_block_scalar_tagged_header_comment_kept_in_file(tmp_path):
    p = _write(tmp_path, "server:\n  transport: stdio\n  note: !!str | # keep\n    l1\n")
    write_config_value(str(p), "server", "note", "hello")
    assert p.read_text() == "server:\n  transport: stdio\n  note: hello # keep\n"


def test_block_scalar_verbatim_tag_header_comment_kept(tmp_path):
    # A verbatim tag carries a '>' of its own: the header comment after the
    # real '>' style token must survive the replacement.
    p = _write(tmp_path,
               "embedding:\n  model: !<tag:yaml.org,2002:str> > # keep\n    a\n    b\n")
    write_config_value(str(p), "embedding", "model", "x")
    assert p.read_text() == "embedding:\n  model: x # keep\n"


def test_folded_block_scalar_with_chomp_indicator():
    text = "server:\n  note: >-\n    l1\n    l2\n  port: 1\n"
    new_text, _, _ = set_value_in_text(text, "server", "note", "hello")
    assert new_text == "server:\n  note: hello\n  port: 1\n"


def test_crlf_block_scalar_keeps_crlf():
    text = "server:\r\n  note: |\r\n    l1\r\n    l2\r\n  port: 1\r\n"
    new_text, _, _ = set_value_in_text(text, "server", "note", "hello")
    assert new_text == "server:\r\n  note: hello\r\n  port: 1\r\n"


# ---- byte preservation -------------------------------------------------------


def test_bom_preserved(tmp_path):
    p = tmp_path / "bom.yaml"
    p.write_bytes(b"\xef\xbb\xbfserver:\n  port: 8090\n")
    assert write_config_value(str(p), "server", "port", 9000) == "9000"
    out = p.read_bytes()
    assert out.startswith(b"\xef\xbb\xbf")
    assert out == b"\xef\xbb\xbfserver:\n  port: 9000\n"


def test_bom_less_file_stays_bom_less(tmp_path):
    p = tmp_path / "nb.yaml"
    p.write_bytes(b"server:\n  port: 8090\n")
    write_config_value(str(p), "server", "port", 9000)
    assert not p.read_bytes().startswith(b"\xef\xbb\xbf")


def test_cp1252_file_roundtrips_its_own_bytes(tmp_path):
    p = tmp_path / "cp.yaml"
    # 0xE9 decodes as cp1252 (é), not UTF-8
    p.write_bytes("server:\n  # note: caf\xe9\n  port: 8090\n".encode("cp1252"))
    write_config_value(str(p), "server", "port", 9000)
    assert p.read_bytes() == "server:\n  # note: caf\xe9\n  port: 9000\n".encode("cp1252")


def test_value_not_encodable_in_file_encoding_refused(tmp_path):
    p = tmp_path / "cp2.yaml"
    # the 0xE9 byte makes the file non-UTF-8 (so cp1252 is detected); the
    # value below is not in cp1252. transport stdio keeps the guards out.
    p.write_bytes("server:\n  transport: stdio\n  # caf\xe9\n  host: x\n".encode("cp1252"))
    before = p.read_bytes()
    # ☃ is not in cp1252: the write is refused, original byte-identical
    with pytest.raises(ValueError, match="cannot be encoded"):
        write_config_value(str(p), "server", "host", "h\u2603st")
    assert p.read_bytes() == before
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]


def test_final_newline_state_preserved(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090")  # no trailing newline
    write_config_value(str(p), "server", "port", 9000)
    assert p.read_text() == "server:\n  port: 9000"

    p2 = _write(tmp_path, "server:\n  port: 8090\n")
    write_config_value(str(p2), "server", "port", 9000)
    assert p2.read_text() == "server:\n  port: 9000\n"


def test_trailing_comment_on_edited_line_preserved(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090 # main port\n")
    write_config_value(str(p), "server", "port", 9000)
    assert p.read_text() == "server:\n  port: 9000 # main port\n"


# ---- the auth_token sample line (the one insertion path) --------------------


def test_sample_line_uncommented_in_place(tmp_path):
    p = _write(tmp_path, TEMPLATE)
    rendered = write_config_value(str(p), "server", "auth_token", "s3cret")
    assert rendered == "s3cret"
    lines = p.read_text().splitlines()
    assert lines[5] == "  auth_token: s3cret  # Optional: set to require Bearer token auth on HTTP"
    # nothing appended: same number of lines, later lines untouched
    assert len(lines) == len(TEMPLATE.splitlines())
    assert lines[6] == "  # allowed_hosts:                   # Optional: extra exact Host header values the"
    assert lines[-2] == "upload:"
    assert lines[-1] == '  allow: ["epm-docs"]'


def test_sample_line_quoted_placeholder_form(tmp_path):
    p = _write(tmp_path,
               "server:\n  port: 8090\n"
               '  # auth_token: "your-secret-token"  # Required if host is not 127.0.0.1\n')
    write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_text() == (
        "server:\n  port: 8090\n"
        "  auth_token: tok  # Required if host is not 127.0.0.1\n")


def test_sample_line_crlf_terminator_not_doubled(tmp_path):
    # CRLF file: the terminator is stripped before matching and re-emitted
    # exactly once - with a trailing comment the old code kept its own \r
    # in the comment and the re-emitted ending added another (\r\r\n)
    p = _write(tmp_path,
               "server:\r\n  port: 8090\r\n"
               '  # auth_token: "your-secret-token"  # Required if host is not 127.0.0.1\r\n')
    write_config_value(str(p), "server", "auth_token", "tok")
    # bytes: read_text() would translate the CRLF endings on the way in
    assert p.read_bytes() == (
        b"server:\r\n  port: 8090\r\n"
        b"  auth_token: tok  # Required if host is not 127.0.0.1\r\n")


def test_sample_line_hash_at_tail_zero_is_not_a_comment(tmp_path):
    # `# auth_token:#note`: the # at tail position 0 follows a colon, not
    # whitespace, so it is part of the placeholder and is replaced, not
    # glued behind the new value
    p = _write(tmp_path, "server:\n  port: 8090\n  # auth_token:#note\n")
    write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_text() == "server:\n  port: 8090\n  auth_token: tok\n"


def test_sample_line_hash_after_space_is_still_a_comment(tmp_path):
    # `# auth_token: #note`: the # follows whitespace, so it is the
    # trailing comment and is kept
    p = _write(tmp_path, "server:\n  port: 8090\n  # auth_token: #note\n")
    write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_text() == "server:\n  port: 8090\n  auth_token: tok #note\n"


def test_sample_line_missing_is_a_refusal(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="server.auth_token not found"):
        write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_bytes() == before


def test_sample_line_outside_section_not_used(tmp_path):
    # A commented auth_token line that belongs to a DIFFERENT section must
    # not be rewritten.
    p = _write(tmp_path,
               "server:\n  port: 8090\n"
               "upload:\n  # auth_token: <your-secret-token>  # not server's\n")
    with pytest.raises(ValueError, match="server.auth_token not found"):
        write_config_value(str(p), "server", "auth_token", "tok")
    assert "# auth_token" in p.read_text()


def test_sample_line_inside_nested_mapping_not_uncommented(tmp_path):
    # The comment sits inside the nested mapping's span: uncommenting it
    # would add a key to the nested mapping, not to the section, so it is
    # not a sample line
    p = _write(tmp_path,
               "server:\n  x:\n    y: 1\n    # auth_token: fake\n  port: 1\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="server.auth_token not found"):
        write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_bytes() == before


def test_sample_line_inside_block_scalar_not_uncommented(tmp_path):
    # A block scalar's body lines are inside the scalar node's span: a
    # comment in the body is data, not a sample line
    p = _write(tmp_path,
               "server:\n  note: |\n    # auth_token: fake\n  port: 1\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="server.auth_token not found"):
        write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_bytes() == before


@pytest.mark.parametrize("body", [
    ("server:\n  transport: both\n  allowed_hosts:\n    - localhost\n"
     "  # auth_token: tok  # note\n"),
    ("server:\n  transport: both\n  cors:\n    x: 1\n"
     "  # auth_token: tok  # note\n"),
    ("server:\n  transport: both\n  note: |\n    hi\n"
     "  # auth_token: tok  # note\n"),
], ids=["block-list", "nested-mapping", "block-scalar"])
def test_sample_line_after_block_child_is_uncommented_in_place(tmp_path, body):
    # A block collection or block scalar points its end mark at the next
    # token (or EOF), past the trailing comment. That comment is at the
    # section's child indentation, not inside the child, so it is the
    # sample line: uncomment it in place, keep the trailing comment, and
    # leave the child block untouched.
    p = _write(tmp_path, body)
    write_config_value(str(p), "server", "auth_token", "tok")
    assert p.read_text() == body.replace(
        "  # auth_token: tok  # note\n", "  auth_token: tok  # note\n")


def test_sample_line_in_flow_section_quotes_the_value(tmp_path):
    # The sample branch must pass the section's flow-ness: a value with a
    # comma or brace rendered bare would be eaten by the flow context. The
    # write is then refused (a block key cannot follow a flow value here),
    # but the text layer must already quote it, never emit it bare.
    text = "server:\n  {transport: stdio, port: 8090}\n  # auth_token: tok\n"
    new_text, rendered, _ = set_value_in_text(
        text, "server", "auth_token", "a,b")
    assert rendered == '"a,b"'
    assert 'auth_token: "a,b"' in new_text
    p = _write(tmp_path, text)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        write_config_value(str(p), "server", "auth_token", "a,b")
    assert p.read_bytes() == before


def test_empty_auth_token_is_a_refusal_byte_identical(tmp_path):
    p = _write(tmp_path, TEMPLATE)
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "auth_token", "")
    msg = str(ei.value)
    assert msg.count("\n") == 0  # one Error line
    assert p.read_bytes() == before  # byte-identical


def test_auth_token_message_never_carries_the_value(tmp_path):
    secret = "s3cr3t-value-with-marker"
    p = _write(tmp_path, TEMPLATE)
    # a newline in the token is a render refusal: the message must not
    # carry the value
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "auth_token", secret + "\n" + secret)
    assert secret not in str(ei.value)


def test_parse_refusal_never_carries_file_text(tmp_path):
    # The file is invalid YAML (an unterminated quoted scalar) and the
    # broken fragment holds a token. For every target the refusal names a
    # line but carries neither the token nor a parser snippet - in neither
    # the message nor its cause - and stays one line.
    token = "s3cr3t-marker"
    p = _write(tmp_path, f'server:\n  auth_token: "{token}\n  port: 8090\n')
    for section, key in (("server", "port"), ("server", "auth_token")):
        with pytest.raises(ValueError, match=r":\d+ is not valid YAML") as ei:
            write_config_value(str(p), section, key, 9000)
        exc = ei.value
        assert token not in str(exc)
        assert "\n" not in str(exc)
        assert exc.__cause__ is None or token not in str(exc.__cause__)


def test_set_value_in_text_parse_refusal_carries_no_snippet():
    token = "s3cr3t-marker"
    text = f'server:\n  auth_token: "{token}\n  port: 8090\n'
    with pytest.raises(ValueError, match=r":\d+ is not valid YAML") as ei:
        set_value_in_text(text, "server", "port", 9000)
    exc = ei.value
    assert token not in str(exc)
    assert exc.__cause__ is None or token not in str(exc.__cause__)


# ---- the pre-write proof -----------------------------------------------------


def test_corrupted_render_refused_by_value_gate(tmp_path, monkeypatch):
    # A render that drops the flow quoting writes `auth_token: s3cret,}`,
    # which decodes to "s3cret": every composed-tree gate reads it fine, so
    # the refusal must come from the decode-equality gate, not the render.
    import guaipeca.config_editor as ce
    monkeypatch.setattr(
        ce, "_render_for_file", lambda value, *, in_flow=False: str(value))
    p = _write(tmp_path,
               'server: &s {transport: stdio, port: 8090, auth_token: "x"}\n')
    before = p.read_bytes()
    with pytest.raises(ValueError, match="does not decode to the requested value") as ei:
        write_config_value(str(p), "server", "auth_token", "s3cret,")
    assert str(ei.value).count("\n") == 0
    assert p.read_bytes() == before


def test_value_gate_is_type_aware(tmp_path, monkeypatch):
    # int is not float: a render that changes the decoded type is refused
    # even though every composed-tree gate reads the number fine.
    import guaipeca.config_editor as ce
    monkeypatch.setattr(ce, "_render_for_file",
                        lambda value, *, in_flow=False: "9000.0")
    p = _write(tmp_path, "server:\n  transport: stdio\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="does not decode to the requested value"):
        write_config_value(str(p), "server", "port", 9000)
    assert p.read_bytes() == before


def test_structural_gate_refuses_a_staged_sibling_leaf_change(tmp_path):
    # Direct control for the gate the reviewer asked about: a staged text
    # that changes a sibling leaf (server.host) while editing server.port
    # must be refused before any write. Bypass _prove_section and this
    # goes red: the value and strict-load gates both accept the tampered
    # file, so only the structural comparison stands in the way.
    from guaipeca.config_editor import _prove_result
    original = "server:\n  transport: stdio\n  port: 8090\n  host: 127.0.0.1\n"
    tampered = "server:\n  transport: stdio\n  port: 8090\n  host: 10.0.0.1\n"
    staged = tmp_path / "staged.yaml"
    staged.write_text(tampered, encoding="utf-8")
    with pytest.raises(
            ValueError,
            match=r"would change server\.host outside server\.port"):
        _prove_result(original, tampered, "server", "port", 8090,
                      str(staged), "<file>")


def test_strict_load_gate_catches_loader_crashes_as_one_line(tmp_path):
    # Value shapes the loader cannot walk used to escape as tracebacks.
    # Each is now one fixed line: neither the exception kind nor its message
    # is echoed, because both can carry a file value (a token).
    cases = [
        ("server:\n  transport: stdio\ncorpora: [oops]\n", "AttributeError"),
        ("server:\n  transport: stdio\nembedding: 5\n", "TypeError"),
        ("server:\n  transport: stdio\ncorpora:\n  - path: /x\n", "KeyError"),
    ]
    for body, kind in cases:
        p = _write(tmp_path, body)
        before = p.read_bytes()
        with pytest.raises(ValueError) as ei:
            write_config_value(str(p), "server", "transport", "stdio")
        msg = str(ei.value)
        assert msg.count("\n") == 0, (body, msg)
        assert "Traceback" not in msg
        assert "the edited config could not be loaded" in msg
        assert kind not in msg
        assert ei.value.__cause__ is None
        assert p.read_bytes() == before


def test_recursive_alias_on_insertion_path_terminates_and_frees_lock(tmp_path):
    # The auth_token sample path walks the composed graph without the
    # recursion limit that saved _count_identities: a self-referential
    # alias used to spin forever with the config lock held. It must end in
    # the normal one-line refusal, and the lock must be free afterwards.
    p = _write(tmp_path, "server:\n  transport: stdio\n  x: &a [*a]\n  # auth_token: tok\n")
    before = p.read_bytes()
    started = time.monotonic()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "auth_token", "tok")
    elapsed = time.monotonic() - started
    msg = str(ei.value)
    assert elapsed < 5.0
    assert msg.count("\n") == 0
    assert "recursive structure" in msg
    assert p.read_bytes() == before
    # same directory, so this takes the same lock: it can only run if the
    # refused edit released it.
    p2 = _write(tmp_path, "server:\n  transport: stdio\n  port: 8090\n", name="ok.yaml")
    assert write_config_value(str(p2), "server", "port", 9000) == "9000"


def test_recursive_alias_is_a_plain_refusal(tmp_path):
    # x: &a [*a] composes into a cycle in the node graph; walking it
    # (_count_identities) never ends: a one-line refusal, no traceback
    p = _write(tmp_path, "server:\n  transport: stdio\n  x: &a [*a]\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "port", 9000)
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert "recursive structure" in msg
    assert p.read_bytes() == before


def test_deeply_nested_file_is_a_plain_refusal(tmp_path):
    p = _write(tmp_path, "a: " + "[" * 3000 + "]" * 3000 + "\n")
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "a", "k", 1)
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert "too deeply nested" in msg
    assert p.read_bytes() == before


def test_proof_rejects_file_that_will_not_strict_load(tmp_path):
    # an invalid pre-existing port: the staged result still fails the strict
    # load, so no unrelated edit may go through. The refusal is fixed text,
    # never the loader's own message (which names the value).
    p = _write(tmp_path, "server:\n  transport: stdio\n  port: notanumber\n")
    before = p.read_bytes()
    with pytest.raises(
            ValueError,
            match="the edited config would not load with the current checks"):
        write_config_value(str(p), "server", "transport", "stdio")
    assert p.read_bytes() == before


def test_strict_load_refusal_never_carries_a_file_value(tmp_path):
    # A token lives in the file under an alias; editing an unrelated key
    # makes the loader reject the aliased upload.allow. The loader's own
    # message embeds the value ("got: '...'"), so the editor must not carry
    # it: not in the text, the cause, or the formatted traceback.
    token = "OLD-SECRET-MARKER"
    p = _write(tmp_path, (
        "server:\n"
        "  transport: stdio\n"
        "  port: 8090\n"
        f'  auth_token: &t "{token}"\n'
        "upload:\n"
        "  allow: *t\n"
    ))
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "port", 9000)
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert "would not load with the current checks" in msg
    assert token not in msg
    assert ei.value.__cause__ is None
    assert token not in "".join(traceback.format_exception(ei.value))
    assert p.read_bytes() == before


@pytest.mark.parametrize("body", [
    ("server:\n  transport: http\n  host: 127.0.0.1\n  port: 8090\n"
     '  allowed_hosts: ["https://OLD-SECRET-MARKER"]\n'),
    ("server:\n  transport: http\n  host: 127.0.0.1\n  port: 8090\n"
     '  allowed_origins: ["http://OLD-SECRET-MARKER/*"]\n'),
])
def test_serve_guard_refusal_never_carries_a_file_value(tmp_path, body):
    # The origin/host guards name the offending entry in their own message.
    # The editor's refusal is fixed text, so a token in an allowlist entry
    # cannot leak through an unrelated edit.
    p = _write(tmp_path, body)
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "port", 9091)
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert "OLD-SECRET-MARKER" not in msg
    assert ei.value.__cause__ is None
    assert "OLD-SECRET-MARKER" not in "".join(traceback.format_exception(ei.value))
    assert p.read_bytes() == before


def test_proof_env_token_does_not_mask_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GUAIPECA_AUTH_TOKEN", "env-token")
    p = _write(tmp_path, "server:\n  transport: http\n  host: 0.0.0.0\n  port: 9090\n")
    before = p.read_bytes()
    # the file as written has no token: the env var must not satisfy the guard
    with pytest.raises(ValueError, match="refusing to serve an unauthenticated public bind"):
        write_config_value(str(p), "server", "port", 9091)
    assert p.read_bytes() == before


def test_proof_guard_refuses_public_bind_without_token(tmp_path):
    p = _write(tmp_path, "server:\n  transport: http\n  host: 0.0.0.0\n  port: 9090\n")
    with pytest.raises(ValueError, match="refusing to serve an unauthenticated public bind"):
        write_config_value(str(p), "server", "port", 9091)


def test_proof_guard_refuses_wildcard_origin(tmp_path):
    p = _write(tmp_path,
               "server:\n  transport: http\n  host: 127.0.0.1\n  port: 9090\n"
               "  allowed_origins: [\"http://x/*\"]\n")
    with pytest.raises(ValueError, match=r"\*"):
        write_config_value(str(p), "server", "port", 9091)


def test_proof_guard_refuses_host_with_scheme(tmp_path):
    p = _write(tmp_path,
               "server:\n  transport: http\n  host: 127.0.0.1\n  port: 9090\n"
               "  allowed_hosts: [\"https://x\"]\n")
    with pytest.raises(ValueError, match="scheme"):
        write_config_value(str(p), "server", "port", 9091)


def test_proof_guard_passes_with_token_on_public_bind(tmp_path):
    # The guard must run on a genuinely public bind. The earlier version of
    # this test appended a second host line under the original one, so the
    # duplicate decoded to 127.0.0.1 and the guard never saw 0.0.0.0: the
    # no-token refusal below proves the guard is live, and the two writes
    # after it pass only because the staged file carries the token.
    p = _write(tmp_path,
               "server:\n  transport: http\n  host: 0.0.0.0\n  port: 8090\n"
               "  # auth_token: <your-secret-token>\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="refusing to serve an unauthenticated public bind"):
        write_config_value(str(p), "server", "port", 9091)
    assert p.read_bytes() == before
    assert write_config_value(str(p), "server", "auth_token", "tok123") == "tok123"
    assert write_config_value(str(p), "server", "port", 9091) == "9091"


def test_proof_shape_host_must_be_string(tmp_path):
    p = _write(tmp_path, "server:\n  transport: stdio\n  host: [\"0.0.0.0\"]\n")
    with pytest.raises(ValueError, match="server.host must be a string"):
        write_config_value(str(p), "server", "transport", "stdio")


def test_proof_shape_cache_dir_must_be_string(tmp_path):
    # the defect is on a key the edit does NOT touch: the staged result must
    # still be refused
    p = _write(tmp_path, "embedding:\n  cache_dir: 5\n  model: x\n")
    with pytest.raises(ValueError, match="embedding.cache_dir must be a string"):
        write_config_value(str(p), "embedding", "model", "y")


def test_proof_shape_data_dir_must_be_string(tmp_path):
    p = _write(tmp_path, "indexing:\n  data_dir: {a: 1}\n  max_file_size: 1\n")
    with pytest.raises(ValueError, match="indexing.data_dir must be a string"):
        write_config_value(str(p), "indexing", "max_file_size", 2)


def test_proof_shape_allowed_extensions_must_be_sequence_of_strings(tmp_path):
    p = _write(tmp_path, "upload:\n  allowed_extensions: pdf\n  auto_index: true\n")
    with pytest.raises(ValueError, match="upload.allowed_extensions must be a sequence of strings"):
        write_config_value(str(p), "upload", "auto_index", False)
    p2 = _write(tmp_path, "upload:\n  allowed_extensions: [\".md\", 1]\n  auto_index: true\n")
    with pytest.raises(ValueError, match="upload.allowed_extensions must be a sequence of strings"):
        write_config_value(str(p2), "upload", "auto_index", False)


# ---- atomic write, lock, dry-run ---------------------------------------------


def test_write_preserves_file_mode(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    os.chmod(p, 0o640)
    write_config_value(str(p), "server", "port", 9000)
    assert (os.stat(p).st_mode & 0o777) == 0o640


def test_no_temp_left_on_success_or_refusal(tmp_path):
    p = _write(tmp_path, TEMPLATE)
    write_config_value(str(p), "server", "port", 9000)
    bad = [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]
    assert bad == []
    p2 = _write(tmp_path, "server:\n  port: 8090\n", name="d.yaml")
    with pytest.raises(ValueError):
        write_config_value(str(p2), "nope", "port", 1)
    bad = [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]
    assert bad == []


def test_lock_file_created_in_target_dir(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    write_config_value(str(p), "server", "port", 9000)
    assert (tmp_path / ".guaipeca-config.lock").exists()


@pytest.mark.skipif(
    getattr(os, "geteuid", None) is not None and os.geteuid() == 0,
    reason="root ignores directory permissions, so the refusal cannot be provoked")
def test_read_only_dir_is_one_clean_line(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    p = ro / "c.yaml"
    p.write_text("server:\n  port: 8090\n", encoding="utf-8")
    before = p.read_bytes()
    os.chmod(ro, 0o555)
    try:
        with pytest.raises(ValueError) as ei:
            write_config_value(str(p), "server", "port", 9000)
        msg = str(ei.value)
        assert msg.count("\n") == 0
        assert str(p) in msg
    finally:
        os.chmod(ro, 0o755)
    assert p.read_bytes() == before


def test_planted_symlink_lock_is_refused(tmp_path):
    # O_NOFOLLOW on the lock open: a symlink planted where the lock file
    # belongs is refused with one clean line, not followed to its target
    p = _write(tmp_path, "server:\n  port: 8090\n")
    victim = tmp_path / "victim.yaml"
    victim.write_text("untouched\n", encoding="utf-8")
    os.symlink(victim, tmp_path / ".guaipeca-config.lock")
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "port", 9000)
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert str(p) in msg
    assert p.read_bytes() == before
    assert victim.read_text() == "untouched\n"  # the link target was never opened


def test_fifo_target_is_refused(tmp_path):
    # A FIFO is not a regular file: refusing it keeps the lock-and-read path
    # from blocking on an open that never returns
    p = tmp_path / "c.yaml"
    os.mkfifo(p)
    with pytest.raises(ValueError, match="not a regular file"):
        write_config_value(str(p), "server", "port", 9000)
    with pytest.raises(ValueError, match="not a regular file"):
        write_config_value(str(p), "server", "port", 9000, dry_run=True)


def test_symlinked_path_edits_the_real_file(tmp_path):
    real = tmp_path / "real.yaml"
    real.write_text("server:\n  port: 8090\n", encoding="utf-8")
    link = tmp_path / "link.yaml"
    os.symlink(real, link)
    write_config_value(str(link), "server", "port", 9000)
    assert real.read_text() == "server:\n  port: 9000\n"


def test_dry_run_returns_diff_and_writes_nothing(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert p.read_bytes() == before
    assert "-  port: 8090" in diff
    assert "+  port: 9000" in diff
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]


def test_dry_run_diff_separates_lines_without_final_newline(tmp_path):
    # A file with no final newline used to glue the last "-" and "+" lines:
    # "-  port: 8090+  port: 9000". Each diff line must end on its own.
    p = _write(tmp_path, "server:\n  port: 8090")
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "-  port: 8090\n" in diff
    assert "+  port: 9000\n" in diff
    assert "8090+  port" not in diff
    assert diff.endswith("\n")


def test_dry_run_leaves_no_lock_file(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert not (tmp_path / ".guaipeca-config.lock").exists()
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]


def test_dry_run_succeeds_in_read_only_dir(tmp_path):
    # dry-run takes no lock and stages outside the target dir, so a
    # read-only directory is not a refusal: the diff still comes back
    ro = tmp_path / "ro"
    ro.mkdir()
    p = ro / "c.yaml"
    p.write_text("server:\n  port: 8090\n", encoding="utf-8")
    before = p.read_bytes()
    os.chmod(ro, 0o555)
    try:
        diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    finally:
        os.chmod(ro, 0o755)
    assert p.read_bytes() == before
    assert "-  port: 8090" in diff
    assert "+  port: 9000" in diff
    assert not (ro / ".guaipeca-config.lock").exists()
    assert not [f for f in os.listdir(ro) if f.startswith(".guaipeca-set-")]


def test_dry_run_masks_token_in_block_context(tmp_path):
    # P0: a dry-run of a NON-token key must not print the live auth_token
    # that appears as diff context. The edit stays visible, the file is
    # untouched, and the token value is masked in the diff text only.
    p = _write(
        tmp_path,
        "server:\n  transport: stdio\n  auth_token: MARKER-BLOCK\n  port: 8090\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "MARKER-BLOCK" not in diff
    assert "(hidden)" in diff
    assert "-  port: 8090" in diff
    assert "+  port: 9000" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_in_flow_mapping(tmp_path):
    # P0, flow shape: the token sits inside a flow mapping that the diff
    # rewrites as a whole line, so both the "-" and "+" lines carry it.
    p = _write(
        tmp_path,
        "server: {host: 127.0.0.1, auth_token: MARKER-FLOW, port: 8080}\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9999, dry_run=True)
    assert "MARKER-FLOW" not in diff
    assert "(hidden)" in diff
    assert "9999" in diff
    assert p.read_bytes() == before


@pytest.mark.parametrize(
    "text",
    [
        "server:\n  port: 8090\n  auth_token: FIRST-SECRET\n  auth_token: SECOND-SECRET\n",
        "server: {port: 8090, auth_token: FIRST-SECRET, auth_token: SECOND-SECRET}\n",
    ],
)
def test_dry_run_masks_duplicate_tokens(tmp_path, text):
    # PyYAML composes both keys and loads last-wins; every value must be
    # masked, not just the first one _field_node would return.
    p = _write(tmp_path, text)
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "FIRST-SECRET" not in diff
    assert "SECOND-SECRET" not in diff
    # A flow diff repeats both masks on the - and + lines, so count at least.
    assert diff.count("(hidden)") >= 2
    assert "9000" in diff
    assert p.read_bytes() == before


def test_dry_run_refusals_leave_no_temp(tmp_path):
    p = _write(tmp_path, "server:\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(ValueError):
        write_config_value(str(p), "server", "nope", 1, dry_run=True)
    assert p.read_bytes() == before
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]


def test_written_file_strict_loads_and_carries_value(tmp_path):
    p = _write(tmp_path, TEMPLATE)
    write_config_value(str(p), "server", "port", 9091)
    cfg = GuaipecaConfig.from_yaml(str(p), apply_env_token=False)
    assert cfg.server.port == 9091
    assert cfg.server.auth_token is None  # the sample line is still commented


def test_set_null_writes_null(tmp_path):
    # a key the loader accepts as null (auth_token): absent/null disables
    # auth, so this edit must go through and write a literal null
    p = _write(tmp_path, "server:\n  transport: stdio\n  auth_token: tok\n")
    assert write_config_value(str(p), "server", "auth_token", None) == "null"
    assert p.read_text() == "server:\n  transport: stdio\n  auth_token: null\n"
    cfg = GuaipecaConfig.from_yaml(str(p), apply_env_token=False)
    assert cfg.server.auth_token is None


def test_set_null_refused_where_loader_forbids_it(tmp_path):
    # the proof's strict load catches a null the loader would reject:
    # port has no null form, so the write is refused, not weakened. The
    # refusal is the editor's fixed text, never the loader's message.
    p = _write(tmp_path, "server:\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(
            ValueError,
            match="the edited config would not load with the current checks"):
        write_config_value(str(p), "server", "port", None)
    assert p.read_bytes() == before


def test_non_token_key_accepts_empty_string(tmp_path):
    # stdio: an empty host would trip the bind guard on the default
    # "both" transport, which this test is not about
    p = _write(tmp_path, "server:\n  transport: stdio\n  host: x\n")
    write_config_value(str(p), "server", "host", "")
    assert p.read_text() == 'server:\n  transport: stdio\n  host: ""\n'


# ---- read_config_for_edit -----------------------------------------------------


def test_read_config_for_edit_encodings(tmp_path):
    p = tmp_path / "e.yaml"
    p.write_bytes(b"\xef\xbb\xbfserver:\n  port: 1\n")
    assert read_config_for_edit(str(p)) == ("server:\n  port: 1\n", "utf-8-sig")
    p2 = tmp_path / "e2.yaml"
    p2.write_bytes(b"server:\n  port: 1\n")
    assert read_config_for_edit(str(p2)) == ("server:\n  port: 1\n", "utf-8")
    p3 = tmp_path / "e3.yaml"
    p3.write_bytes("server:\n  # caf\xe9\n".encode("cp1252"))
    text, enc = read_config_for_edit(str(p3))
    assert enc == "cp1252" and "café" in text


def test_read_config_for_edit_refusals(tmp_path):
    p = _write(tmp_path, "server: [1\n")
    with pytest.raises(ValueError, match="not valid YAML"):
        read_config_for_edit(str(p))
    p2 = _write(tmp_path, "")
    with pytest.raises(ValueError, match="Empty config file"):
        read_config_for_edit(str(p2))
    p3 = _write(tmp_path, "- a\n")
    with pytest.raises(ValueError, match="mapping of sections"):
        read_config_for_edit(str(p3))
    with pytest.raises(ValueError, match="Cannot read config file"):
        read_config_for_edit(str(tmp_path / "missing.yaml"))


@pytest.mark.parametrize(
    "body",
    [
        'server:\n  auth_token: !!int "OLD-SECRET-MARKER"\n  port: 8090\n',
        "server:\n  auth_token: !!timestamp 2020-13-45\n  port: 8090\n",
    ],
)
def test_unreadable_scalar_is_a_value_free_refusal(tmp_path, body):
    # A scalar constructor raises before safe_load returns, and the raw
    # message quotes the file value (an aliased token is the leak). The
    # refusal must be one plain ValueError, anchored to the path, carrying
    # neither the value nor a chained cause, and the file stays untouched.
    p = _write(tmp_path, body)
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        read_config_for_edit(str(p))
    exc = ei.value
    assert type(exc) is ValueError
    assert str(exc) == f"{p}:1 cannot read the config values"
    assert "OLD-SECRET-MARKER" not in str(exc)
    assert "\n" not in str(exc)
    assert exc.__cause__ is None
    assert p.read_bytes() == before


def test_bom_with_non_utf8_body_is_a_path_anchored_refusal(tmp_path):
    # A BOM promises UTF-8; a cp1252 body behind it used to escape as a raw
    # UnicodeDecodeError with no path. It must be a plain ValueError that
    # names the file on one line. UnicodeDecodeError subclasses ValueError,
    # so assert the exact type, not just that ValueError was raised.
    p = tmp_path / "bad.yaml"
    p.write_bytes(b"\xef\xbb\xbfserver:\n  host: caf\xe9\n")
    with pytest.raises(ValueError) as ei:
        read_config_for_edit(str(p))
    assert type(ei.value) is ValueError
    msg = str(ei.value)
    assert str(p) in msg
    assert "Cannot decode config file" in msg
    assert msg.count("\n") == 0


# ---- review-146 regressions: encoding-regime flip -------------------------------


def test_encoding_regime_flip_is_refused(tmp_path):
    # P1 (review-146 C3): the file is not valid UTF-8 (the edited value
    # carries a lone 0xE9), so the loader reads it as cp1252 and the
    # untouched corpus path bytes C3 A9 decode as 'caf\u00c3\u00a9'. Editing
    # the value away makes the payload valid UTF-8: the loader would
    # re-detect and silently re-decode that untouched leaf as 'caf\u00e9'.
    # No leaf outside the target may differ, so the write is refused - one
    # line, original byte-identical, no temp behind.
    p = tmp_path / "enc.yaml"
    p.write_bytes(
        b"corpora:\n  - name: docs\n    path: /tmp/caf\xc3\xa9\n"
        b"server:\n  transport: stdio\n  host: caf\xe9\n  port: 8090\n"
    )
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "host", "localhost")
    msg = str(ei.value)
    assert msg.count("\n") == 0
    assert "Traceback" not in msg
    assert p.read_bytes() == before
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".guaipeca-set-")]


def test_cp1252_edit_that_keeps_the_regime_still_writes(tmp_path):
    # Control for the refusal above: the invalid-UTF-8 byte stays in the
    # file (a comment), so the loader still reads cp1252 after the edit and
    # no untouched leaf changes its decoding - the write must go through.
    p = tmp_path / "cp.yaml"
    p.write_bytes(
        b"corpora:\n  - name: docs\n    path: /tmp/caf\xc3\xa9\n"
        b"server:\n  transport: stdio\n  # note: caf\xe9\n  host: x\n  port: 8090\n"
    )
    write_config_value(str(p), "server", "host", "localhost")
    out = p.read_bytes()
    assert b"host: localhost" in out
    assert b"path: /tmp/caf\xc3\xa9" in out  # the loader still reads it cp1252
    assert b"caf\xe9" in out


# ---- review-146 regressions: shape gate reads the live section -----------------


def test_shape_gate_reads_the_live_duplicate_section(tmp_path):
    # P1 (review-146 C4/S1): duplicate top-level server: sections - the
    # loader keeps the LAST one, the shape gate read the FIRST. The dead
    # section's good host passed the edit while the live block-scalar host
    # ('127.0.0.1\n') reached serve and tripped getaddrinfo. The identical
    # shape as the only section is refused; the duplicate must be too.
    p = _write(
        tmp_path,
        "server:\n  host: 127.0.0.1\n  port: 8080\n"
        "embedding:\n  model: new-model\n"
        "server:\n  host: |\n    127.0.0.1\n  port: 8090\n",
    )
    before = p.read_bytes()
    with pytest.raises(
            ValueError,
            match=r"server\.host must be a string, got a block scalar"):
        write_config_value(str(p), "embedding", "model", "other-model")
    assert p.read_bytes() == before


def test_shape_gate_refuses_list_live_host_without_traceback(tmp_path):
    # P1 (review-146 C4/tb2): the live section's host is a sequence and the
    # transport opens a socket. The serve guard's (host or "").strip() used
    # to raise an uncaught AttributeError traceback before the shape gate
    # (which read the dead, host-less first section) ever saw the value:
    # one Error line, no traceback.
    p = _write(
        tmp_path,
        "server:\n  port: 8090\n"
        "embedding:\n  model: old-model\n"
        "server:\n  host: [\"0.0.0.0\"]\n  transport: http\n  port: 8090\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "embedding", "model", "other-model")
    msg = str(ei.value)
    assert "server.host must be a string" in msg
    assert msg.count("\n") == 0
    assert "Traceback" not in msg and "AttributeError" not in msg
    assert p.read_bytes() == before


def test_shape_gate_attributes_diagnostic_to_the_live_section(tmp_path):
    # P1 (review-146 C4): first section host a string, live section host an
    # int. The refusal is one line anchored at the LIVE section's host line
    # (7), not the dead section's (2): a diagnostic that points at a section
    # serve never reads sends the user to fix the wrong line.
    p = _write(
        tmp_path,
        "server:\n  host: 127.0.0.1\n  port: 8080\n"
        "embedding:\n  model: old-model\n"
        "server:\n  host: 123\n  port: 8090\n",
    )
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "embedding", "model", "other-model")
    msg = str(ei.value)
    assert "server.host must be a string" in msg
    assert f"{p}:7 " in msg


def test_shape_gate_refuses_duplicate_field_key_live_block_scalar(tmp_path):
    # P1 (review-146 v26, shape-gate-decoded-blind a): duplicate host key
    # inside ONE section - the loader keeps the LAST pair (the live block
    # scalar, decoding to '127.0.0.1\n') and _field_node read the first.
    # The dead plain line passed the node check while the decoded live
    # host reached getaddrinfo. The refusal must name the block scalar at
    # the LIVE line (4), not certify the dead pair.
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  host: |\n"
        "    127.0.0.1\n"
        "  port: 8090\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError) as ei:
        write_config_value(str(p), "server", "port", 9000)
    msg = str(ei.value)
    assert "server.host must be a string, got a block scalar" in msg
    assert f"{p}:4 " in msg
    assert p.read_bytes() == before


def test_shape_gate_mirror_accepts_serveable_file_behind_dead_duplicate(tmp_path):
    # P1 (shape-gate-decoded-blind a, mirror): the reverse order - a dead
    # block-scalar host followed by the live plain host. The first-wins
    # read false-refused this serveable file at the dead line (3); the
    # loader keeps the live plain host, so the edit must go through.
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  host: |\n"
        "    127.0.0.1\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n",
    )
    assert write_config_value(str(p), "server", "port", 9000) == "9000"


def test_shape_gate_refuses_merged_block_scalar_host(tmp_path):
    # P1 (shape-gate-decoded-blind b): the host arrives through a << merge
    # as a block scalar. The merge branch checked only isinstance(val,
    # str); '127.0.0.1\n' decodes to a str and the gate certified it.
    p = _write(
        tmp_path,
        "h: &h\n"
        "  host: |\n"
        "    127.0.0.1\n"
        "server:\n"
        # Transport moved from stdio to both (review-146 r3 P1,
        # host-gate-scope): the refusal is the content gate on the decoded
        # host, and stdio never binds, so the gate is transport-conditional.
        "  transport: both\n"
        "  <<: *h\n"
        "  port: 8090\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError, match="serve unable to start"):
        write_config_value(str(p), "server", "port", 9000)
    assert p.read_bytes() == before


@pytest.mark.parametrize("host", ['"127.0.0.1\\n"', '"localhost extra"'])
def test_shape_gate_refuses_quoted_host_that_cannot_resolve(tmp_path, host):
    # P1 (shape-gate-decoded-blind c): a quoted host passes _string_node
    # (quoted style is legal) and the decoded-type check, but the decoded
    # string carries a line break / a space that getaddrinfo cannot
    # resolve. Second shape (not named in the finding): ANY whitespace or
    # control character in the decoded host string. Transport moved from
    # stdio to both (review-146 r3 P1, host-gate-scope): stdio never
    # binds, so the gate is transport-conditional and this refusal now
    # belongs to a socket-opening transport.
    p = _write(
        tmp_path, f"server:\n  transport: both\n  host: {host}\n  port: 8090\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="serve unable to start"):
        write_config_value(str(p), "server", "port", 9000)
    assert p.read_bytes() == before


def test_shape_gate_controls_plain_and_merged_hosts_still_pass(tmp_path):
    # Controls for the host-content gate: a direct plain host and a merged
    # PLAIN host are serveable and must still pass.
    p = _write(
        tmp_path, "server:\n  transport: stdio\n  host: 127.0.0.1\n  port: 8090\n")
    assert write_config_value(str(p), "server", "port", 9000) == "9000"
    p2 = _write(
        tmp_path,
        "h: &h\n"
        "  host: localhost\n"
        "server:\n"
        "  transport: stdio\n"
        "  <<: *h\n"
        "  port: 8090\n",
    )
    assert write_config_value(str(p2), "server", "port", 9000) == "9000"


def test_shape_gate_allows_whitespace_host_when_transport_is_stdio(tmp_path):
    # P1 (review-146 r3, host-gate-scope): serve binds server.host only
    # for a transport that opens a socket - transport: stdio never binds
    # (run_sdk_stdio takes no host) - so the unserveable-host gate must be
    # transport-conditional, like the PR's own serve guards. At 435acfd
    # this legal edit on a serveable stdio-only file was refused (rc 1).
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        '  host: "127.0.0.1\\n"\n'
        "  port: 8090\n",
    )
    before = p.read_bytes()
    assert write_config_value(str(p), "server", "port", 9000) == "9000"
    assert p.read_bytes() != before


def test_shape_gate_allows_whitespace_host_when_stdio_transport_is_merged(tmp_path):
    # Same class, a shape the finding did not name: the transport arrives
    # through a << merge - serve reads the DECODED transport, so the gate
    # must too.
    p = _write(
        tmp_path,
        "t: &t\n"
        "  transport: stdio\n"
        "server:\n"
        "  <<: *t\n"
        '  host: "127.0.0.1\\n"\n'
        "  port: 8090\n",
    )
    assert write_config_value(str(p), "server", "port", 9000) == "9000"


def test_shape_gate_refuses_whitespace_host_when_transport_opens_a_socket(tmp_path):
    # Controls for the transport condition: transport: both and an absent
    # transport (the loader's default is "both") still refuse an
    # unserveable host, unchanged from 435acfd.
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: both\n"
        '  host: "127.0.0.1\\n"\n'
        "  port: 8090\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError, match="cannot be bound"):
        write_config_value(str(p), "server", "port", 9000)
    assert p.read_bytes() == before
    p2 = _write(
        tmp_path,
        "server:\n"
        '  host: "127.0.0.1\\n"\n'
        "  port: 8090\n",
        name="c2.yaml",
    )
    before2 = p2.read_bytes()
    with pytest.raises(ValueError, match="cannot be bound"):
        write_config_value(str(p2), "server", "port", 9000)
    assert p2.read_bytes() == before2


# ---- review-146 regressions: block-scalar terminators --------------------------


@pytest.mark.parametrize("br", ["\r", "\u0085", "\u2028", "\u2029"])
def test_block_scalar_terminator_reemitted_for_every_yaml_line_break(tmp_path, br):
    # P1 (review-146 E2): PyYAML treats \r, NEL, LS and PS as line breaks
    # too. _replace_span re-emitted only \r\n and \n, so a block-scalar
    # target in such a file lost its terminator and glued the next line's
    # comment onto the value (host: 10.0.0.1  # bind note): bytes outside
    # the target span changed, and the structural proof is blind because a
    # comment is not data. The exact bytes must come back.
    text = (f"server:{br}  transport: stdio{br}"
            f"  host: |{br}    127.0.0.1{br}  # bind note{br}")
    p = tmp_path / "br.yaml"
    p.write_bytes(text.encode("utf-8"))
    assert write_config_value(str(p), "server", "host", "10.0.0.1") == "10.0.0.1"
    expected = (f"server:{br}  transport: stdio{br}"
                f"  host: 10.0.0.1{br}  # bind note{br}")
    assert p.read_bytes() == expected.encode("utf-8")


def test_crlf_and_lf_block_scalar_terminators_unchanged(tmp_path):
    # Control for the fix above: the two terminators that already worked.
    for br in ("\r\n", "\n"):
        d = tmp_path / (f"d-{len(br)}")
        d.mkdir()
        text = (f"server:{br}  transport: stdio{br}"
                f"  host: |{br}    127.0.0.1{br}  # bind note{br}")
        p = d / "c.yaml"
        p.write_bytes(text.encode("utf-8"))
        write_config_value(str(p), "server", "host", "10.0.0.1")
        expected = (f"server:{br}  transport: stdio{br}"
                    f"  host: 10.0.0.1{br}  # bind note{br}")
        assert p.read_bytes() == expected.encode("utf-8")


# ---- review-146 regressions: dry-run token masking by value -------------------


def test_dry_run_masks_token_via_merge_key(tmp_path):
    # P0 (review-146 R1): the loader resolves << merge keys, so a token that
    # arrives through a merge is the LIVE one. A span mask that only sees the
    # direct auth_token pairs of one section printed it verbatim.
    p = _write(
        tmp_path,
        "server:\n"
        "  <<: &d\n"
        "    auth_token: MARKER-MERGE\n"
        "  port: 8090\n"
        "  host: 127.0.0.1\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "MARKER-MERGE" not in diff
    assert "(hidden)" in diff
    assert "9000" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_in_duplicate_server_section(tmp_path):
    # P0 (review-146 R1/C1): two top-level server: sections - the loader
    # keeps the LAST one, the old mask only ever visited the first.
    p = _write(
        tmp_path,
        "server:\n  host: 127.0.0.1\n  auth_token: MARKER-FIRST\n  port: 8080\n"
        "embedding:\n  model: old-model\n"
        "server:\n  host: 127.0.0.1\n  auth_token: MARKER-SECOND\n  port: 8090\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "other-model", dry_run=True)
    assert "MARKER-FIRST" not in diff
    assert "MARKER-SECOND" not in diff
    assert "other-model" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_literal_in_comment(tmp_path):
    # P0 (review-146 C2/S2): the token value copied into a comment prints as
    # diff context while the real node shows (hidden). Redaction is by value,
    # so every literal occurrence goes.
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  auth_token: MARKER-COMMENT\n"
        "  # the same secret again in a comment: MARKER-COMMENT\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9001, dry_run=True)
    assert "MARKER-COMMENT" not in diff
    assert diff.count("(hidden)") >= 2
    assert p.read_bytes() == before


def test_dry_run_masks_token_literal_in_other_key(tmp_path):
    # P0 (review-146 C2): the token value copied into another key's value
    # (here corpora[0].topic) prints as diff context of an unrelated edit.
    p = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  auth_token: MARKER-OTHER\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "corpora:\n"
        "  - name: docs\n"
        "    path: /tmp/docs\n"
        "    topic: MARKER-OTHER\n"
        "embedding:\n"
        "  model: all-MiniLM-L6-v2\n"
        "  dimensions: 384\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "dimensions", 256, dry_run=True)
    assert "MARKER-OTHER" not in diff
    assert "256" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_dead_non_scalar_duplicate_token(tmp_path):
    # P0 (review-146 CR1/E1): a dead duplicate section whose auth_token is
    # not a scalar (and a live block-scalar token) - the old span mask
    # skipped both shapes; redaction by decoded value covers them.
    p = _write(
        tmp_path,
        "server:\n  auth_token: [MARKER-DUP]\n  port: 8080\n"
        "embedding:\n  model: old-model\n"
        "server:\n  auth_token: |-\n    MARKER-LIVE\n  port: 8090\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "other-model", dry_run=True)
    assert "MARKER-DUP" not in diff
    assert "MARKER-LIVE" not in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_supplied_by_root_merge(tmp_path):
    # P0 (review-146 v26, mask-merge-bypass): a document-level << merge
    # supplies the whole server: section - the composed root has no literal
    # server pair, the collector found no token, and the dry-run diff
    # printed the LIVE bearer token as context of an unrelated edit.
    p = _write(
        tmp_path,
        "defaults: &d\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    auth_token: MARKER-ROOT\n"
        "<<: *d\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-ROOT" not in diff
    assert "(hidden)" in diff
    assert "new-model" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_root_merge_sequence(tmp_path):
    # Same class, second shape (not named in the finding): the root-level
    # merge value is a SEQUENCE of merge sources, one of which carries the
    # server: section with the token.
    p = _write(
        tmp_path,
        "two: &two\n"
        "  port: 8080\n"
        "one: &one\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    auth_token: MARKER-SEQ\n"
        "<<: [*two, *one]\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-SEQ" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_chained_root_merge(tmp_path):
    # Same class, third shape: merge-of-merge - the root merges a mapping
    # that itself merges the mapping carrying server:.
    p = _write(
        tmp_path,
        "embedding:\n"
        "  model: old-model\n"
        "base: &base\n"
        "  server:\n"
        "    auth_token: MARKER-CHAIN\n"
        "    host: 127.0.0.1\n"
        "middle: &middle\n"
        "  <<: *base\n"
        "<<: *middle\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-CHAIN" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_direct_server_token_control(tmp_path):
    # Control for the root-merge fix: a direct top-level server: token is
    # still span-masked and value-redacted.
    p = _write(
        tmp_path,
        "server:\n"
        "  host: 127.0.0.1\n"
        "  auth_token: MARKER-DIRECT\n"
        "  port: 8090\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-DIRECT" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_anchor_shared_with_root_merge(tmp_path):
    # P0 (review-146 r3, mask-merge-bypass regression): the root walk and
    # the collector shared ONE cycle-guard set. The anchor below is marked
    # by the root-level <<, so the collector skipped the in-section merge
    # of the SAME anchor and the live token printed verbatim in the diff
    # context of an unrelated edit.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  auth_token: MARKER-REUSE\n"
        "<<: *m\n"
        "embedding:\n"
        "  model: old-model\n"
        "server:\n"
        "  host: 127.0.0.1\n"
        "  <<: *m\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-REUSE" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_server_alias_of_root_merged_token_anchor(tmp_path):
    # Same mechanism, the alias form (named in the finding): the literal
    # root server: IS the root-merged anchor node itself, so the collector
    # saw the node already marked and never reached the auth_token.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  host: 127.0.0.1\n"
        "  auth_token: MARKER-ALIAS\n"
        "<<: *m\n"
        "embedding:\n"
        "  model: old-model\n"
        "server: *m\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-ALIAS" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_in_in_section_merge_of_root_merged_anchor(tmp_path):
    # Residual (r3), a merge-supplied server section whose in-section <<
    # merges an anchor the root-level merge already marked: leaked at both
    # previous heads because the collector skipped the marked anchor.
    p = _write(
        tmp_path,
        "embedding:\n"
        "  model: old-model\n"
        "m: &m\n"
        "  auth_token: MARKER-S2\n"
        "n: &n\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    <<: *m\n"
        "<<: [*m, *n]\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-S2" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_tagged_merge_in_section(tmp_path):
    # P0 (review-146 r4, mask-merge-bypass): PyYAML's flatten_mapping
    # dispatches merges on the key TAG tag:yaml.org,2002:merge, not on the
    # key VALUE "<<". A tagged merge under a non-"<<" key supplies the
    # LIVE token, but both mask walkers detected merges by value, never
    # collected it, and printed it verbatim in the diff context.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  auth_token: MARKER-TAG\n"
        "server:\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  !!merge x: *m\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "MARKER-TAG" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_explicit_key_tagged_merge(tmp_path):
    # Same class, the explicit-key form: ? !!merge t / : &inline anchors
    # the merge value itself; the loader merges it, the value-based walker
    # saw the key value "t" and skipped it.
    p = _write(
        tmp_path,
        "server:\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  ? !!merge t\n"
        "  : &b\n"
        "    auth_token: MARKER-EXPLKEY\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "MARKER-EXPLKEY" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_root_supplied_tagged_merge_server_token(tmp_path):
    # Same class at the root walk: a root-level !!merge key supplies the
    # whole server: section carrying the token; no literal server pair
    # exists and the value-based root walk followed nothing.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    auth_token: MARKER-ROOTTAG\n"
        "!!merge x: *m\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-ROOTTAG" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_root_tagged_merge_sequence_server_token(tmp_path):
    # Same class, a shape the finding did not name: the tagged merge key
    # carries a SEQUENCE of sources, one of them a server section with the
    # token, with the token inside the diff context of the edit.
    p = _write(
        tmp_path,
        "embedding:\n"
        "  model: old-model\n"
        "m: &m\n"
        "  server:\n"
        "    auth_token: MARKER-SEQTAG\n"
        "    host: 127.0.0.1\n"
        "n: &n\n"
        "  port: 8080\n"
        "!!merge x: [*m, *n]\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-SEQTAG" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_root_merge_key_named_server(tmp_path):
    # P0 (review-146 r5, mask-merge-bypass): the tag predicate was only an
    # elif, so the literal-name branches ran FIRST. A root-level merge-tagged
    # key whose decoded text is "server" took the server branch and yielded
    # the merge SOURCE as if it were the section: the merge was never
    # followed and the LIVE token in the source's server printed verbatim in
    # the diff context of an unrelated edit.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    auth_token: MARKER-ROOTTAGSRV\n"
        "!!merge server: *m\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-ROOTTAGSRV" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_root_merge_key_named_server_inline(tmp_path):
    # Same class, inline-mapping form: the merge-tagged "server" key carries
    # an inline {server: {...}} mapping instead of an alias; the value-first
    # order yielded the inline mapping itself and collected nothing.
    p = _write(
        tmp_path,
        "!!merge server: {server: {host: 127.0.0.1,"
        " auth_token: MARKER-ROOTINLINE}}\n"
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-ROOTINLINE" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_in_section_merge_key_named_auth_token_sequence(tmp_path):
    # Same class in the collector: a merge-tagged key whose text is
    # "auth_token" took the token branch and span-masked only the sequence
    # literal [*m]; the anchor definition inside the diff's CONTEXT window
    # printed the live token verbatim. The deep shape: the anchor definition
    # is a few lines above the edit, so the leak is diff context.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  auth_token: MARKER-INSECTSEQ\n"
        "server:\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  !!merge auth_token: [*m]\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "server", "port", 9000, dry_run=True)
    assert "MARKER-INSECTSEQ" not in diff
    assert "(hidden)" in diff
    assert "9000" in diff
    assert p.read_bytes() == before


def test_dry_run_masks_token_via_quoted_root_merge_key_named_server(tmp_path):
    # Same class, a legal shape the finding did not name: the merge-tagged
    # key is QUOTED (!!merge "server"). Quotes are node syntax - the key
    # still composes tag:yaml.org,2002:merge with decoded text "server" -
    # so the loader merges it and the value-first walkers bypassed it too.
    p = _write(
        tmp_path,
        "m: &m\n"
        "  server:\n"
        "    host: 127.0.0.1\n"
        "    auth_token: MARKER-QUOTED\n"
        '!!merge "server": *m\n'
        "embedding:\n"
        "  model: old-model\n",
    )
    before = p.read_bytes()
    diff = write_config_value(str(p), "embedding", "model", "new-model", dry_run=True)
    assert "MARKER-QUOTED" not in diff
    assert "(hidden)" in diff
    assert p.read_bytes() == before


# ---- the shipped template -------------------------------------------------------


def test_edit_the_shipped_config_template(tmp_path):
    import pathlib
    src = pathlib.Path(__file__).parent.parent / "config" / "guaipeca.yaml"
    p = tmp_path / "guaipeca.yaml"
    p.write_bytes(src.read_bytes())
    before = p.read_bytes()
    write_config_value(str(p), "server", "port", 9091)
    write_config_value(str(p), "server", "auth_token", "s3cret-token")
    text = p.read_text()
    assert "  port: 9091" in text
    assert "  auth_token: s3cret-token  # Optional: set to require Bearer token auth on HTTP" in text
    # every other byte is the template's
    assert text.count("\n") == before.decode().count("\n")
    cfg = GuaipecaConfig.from_yaml(str(p), apply_env_token=False)
    assert cfg.server.port == 9091
    assert cfg.server.auth_token == "s3cret-token"
    assert cfg.embedding.cache_dir  # untouched sections still load


# ---- browser UI guards and masking (#87) ----------------------------------


def test_set_ui_host_public_bind_refused(tmp_path):
    """`config set ui.host 0.0.0.0` without an effective token is refused."""
    p = _write(tmp_path, "ui:\n  host: 127.0.0.1\n  port: 8091\n")
    before = p.read_bytes()
    with pytest.raises(ValueError, match="unauthenticated public UI bind"):
        write_config_value(str(p), "ui", "host", "0.0.0.0")
    assert p.read_bytes() == before


def test_ui_bind_guard_runs_even_when_server_is_stdio(tmp_path):
    """The UI binds its own socket, so server.transport cannot exempt it."""
    p = _write(
        tmp_path,
        "server:\n  transport: stdio\n"
        "ui:\n  host: 0.0.0.0\n  port: 8091\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError, match="unauthenticated public UI bind"):
        write_config_value(str(p), "ui", "port", 8092)
    assert p.read_bytes() == before


def test_ui_server_token_fallback_passes_bind_guard(tmp_path):
    p = _write(
        tmp_path,
        "server:\n  auth_token: server-secret\n"
        "ui:\n  host: 100.x.y.z\n  port: 8091\n",
    )
    assert write_config_value(str(p), "ui", "port", 8092) == "8092"


def test_ui_allowed_hosts_guard_refused(tmp_path):
    p = _write(
        tmp_path,
        "ui:\n  host: 127.0.0.1\n  port: 8091\n"
        "  allowed_hosts: ['https://host.tailnet-name.ts.net']\n",
    )
    before = p.read_bytes()
    with pytest.raises(ValueError, match="ui.allowed_hosts is invalid"):
        write_config_value(str(p), "ui", "port", 8092)
    assert p.read_bytes() == before


def test_ui_token_masked_in_dry_run_block_and_flow(tmp_path):
    for body in (
        "ui:\n  host: 127.0.0.1\n  port: 8091\n  auth_token: MARKER-UI-TOKEN\n",
        "ui: {host: 127.0.0.1, port: 8091, auth_token: MARKER-UI-TOKEN}\n",
    ):
        p = _write(tmp_path, body)
        diff = write_config_value(str(p), "ui", "port", 8092, dry_run=True)
        assert "MARKER-UI-TOKEN" not in diff
        assert "(hidden)" in diff
        assert "8092" in diff

        diff = write_config_value(str(p), "ui", "auth_token", "MARKER-NEW", dry_run=True)
        assert "MARKER-UI-TOKEN" not in diff
        assert "MARKER-NEW" not in diff
        # Both sides of the diff are masked to the same text, so a token-only
        # edit has no displayable change; the CLI prints its own value-free
        # preview instead of this empty diff.
        assert diff == ""


def test_ui_token_masked_in_merge_and_duplicate_section(tmp_path):
    merge_body = (
        "embedding:\n"
        "  model: x\n"
        "defaults: &ui_defaults\n"
        "  auth_token: MARKER-MERGED\n"
        "ui:\n"
        "  <<: *ui_defaults\n"
        "  host: 127.0.0.1\n"
        "  port: 8091\n"
    )
    p = _write(tmp_path, merge_body, name="merge.yaml")
    diff = write_config_value(str(p), "embedding", "model", "other", dry_run=True)
    assert "MARKER-MERGED" not in diff
    assert "(hidden)" in diff

    duplicate_body = (
        "embedding:\n"
        "  model: x\n"
        "ui:\n  auth_token: MARKER-FIRST\n"
        "ui:\n  auth_token: MARKER-SECOND\n  host: 127.0.0.1\n  port: 8091\n"
    )
    p = _write(tmp_path, duplicate_body, name="duplicate.yaml")
    diff = write_config_value(str(p), "embedding", "model", "other", dry_run=True)
    assert "MARKER-FIRST" not in diff
    assert "MARKER-SECOND" not in diff
