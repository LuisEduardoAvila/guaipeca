"""PR-fix round for the config CLI (review at 61db2f5): the six P1 findings
and the four base-behaviour regressions R1-R4.

Each test pins the state the RULES allow: the value written and effective, a
named refusal with the file byte-identical, or a clean Error - never a
traceback, a partial write, or a silent success. The P1 tests are red at
61db2f5; R1-R4 pin the behaviour the previous head (2de3512) had.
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


def test_p1_2b_commented_example_scan_stops_at_block_scalar_content(tmp_path):
    """A ``# port:`` line inside a block scalar is content, not the
    section's commented example: uncommenting it wrote the new value into
    the block's text (the host key's value became ``port: 8090``) while the
    port key was never written. The scan must not descend into block
    scalar content: port is absent from the section, so it is inserted at
    the section's own indent, and the block's content keeps its bytes -
    the ``#`` line is block content, and a shallower insert ends the
    block, it does not edit it."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  auth_token: tok\n"
        "  host: |\n"
        "    # port: 8090\n",
    )
    result = _set(cfg, "server.port", "8090")
    assert result.returncode == 0, result.stderr
    assert "Wrote" in result.stdout, result.stdout
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server:",
        "  auth_token: tok",
        "  host: |",
        "    # port: 8090",
        "  port: 8090",
    ]
    import yaml as _yaml

    loaded = _yaml.safe_load(cfg.read_text(encoding="utf-8"))["server"]
    assert loaded["host"] == "# port: 8090\n"
    assert loaded["port"] == 8090
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "8090"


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


def test_p1_6c_anchored_block_header_is_editable(tmp_path):
    """``server: &srv`` with a block below is a header the parser accepts:
    the anchor names the block, and the block's keys are the section's
    keys. The previous head edited this file; the editor must keep
    doing so - in place, keeping the anchor's bytes."""
    cfg = _write_config(
        tmp_path,
        "server: &srv\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n"
        "  auth_token: tok3\n",
    )
    result = _set(cfg, "server.port", "9000")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server: &srv",
        "  transport: stdio",
        "  host: 127.0.0.1",
        "  port: 9000",
        "  auth_token: tok3",
    ]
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


def test_r2_null_server_section_is_appended_again(tmp_path):
    """``server: null`` / ``server: ~`` is the absent section to the
    loader: the previous head appended a live block and the write took
    effect. The 'holds a scalar value' refusal now raised on it refused a
    file the base edited successfully."""
    for line in ("server: null\n", "server: ~\n"):
        cfg = _write_config(tmp_path, line)
        result = _set(cfg, "server.port", "9090")
        assert result.returncode == 0, (line, result.stderr)
        assert "Wrote" in result.stdout, result.stdout
        get = _run_cli("--config", str(cfg), "config", "get", "server.port")
        assert get.returncode == 0, get.stderr
        assert get.stdout.strip() == "9090"
        # The file still loads clean with the appended block live.
        assert _validate(cfg).returncode == 0, _validate(cfg).stderr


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


def test_r4_anchored_server_section_is_editable_again(tmp_path):
    """``server: &srv`` was editable at 2de3512 and is refused now as
    'holds a scalar value'. The write must succeed again: the previous
    head's append took effect by last-wins, and an in-place edit is at
    least as good - the anchor's bytes survive either way."""
    cfg = _write_config(
        tmp_path,
        "server: &srv\n"
        "  transport: stdio\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n",
    )
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert "Wrote" in result.stdout, result.stdout
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "9090"
    # The anchor's bytes are still in the file (in-place edit) or the
    # file still carries the anchored block; either way the write is the
    # one that took effect.
    assert "server: &srv" in cfg.read_text(encoding="utf-8")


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
