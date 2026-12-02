"""PR-fix round for the config CLI (review at 61db2f5): the six P1 findings
and the four base-behaviour regressions R1-R4, plus the second review
round's findings F1-F4: a traceback in get, the falsy-section regression,
a write-side OSError, and the file-shape gate - one clean refusal for
every shape the editor cannot address, file byte-identical.

Each test pins the state the RULES allow: the value written and effective, a
named refusal with the file byte-identical, or a clean Error - never a
traceback, a partial write, or a silent success. The P1 tests are red at
61db2f5; R1-R4 pin the behaviour the previous head (2de3512) had, where the
second round's contract did not flip them - R2 and R4 now pin the refusal
that replaces the base's append and in-place anchor edit.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def _write_config(tmp_path: Path, text: str, name: str = "guaipeca.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _set(cfg: Path, key: str, value: str) -> subprocess.CompletedProcess:
    return _run_cli("--config", str(cfg), "config", "set", key, value)


def _validate(cfg: Path) -> subprocess.CompletedProcess:
    return _run_cli("--config", str(cfg), "config", "validate")


def _refuse(cfg: Path, key: str, value: str, reason: str) -> None:
    """Pin a file-shape refusal: exit 1, the exact one-line refusal, no
    traceback, file byte-identical."""
    before = cfg.read_bytes()
    result = _set(cfg, key, value)
    assert result.returncode == 1, (key, result.stderr)
    assert "Traceback" not in result.stderr, result.stderr
    assert (
        f"Error: config set cannot safely edit this file: {reason}. "
        "Edit it by hand." in result.stderr
    ), result.stderr
    assert cfg.read_bytes() == before


# ---------------------------------------------------------------------------
# P1-1: search is routed through the loader's section shape check like the
# other five flat sections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["5", "[1, 2]", '"x"'],
    ids=["int", "list", "string"],
)
def test_p1_1_search_as_scalar_or_list_is_a_named_error_not_a_traceback(
    tmp_path, value
):
    """``search: <truthy non-mapping>`` used to escape every command as a
    TypeError/AttributeError out of _build's field loop: search was the one
    flat section not routed through the section shape check. It is a
    structural error like the other five sections. The falsy ``0`` is not a
    shape error - it is the absent section, pinned clean in
    test_f2_falsy_flat_section_is_the_absent_section_again."""
    cfg = _write_config(tmp_path, f"search: {value}\n")
    for args in (
        ("config", "validate"),
        ("config", "get", "search.rrf_k"),
        ("serve", "--transport", "stdio"),
    ):
        result = _run_cli("--config", str(cfg), *args)
        assert result.returncode == 1, (args, result.stderr)
        assert "Traceback" not in result.stderr, (args, result.stderr)
        assert "Error:" in result.stderr, (args, result.stderr)
    validate = _validate(cfg)
    assert "Error: search must be a mapping" in validate.stderr, validate.stderr
    assert (
        "TypeError" not in validate.stderr
        and "AttributeError" not in validate.stderr
    ), validate.stderr

    result = _set(cfg, "search.rrf_k", "60")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert cfg.read_bytes() == f"search: {value}\n".encode()


# ---------------------------------------------------------------------------
# P1-2: the editor sees the section's own keys, not every line in the span
# ---------------------------------------------------------------------------


def test_p1_2a_nested_mapping_key_is_not_the_section_key(tmp_path):
    """A key of a nested mapping (``tls.host`` under ``server:``) is not a
    key of the section: it was counted as the section's host and edited, so
    the write reported success for a key the dotted name never addressed -
    and read back the default, which happened to equal the value. The
    section's host is absent, so it is inserted at the section's own indent;
    the nested mapping keeps its bytes."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  tls:\n"
        "    host: example.com\n",
    )
    result = _set(cfg, "server.host", "127.0.0.1")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server:",
        "  transport: stdio",
        "  tls:",
        "    host: example.com",
        "  host: 127.0.0.1",
    ]
    get = _run_cli("--config", str(cfg), "config", "get", "server.host")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "127.0.0.1"


def test_p1_2b_block_scalar_file_is_refused(tmp_path):
    """A block scalar anywhere in the file is refused at file level: the
    ``# port:`` line inside it is the block's text, not the section's
    commented example, and the edit the previous head made (next to the
    block) lands next to text the line search cannot tell from keys. The
    second round's contract flips this pin from "the edit next to the
    block succeeds" to refusal: one named Error line with the header's
    line, file byte-identical, the block's content intact."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  auth_token: tok\n"
        "  host: |\n"
        "    # port: 8090\n",
    )
    _refuse(cfg, "server.port", "8090", "the file uses a block scalar on line 3")
    import yaml as _yaml

    loaded = _yaml.safe_load(cfg.read_text(encoding="utf-8"))["server"]
    assert loaded["host"] == "# port: 8090\n"
    assert "port" not in loaded
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "8090"  # the default: the file says nothing


def test_p1_2c_nested_key_is_not_a_duplicate_of_the_section_key(tmp_path):
    """``upload.replace.allow`` is a key of the nested ``replace`` mapping,
    not a second ``upload.allow``: the false duplicate refusal blocked a
    write the previous head made successfully. The insert lands at the
    section's own indent, after the nested mapping."""
    cfg = _write_config(
        tmp_path,
        "upload:\n"
        "  allow: [docs]\n"
        "  replace:\n"
        "    allow: true\n",
    )
    result = _set(cfg, "upload.max_file_size", "200")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "upload:",
        "  allow: [docs]",
        "  replace:",
        "    allow: true",
        "  max_file_size: 200",
    ]
    get = _run_cli("--config", str(cfg), "config", "get", "upload.max_file_size")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "200"


# ---------------------------------------------------------------------------
# P1-3: the read-back compares like for like, through the loader's own
# normalization
# ---------------------------------------------------------------------------


def test_p1_3_expanduser_paths_are_written_and_effective(tmp_path):
    """``~`` in a directory is expanded by the loader on the way in: the
    expanded path IS the value that takes effect, so the read-back must not
    refuse it. The shipped sample carries both ~ paths."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {docs}\n"
        "server:\n"
        "  transport: stdio\n",
    )
    for dotted, value in (
        ("indexing.data_dir", "~/.guaipeca/data"),
        ("embedding.cache_dir", "~/.guaipeca/models"),
    ):
        result = _set(cfg, dotted, value)
        assert result.returncode == 0, (dotted, result.stderr)
        assert "Wrote" in result.stdout, result.stdout

    # The file carries the ~ path as written (the editor preserves it);
    # get reads back the expanded path - the value that takes effect.
    text = cfg.read_text(encoding="utf-8")
    assert "  data_dir: ~/.guaipeca/data" in text, text
    assert "  cache_dir: ~/.guaipeca/models" in text, text
    home = os.path.expanduser("~")
    for dotted, expected in (
        ("indexing.data_dir", os.path.join(home, ".guaipeca", "data")),
        ("embedding.cache_dir", os.path.join(home, ".guaipeca", "models")),
    ):
        get = _run_cli("--config", str(cfg), "config", "get", dotted)
        assert get.returncode == 0, (dotted, get.stderr)
        assert get.stdout.strip() == expected, (dotted, get.stdout)


def test_p1_3_allowed_extensions_normalization_is_written_and_effective(
    tmp_path
):
    """Extension lists are dotted and lowercased by the loader: the
    normalized list is the value that takes effect, so writing [MD, TXT]
    must succeed and read back ['.md', '.txt']."""
    cfg = _write_config(tmp_path, "upload:\n  allowed_extensions: [.md, .txt]\n")
    result = _set(cfg, "upload.allowed_extensions", "[MD, TXT]")
    assert result.returncode == 0, result.stderr
    assert "Wrote" in result.stdout, result.stdout
    get = _run_cli(
        "--config", str(cfg), "config", "get", "upload.allowed_extensions"
    )
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "[.md, .txt]", get.stdout


# ---------------------------------------------------------------------------
# P1-4: every legal block-scalar header order is seen as a header
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    ["|", "|-", "|+", "|2", ">", ">-", ">+", ">2", "|2-", "|2+", ">2-", ">2+",
     "|-2", "|+2", ">-2", ">+2", "| # note", "|2- # note"],
    ids=lambda h: h,
)
def test_p1_4_every_legal_block_header_keeps_its_content(tmp_path, header):
    """``|2-`` and friends are legal header orders the old regex did not
    see: the block's content was scanned as keys and the target edit
    landed inside the block, destroying the stored text while the key the
    edit named was never written. Every legal header order must keep the
    block intact - the edit is refused, named, with the file byte-identical."""
    text = (
        "server:\n"
        f"  notes: {header}\n"
        '    host: "remember to tunnel"\n'
        "  port: 8090\n"
    )
    cfg = _write_config(tmp_path, text)
    before = cfg.read_bytes()
    result = _set(cfg, "server.host", "127.0.0.1")
    assert result.returncode == 1, (header, result.stderr)
    assert "Traceback" not in result.stderr, (header, result.stderr)
    assert cfg.read_bytes() == before, (header, cfg.read_text(encoding="utf-8"))
    assert 'host: "remember to tunnel"' in cfg.read_text(encoding="utf-8"), header
    # The edit did not land in the block: port is untouched either.
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "8090"


# ---------------------------------------------------------------------------
# P1-5: an unreadable config file is a clean Error, like the loader gives
# ---------------------------------------------------------------------------


def test_p1_5_unreadable_file_is_a_clean_error(tmp_path):
    """open()/read() raised a bare OSError out of set (and the previous
    head's loader raised nothing at all - it caught the same OSError into
    the ValueError the Error line prints). A config the OS will not give
    up is refused cleanly: one Error line, exit 1, no traceback."""
    cfg = _write_config(tmp_path, "server:\n  port: 8090\n")
    before = cfg.read_bytes()
    os.chmod(cfg, 0o000)
    try:
        for args in (
            ("config", "set", "server.port", "9090"),
            ("config", "validate"),
            ("config", "get", "server.port"),
        ):
            result = _run_cli("--config", str(cfg), *args)
            assert result.returncode == 1, (args, result.stderr)
            assert "Traceback" not in result.stderr, (args, result.stderr)
            assert "Error:" in result.stderr, (args, result.stderr)
    finally:
        os.chmod(cfg, 0o644)
    assert cfg.read_bytes() == before


def test_p1_5_proc_file_is_a_clean_error(tmp_path):
    """/proc/1/mem opens but refuses the read: the OSError handler must
    cover the read, not only the open."""
    result = _run_cli(
        "--config", "/proc/1/mem", "config", "set", "server.port", "9090"
    )
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# P1-6: a header the parser accepts and the line search cannot see is
# refused, not appended past
# ---------------------------------------------------------------------------


def test_p1_6a_explicit_key_header_refused_not_appended(tmp_path):
    """The ``? server`` explicit-key form names the section for the parser
    but not for the line search: the section looked absent, set appended a
    second top-level block, and the loader's last-wins rule discarded the
    original block's transport, host, and auth_token. The append is
    refused with a named error; the file is byte-identical."""
    cfg = _write_config(
        tmp_path,
        "? server\n"
        ":\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  auth_token: tok1\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9000")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr
    assert cfg.read_bytes() == before
    # And the original block is what the file still says: nothing was
    # discarded, nothing was appended.
    get = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "tok1"
    assert _validate(cfg).returncode == 0, _validate(cfg).stderr


def test_p1_6b_escaped_quoted_header_refused_not_appended(tmp_path):
    """A quoted key whose escapes decode to the section name
    (``"ser\\u0076er":``) is the section for the parser: treating it as
    absent appended a second block that the loader kept over the original.
    Refused with a named error, file byte-identical."""
    cfg = _write_config(
        tmp_path,
        '"ser\\u0076er":\n'
        "  port: 8090\n"
        "  host: 127.0.0.1\n"
        "  auth_token: tok2\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9000")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr
    assert cfg.read_bytes() == before
    get = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "tok2"


def test_p1_6c_anchored_block_header_is_refused(tmp_path):
    """``server: &srv`` with a block below: the previous head edited this
    file in place, keeping the anchor's bytes - and an in-place edit is
    the only one that could. The second round's contract flips this pin:
    an anchor anywhere in the file is refused, named with its line, file
    byte-identical, and the file still loads with its values."""
    cfg = _write_config(
        tmp_path,
        "server: &srv\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  auth_token: tok3\n",
    )
    _refuse(cfg, "server.port", "9000", "the file uses an anchor on line 1")
    get = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "tok3"


def test_p1_6d_flow_duplicate_after_a_block_is_counted(tmp_path):
    """A flow-form second block (``server: {port: 9999}``) after the block
    section is a duplicate the loader resolves by last-wins: editing the
    first block's key patches a dead line. The duplicate is counted in any
    header form, and the file is refused, byte-identical."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  port: 8090\n"
        "  host: 127.0.0.1\n"
        "server: {port: 9999}\n",
    )
    before = cfg.read_bytes()
    # A value equal to the live (last) block's value would have reported
    # success next to the dead line at 61db2f5: refused too.
    for value in ("8091", "9999"):
        result = _set(cfg, "server.port", value)
        assert result.returncode == 1, (value, result.stderr)
        assert "Traceback" not in result.stderr, (value, result.stderr)
        assert "top-level server sections" in result.stderr, result.stderr
        assert cfg.read_bytes() == before


# ---------------------------------------------------------------------------
# R1-R4: base-behaviour regressions (2de3512)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["[]", "0", "false", "''"],
    ids=["empty-list", "zero", "false", "empty-string"],
)
def test_r1_falsy_upload_section_is_clean_again(tmp_path, value):
    """A falsy non-mapping upload section (``upload: []``, ``0``,
    ``false``) loaded clean at 2de3512: the falsy value is the absent
    section, not a mapping problem. The structural error now raised on it
    refused files the base accepted."""
    cfg = _write_config(tmp_path, f"upload: {value}\n")
    result = _validate(cfg)
    assert result.returncode == 0, result.stderr
    assert "Error:" not in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr


def test_r2_null_server_section_is_refused(tmp_path):
    """``server: null`` / ``server: ~`` is the absent section to the
    loader, but the line is a dead one the moment an append exists:
    last-wins keeps the append and the null line is left claiming the
    section. The append the previous head made is refused now - the second
    round's contract flips this pin from append to refusal, file
    byte-identical. (An empty ``server:`` line - no value at all - is not a
    null: it is the insertable absent section, pinned in
    test_f4_empty_section_header_stays_editable.)"""
    for line in ("server: null\n", "server: ~\n"):
        cfg = _write_config(tmp_path, line)
        _refuse(
            cfg,
            "server.port",
            "9090",
            "the server section is written as null, and an append next to "
            "it would leave a dead section",
        )
        # The file still loads clean: the null section is the absent one.
        assert _validate(cfg).returncode == 0, _validate(cfg).stderr
        get = _run_cli("--config", str(cfg), "config", "get", "server.port")
        assert get.returncode == 0, get.stderr
        assert get.stdout.strip() == "8090"  # the default: the file says nothing


def test_r3_hashable_non_string_corpus_name_is_clean_again(tmp_path):
    """A corpus name the duplicate set can hash (an int) loaded clean at
    2de3512: the type error now raised on it refused files the base
    accepted, in validate and serve alike. The check stays for the names
    the set cannot hash (a list), which crashed the base."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: 123\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: stdio\n",
    )
    validate = _validate(cfg)
    assert validate.returncode == 0, validate.stderr
    assert "Error:" not in validate.stderr, validate.stderr
    assert "Traceback" not in validate.stderr, validate.stderr

    serve = _run_cli("--config", str(cfg), "serve", "--transport", "stdio")
    assert "Error: corpora[123].name must be a string" not in serve.stderr
    assert "Traceback" not in serve.stderr, serve.stderr

    # The unhashable shape keeps its type error: the base crashed there.
    cfg2 = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: [a, b]\n"
        "    path: /no/such/corpus\n",
    )
    result = _validate(cfg2)
    assert result.returncode == 1, result.stderr
    assert "Error: corpora" in result.stderr, result.stderr
    assert ".name must be a string" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr


def test_r4_anchored_server_section_is_refused(tmp_path):
    """``server: &srv`` was editable at 2de3512 and the previous head kept
    it editable; the second round's contract flips it: an anchor anywhere
    in the file is refused, named with its line, file byte-identical -
    the anchored block survives the refusal, and the file still loads
    clean."""
    cfg = _write_config(
        tmp_path,
        "server: &srv\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n",
    )
    _refuse(cfg, "server.port", "9090", "the file uses an anchor on line 1")
    assert "server: &srv" in cfg.read_text(encoding="utf-8")
    assert _validate(cfg).returncode == 0, _validate(cfg).stderr


# ---------------------------------------------------------------------------
# F1: get with an env token and a mistyped file token is a clean Error,
# not a traceback
# ---------------------------------------------------------------------------


def test_f1_get_auth_token_with_env_override_and_bad_file_value_is_clean(
    tmp_path, monkeypatch
):
    """``auth_token: 123`` with GUAIPECA_AUTH_TOKEN set: the effective load
    passes - the env token replaces the value before the type check runs -
    and the as-written strict load at the end of get is the one that sees
    the 123. It raised a bare ValueError out of the CLI: a traceback. It
    must fail like every other get load error: one Error line, the
    validate hint, exit 1, file untouched."""
    cfg = _write_config(tmp_path, "server:\n  auth_token: 123\n")
    monkeypatch.setenv("GUAIPECA_AUTH_TOKEN", "env-token")
    before = cfg.read_bytes()
    result = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert (
        "Error: server.auth_token must be a string or null, got: int"
        in result.stderr
    ), result.stderr
    assert (
        "Run 'guaipeca config validate' to see every config problem at once."
        in result.stderr
    ), result.stderr
    assert cfg.read_bytes() == before


# ---------------------------------------------------------------------------
# F2: a falsy non-mapping flat section is the absent section, not a
# structural error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "section",
    ["server", "search", "indexing", "chunking", "embedding"],
)
@pytest.mark.parametrize(
    "value",
    ["[]", "0", "false", "''"],
    ids=["empty-list", "zero", "false", "empty-string"],
)
def test_f2_falsy_flat_section_is_the_absent_section_again(
    tmp_path, section, value
):
    """``server: []`` / ``0`` / ``false`` / ``''`` loaded clean at 2de3512:
    _build's ``data or {}`` treated a falsy section as absent, and the
    defaults stood. The shape check added for the truthy cases raised on
    the falsy ones too, refusing files the base accepted. A falsy
    non-mapping is the absent section: validate is clean and the section's
    keys read back as defaults. Truthy non-mappings keep the structural
    error (P1-1 pins it for search)."""
    cfg = _write_config(tmp_path, f"{section}: {value}\n")
    result = _validate(cfg)
    assert result.returncode == 0, (section, value, result.stderr)
    assert "Error:" not in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# F3: a config in a directory the OS will not let us write to is a clean
# refusal, not a PermissionError traceback
# ---------------------------------------------------------------------------


def test_f3_read_only_config_dir_is_a_clean_refusal(tmp_path):
    """The config lives in a mode-555 directory: staging the result in a
    temp file in the same directory raised a bare PermissionError out of
    config set. It must refuse like every other un-editable file - one
    Error line in the cannot-safely-edit shape, exit 1, file
    byte-identical."""
    cfg_dir = tmp_path / "ro"
    cfg_dir.mkdir()
    cfg = _write_config(cfg_dir, "server:\n  port: 8090\n")
    before = cfg.read_bytes()
    os.chmod(cfg_dir, 0o555)
    try:
        result = _set(cfg, "server.port", "9090")
        assert result.returncode == 1, result.stderr
        assert "Traceback" not in result.stderr, result.stderr
        assert (
            "Error: config set cannot safely edit this file: the write "
            "could not be prepared" in result.stderr
        ), result.stderr
        assert "Edit it by hand." in result.stderr, result.stderr
    finally:
        os.chmod(cfg_dir, 0o755)
    assert cfg.read_bytes() == before


# ---------------------------------------------------------------------------
# F4: the file-shape gate - one clean refusal for every shape the editor
# cannot address, file byte-identical
# ---------------------------------------------------------------------------
#
# The gate classifies the file before any edit and refuses, in the
# cannot-safely-edit shape, every construct the line search cannot tell from
# keys. The block-scalar, anchor, and null-section refusals are pinned in
# P1-2b, P1-6c/R4, and R2; this section pins the remaining file-level shapes
# (tag, multi-line quoted, explicit key) with their exact line, and the two
# shapes that must stay editable (an empty header, a flow value a key holds).
# The alias branch is defensive: an alias always follows the anchor it names,
# which the gate refuses first, so a valid file never reaches an alias line
# with nothing but an alias to report.


def test_f4_empty_section_header_stays_editable(tmp_path):
    """An empty ``server:`` header - no value at all - is not a null: it is
    the insertable absent section, so set inserts the key in the section.
    The null refusal (R2) is for a header that holds a null, which would
    leave a dead line next to the append."""
    cfg = _write_config(tmp_path, "server:\n")
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert "Wrote" in result.stdout, result.stdout
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server:",
        "  port: 9090",
    ]
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "9090"


@pytest.mark.parametrize(
    "text, construct",
    [
        (
            "server: &srv\n  port: 8090\n",
            "the file uses an anchor on line 1",
        ),
        (
            "server:\n  port: 8090\n  host: !!str 127.0.0.1\n",
            "the file uses a tag on line 3",
        ),
        (
            'server:\n  port: 8090\n  auth_token: "tok one\ntok two"\n',
            "the file uses a multi-line quoted scalar on line 3",
        ),
        (
            "? server\n:\n  port: 8090\n",
            "the file uses an explicit key on line 1",
        ),
    ],
    ids=["anchor", "tag", "multi-line-quoted", "explicit-key"],
)
def test_f4_file_level_construct_is_refused_with_its_line(tmp_path, text, construct):
    """A construct the line search cannot tell from keys is refused whole,
    named with the line it sits on, file byte-identical, and the file still
    loads: the gate runs before the edit, so nothing is appended or
    discarded."""
    cfg = _write_config(tmp_path, text)
    _refuse(cfg, "server.port", "9090", construct)
    assert _validate(cfg).returncode == 0, _validate(cfg).stderr


def test_f4_block_scalar_a_sibling_key_holds_is_refused_with_its_line(tmp_path):
    """A block scalar a key other than the target holds is the file's text:
    the line search cannot tell its content from the section's keys, so an
    insert next to it could land inside the block. Refused with the
    header's line, file byte-identical; the target's own block scalar is the
    'holds a block value' case, which names the key instead (P1-2b pins the
    non-target refusal for a block whose content looks like a key)."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  host: |\n"
        "    127.0.0.1\n",
    )
    _refuse(cfg, "server.port", "9090", "the file uses a block scalar on line 2")
    assert _validate(cfg).returncode == 0, _validate(cfg).stderr


def test_f4_flow_list_value_a_key_holds_is_not_a_refusal(tmp_path):
    """A flow collection a key holds on one line (``allowed_extensions:
    [.md, .txt]``) is a value the editor replaces whole, not a construct it
    cannot address: the gate refuses a flow section HEADER (the block the
    line search cannot see), not a flow value. Editing a sibling key leaves
    the flow list's bytes intact."""
    cfg = _write_config(
        tmp_path,
        "upload:\n"
        "  allowed_extensions: [.md, .txt]\n",
    )
    result = _set(cfg, "upload.auto_index", "false")
    assert result.returncode == 0, result.stderr
    assert "Wrote" in result.stdout, result.stdout
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "upload:",
        "  allowed_extensions: [.md, .txt]",
        "  auto_index: false",
    ]
    get = _run_cli(
        "--config", str(cfg), "config", "get", "upload.allowed_extensions"
    )
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "[.md, .txt]", get.stdout
