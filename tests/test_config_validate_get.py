"""Subprocess tests for ``guaipeca config validate`` and ``config get`` (#71).

The helper copies ``tests/test_config_cli.py``'s shape, with one addition:
``GUAIPECA_AUTH_TOKEN`` is removed from the inherited environment unless a
case sets it, so the developer's shell cannot change a result.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from guaipeca.config import GuaipecaConfig
from guaipeca.config_cli import decode_detail

PROJECT_ROOT = Path(__file__).parent.parent


def _run_cli(
    *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    if env_extra:
        env.update(env_extra)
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


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "guaipeca.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _error_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("Error:")]


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------

def test_validate_clean_config_exits_zero(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 127.0.0.1\n"
        "  port: 8090\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"Config is valid: {cfg}\n"
    # announce=False is proven by the empty stderr below.
    assert r.stderr == ""


def test_validate_reports_every_type_failure(tmp_path):
    cfg = _write(
        tmp_path,
        "chunking:\n"
        "  max_size: 0\n"
        "server:\n"
        "  transport: stdio\n"
        "  port: 70000\n"
        "search:\n"
        "  rrf_k: 0\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    assert r.stdout == ""
    errors = _error_lines(r.stderr)
    assert len(errors) == 3, r.stderr
    assert any("chunking.max_size" in e for e in errors)
    assert any("server.port" in e for e in errors)
    assert any("search.rrf_k" in e for e in errors)


def test_validate_warnings_do_not_fail(tmp_path):
    missing = tmp_path / "does-not-exist"
    cfg = _write(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {missing}\n"
        "server:\n"
        "  transport: stdio\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 0, r.stderr
    assert f"Config is valid: {cfg}\n" == r.stdout
    assert "Warning: Corpus path does not exist" in r.stderr
    assert not _error_lines(r.stderr)


def test_validate_max_body_size_advisory_is_a_warning_not_a_log_line(tmp_path):
    """The >100 MB advisory is a validate() warning, not a timestamped log record.

    It used to be emitted from type_errors() through logging, so it appeared on
    stderr with an asctime prefix and no `Warning:` marker even though the
    command exits 0.
    """
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  max_body_size: 157286400\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 0, r.stderr
    assert f"Config is valid: {cfg}\n" == r.stdout
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert lines[0].startswith(
        "Warning: server.max_body_size is 157286400 bytes (150.0 MB)"
    )
    assert "100 MB" in lines[0]
    # The logging format is "%(asctime)s %(name)s %(levelname)s: ..." - neither
    # the logger name nor a level marker may appear now.
    assert "guaipeca.config" not in r.stderr
    assert "WARNING:" not in r.stderr


def test_validate_public_bind_error_matches_serve(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    validate = _run_cli("--config", str(cfg), "config", "validate")
    serve = _run_cli("--config", str(cfg), "serve")
    assert validate.returncode == 1
    assert serve.returncode == 1
    assert len(_error_lines(validate.stderr)) == 1
    # serve prints the same refusal block (it may append a hint), so the
    # validate output must be contained in serve's.
    assert validate.stderr.rstrip("\n") in serve.stderr


def test_validate_public_bind_with_env_token_passes(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    r = _run_cli(
        "--config", str(cfg), "config", "validate",
        env_extra={"GUAIPECA_AUTH_TOKEN": "MARKER-ENV-TOKEN"},
    )
    assert r.returncode == 0, r.stderr
    assert "Config is valid:" in r.stdout
    assert "MARKER-ENV-TOKEN" not in r.stdout + r.stderr


def test_validate_stdio_skips_bind_guard(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 0, r.stderr
    assert "refusing to serve" not in r.stderr


def test_validate_transport_override_enables_http_guard(tmp_path):
    """A stdio file judged as http: validate must agree with serve (J1)."""
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: stdio\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    validate = _run_cli("--config", str(cfg), "config", "validate", "--transport", "http")
    serve = _run_cli("--config", str(cfg), "serve", "--transport", "http")
    assert validate.returncode == 1, validate.stderr
    assert serve.returncode == 1
    errors = _error_lines(validate.stderr)
    assert len(errors) == 1
    assert "refusing to serve" in errors[0]
    # serve appends its hint; validate's refusal block is otherwise identical.
    assert validate.stderr.rstrip("\n") in serve.stderr


def test_validate_transport_override_disables_http_guard(tmp_path):
    """An http file judged as stdio: serve skips the guard, so validate must too."""
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    plain = _run_cli("--config", str(cfg), "config", "validate")
    override = _run_cli("--config", str(cfg), "config", "validate", "--transport", "stdio")
    assert plain.returncode == 1
    assert override.returncode == 0, override.stderr
    assert override.stdout == f"Config is valid: {cfg}\n"
    assert "refusing to serve" not in override.stderr


def test_validate_bad_origins_and_hosts_are_collected(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 127.0.0.1\n"
        "  allowed_origins: ['http://x/*']\n"
        "  allowed_hosts: ['https://x']\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    errors = _error_lines(r.stderr)
    assert any("allowed_origins" in e for e in errors), r.stderr
    assert any("allowed_hosts" in e for e in errors), r.stderr


def test_validate_decode_error_is_one_line(tmp_path):
    # A corpora entry missing its required `path` cannot be decoded. Upload
    # value errors are type errors now, so they no longer stop here (see
    # test_validate_upload_error_aggregates_with_server_and_search).
    cfg = _write(tmp_path, "corpora:\n  - name: docs\n")
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert lines[0].startswith("Error: could not load config:")
    assert "missing the required key 'path'" in lines[0]
    assert "Traceback" not in r.stderr
    assert r.stdout == ""


def test_decode_detail_type_error_does_not_echo_the_value():
    """A TypeError's str quotes the offending value, which may be a secret."""
    detail = decode_detail(TypeError("MARKER-SECRET"))
    assert "MARKER-SECRET" not in detail
    assert "TypeError" in detail


def test_validate_upload_error_aggregates_with_server_and_search(tmp_path):
    """An upload-tier error must not hide the server and search errors."""
    cfg = _write(
        tmp_path,
        "upload:\n"
        "  max_file_size: 0\n"
        "server:\n"
        "  transport: stdio\n"
        "  port: 70000\n"
        "search:\n"
        "  rrf_k: 0\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    assert r.stdout == ""
    errors = _error_lines(r.stderr)
    assert len(errors) == 3, r.stderr
    assert any("upload.max_file_size" in e for e in errors)
    assert any("server.port" in e for e in errors)
    assert any("search.rrf_k" in e for e in errors)


def test_get_reads_file_with_upload_error(tmp_path):
    """`get` reads the file `config set` is repairing, upload error included."""
    cfg = _write(
        tmp_path,
        "upload:\n"
        "  max_file_size: 0\n"
        "server:\n"
        "  transport: stdio\n"
        "  port: 70000\n",
    )
    r = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "70000\n"
    assert "Error:" not in r.stderr


def test_validate_malformed_yaml_is_one_line_and_does_not_echo_the_line(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  allowed_origins: [MARKER-SECRET\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert "invalid YAML at line" in lines[0]
    assert "MARKER-SECRET" not in r.stderr
    assert "MARKER-SECRET" not in r.stdout
    assert "Traceback" not in r.stderr


def test_validate_corpus_missing_name_is_one_line(tmp_path):
    cfg = _write(tmp_path, f"corpora:\n  - path: {tmp_path}\n")
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert "missing the required key 'name'" in lines[0]
    assert "Traceback" not in r.stderr


def test_validate_token_error_does_not_echo_the_token(tmp_path):
    cfg = _write(tmp_path, 'server:\n  auth_token: "MARKER\\x01"\n')
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    assert "control characters" in r.stderr
    assert "MARKER" not in r.stdout + r.stderr
    assert "Traceback" not in r.stderr


def test_validate_non_string_host_is_clean(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 5\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    assert "server.host must be a string, got: int" in r.stderr
    assert "Traceback" not in r.stderr


def test_validate_unhashable_corpus_name_is_one_clean_error(tmp_path):
    """A list corpus name is unhashable; validate must not traceback."""
    cfg = _write(
        tmp_path,
        "corpora:\n"
        "  - name: [alpha, beta]\n"
        f"    path: {tmp_path}\n"
        "server:\n"
        "  transport: stdio\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "Traceback" not in r.stderr
    errors = _error_lines(r.stderr)
    assert len(errors) == 1, r.stderr
    assert "corpora[0].name must be a string, got: list" in errors[0]


def test_serve_unhashable_corpus_name_is_one_clean_error(tmp_path):
    cfg = _write(
        tmp_path,
        "corpora:\n"
        "  - name: [alpha, beta]\n"
        f"    path: {tmp_path}\n"
        "server:\n"
        "  transport: stdio\n",
    )
    r = _run_cli("--config", str(cfg), "serve")
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    assert "corpora[0].name must be a string, got: list" in r.stderr


# ---------------------------------------------------------------------------
# get
# ---------------------------------------------------------------------------

def test_get_scalar_is_bare(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n  transport: stdio\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "8090\n"


def test_get_list_is_effective_and_json(tmp_path):
    cfg = _write(tmp_path, "upload:\n  allowed_extensions: [md]\n")
    r = _run_cli("--config", str(cfg), "config", "get", "upload.allowed_extensions")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [".md"]
    assert r.stdout.count("\n") == 1


def test_get_null_prints_null(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.allowed_origins")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "null\n"


def test_get_mapping_renders_json(tmp_path):
    cfg = _write(tmp_path, "upload:\n  replace:\n    docs: true\n")
    r = _run_cli("--config", str(cfg), "config", "get", "upload.replace")
    assert r.returncode == 0, r.stderr
    assert r.stdout == '{"docs": true}\n'


def test_get_yaml_date_mapping_is_rendered_not_crashed(tmp_path):
    """PyYAML decodes an unquoted date; `get` must not traceback on it (J2)."""
    cfg = _write(tmp_path, "upload:\n  replace:\n    docs: 2024-01-01\n")
    r = _run_cli("--config", str(cfg), "config", "get", "upload.replace")
    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr
    assert r.stderr == ""
    assert r.stdout.count("\n") == 1
    assert json.loads(r.stdout) == {"docs": "2024-01-01"}


def test_get_recursive_anchor_is_one_line_not_traceback(tmp_path):
    """A self-referencing anchor is not JSON-encodable; `get` must stay total."""
    cfg = _write(tmp_path, "server:\n  allowed_origins: &x [*x]\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.allowed_origins")
    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr
    assert r.stderr == ""
    # repr marks the cycle with [...] and keeps the output on one line.
    assert r.stdout == "[[...]]\n"


def test_get_bool_renders_true_false(tmp_path):
    cfg = _write(tmp_path, "upload:\n  auto_index: false\n")
    r = _run_cli("--config", str(cfg), "config", "get", "upload.auto_index")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "false\n"


def test_get_unknown_key_exits_one(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.por")
    assert r.returncode == 1
    assert r.stdout == ""
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert "unknown config key: server.por" in lines[0]
    assert "valid:" in lines[0]
    assert "Traceback" not in r.stderr


def test_get_unknown_section_exits_one(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli("--config", str(cfg), "config", "get", "servers.port")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "unknown config section" in r.stderr


def test_get_third_level_refused(tmp_path):
    cfg = _write(tmp_path, "upload:\n  replace:\n    docs: true\n")
    r = _run_cli("--config", str(cfg), "config", "get", "upload.replace.docs")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "unknown config key" in r.stderr


def test_get_malformed_key_exits_one(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server\n.port")
    assert r.returncode == 1
    assert r.stdout == ""
    assert r.stderr == "Error: key must be section.key\n"


def test_get_token_from_file_hidden(tmp_path):
    cfg = _write(tmp_path, "server:\n  auth_token: MARKER-FILE-TOKEN\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "(set, value hidden)\n"
    assert "MARKER-FILE-TOKEN" not in r.stdout + r.stderr


def test_get_token_from_env_hidden(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli(
        "--config", str(cfg), "config", "get", "server.auth_token",
        env_extra={"GUAIPECA_AUTH_TOKEN": "MARKER-ENV-TOKEN"},
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout == "(set, value hidden)\n"
    assert "MARKER-ENV-TOKEN" not in r.stdout + r.stderr


def test_get_token_absent_prints_null(tmp_path):
    cfg = _write(tmp_path, "server:\n  port: 8090\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "null\n"


def test_get_ignores_type_errors(tmp_path):
    cfg = _write(tmp_path, "server:\n  transport: stdio\n  port: abc\n")
    r = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "abc\n"


# ---------------------------------------------------------------------------
# serve hint (issue #71)
# ---------------------------------------------------------------------------

def test_serve_type_error_names_validate(tmp_path, capsys):
    from guaipeca import cli

    cfg = _write(tmp_path, "server:\n  transport: stdio\n  port: abc\n")
    args = type(
        "Args", (), {"config": str(cfg), "transport": None, "port": None}
    )()

    with pytest.raises(SystemExit) as excinfo:
        cli.cmd_serve(args)

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Error: server.port must be an integer 1-65535, got: 'abc'" in err
    assert "guaipeca config validate" in err
    assert "Traceback" not in err


def test_serve_guard_error_names_validate(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n",
    )
    r = _run_cli("--config", str(cfg), "serve")
    assert r.returncode == 1
    assert "refusing to serve" in r.stderr
    assert "guaipeca config validate" in r.stderr
    assert "Traceback" not in r.stderr


def test_serve_malformed_yaml_is_one_line_and_names_validate(tmp_path):
    """A structural decode failure used to print a traceback from serve."""
    cfg = _write(tmp_path, "server:\n  allowed_origins: [MARKER-SECRET\n")
    r = _run_cli("--config", str(cfg), "serve")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 2, r.stderr
    assert lines[0].startswith("Error: could not load config: invalid YAML at line")
    assert lines[1] == "Run 'guaipeca config validate' to check the configuration."
    assert "MARKER-SECRET" not in r.stderr
    assert "Traceback" not in r.stderr


def test_serve_corpus_missing_name_is_one_line(tmp_path):
    cfg = _write(tmp_path, f"corpora:\n  - path: {tmp_path}\n")
    r = _run_cli("--config", str(cfg), "serve")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 2, r.stderr
    assert "missing the required key 'name'" in lines[0]
    assert "Traceback" not in r.stderr


# ---------------------------------------------------------------------------
# browser UI guards and masking (#87)
# ---------------------------------------------------------------------------


def test_validate_checks_ui_bind_and_allowed_hosts(tmp_path):
    """The UI binds regardless of server.transport, so its guards always run."""
    public_ui = _write(
        tmp_path,
        "server:\n  transport: stdio\n"
        "ui:\n  host: 0.0.0.0\n",
    )
    r = _run_cli("--config", str(public_ui), "config", "validate")
    assert r.returncode == 1, r.stderr
    errors = _error_lines(r.stderr)
    assert any("ui.host='0.0.0.0'" in e for e in errors), errors
    assert any("ui.auth_token" in e for e in errors), errors
    assert "GUAIPECA_UI_AUTH_TOKEN" in r.stderr
    # Explicit stdio does not skip the UI guard either.
    r = _run_cli(
        "--config", str(public_ui), "config", "validate", "--transport", "stdio"
    )
    assert r.returncode == 1, r.stderr
    assert any("ui.host" in e for e in _error_lines(r.stderr))


def test_validate_ui_server_token_fallback_passes(tmp_path):
    cfg = _write(
        tmp_path,
        "server:\n  transport: stdio\n  auth_token: server-secret\n"
        "ui:\n  host: 0.0.0.0\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 0, r.stderr
    assert "Config is valid" in r.stdout


def test_validate_ui_allowed_hosts_named(tmp_path):
    cfg = _write(
        tmp_path,
        "ui:\n  allowed_hosts: ['https://host.tailnet-name.ts.net']\n",
    )
    r = _run_cli("--config", str(cfg), "config", "validate")
    assert r.returncode == 1, r.stderr
    errors = _error_lines(r.stderr)
    assert any("ui.allowed_hosts" in e for e in errors), errors


def test_get_ui_token_from_file_and_env_hidden(tmp_path):
    cfg = _write(tmp_path, "ui:\n  auth_token: MARKER-UI-TOKEN\n")
    r = _run_cli("--config", str(cfg), "config", "get", "ui.auth_token")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "(set, value hidden)"
    assert "MARKER-UI-TOKEN" not in r.stdout + r.stderr

    r = _run_cli(
        "--config", str(cfg), "config", "get", "ui.auth_token",
        env_extra={"GUAIPECA_UI_AUTH_TOKEN": "MARKER-ENV-TOKEN"},
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "(set, value hidden)"
    assert "MARKER-ENV-TOKEN" not in r.stdout + r.stderr


# ---------------------------------------------------------------------------
# upload extensions no upload-enabled corpus scans (#307)
# ---------------------------------------------------------------------------

EXTENSION_WARNING = "upload.allowed_extensions includes"


def _extension_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if EXTENSION_WARNING in w]


def _named_extensions(warnings: list[str]) -> list[str]:
    return [
        match for w in warnings for match in re.findall(r"includes '([^']*)'", w)
    ]


def _shipped_sample() -> GuaipecaConfig:
    """The shipped file itself.

    Not ``tests/user/fixtures/sample-config.yaml``: that copy's docstring claims
    byte-identity with ``config/guaipeca.yaml`` and the two have drifted.
    """
    return GuaipecaConfig.from_yaml(
        str(PROJECT_ROOT / "config" / "guaipeca.yaml"), validate_types=False
    )


def test_validate_prints_upload_extension_warning_and_stays_exit_zero(tmp_path):
    """AC-D1-1 through the command the issue names: stderr names both."""
    (tmp_path / "docs").mkdir()
    cfg = _write(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "    extensions: [.md]\n"
        "upload:\n"
        "  allow: [docs]\n"
        "  allowed_extensions: [.md, .markdown]\n",
    )

    r = _run_cli("--config", str(cfg), "config", "validate")

    assert r.returncode == 0, r.stderr
    assert f"Config is valid: {cfg}" in r.stdout
    warning_lines = [line for line in r.stderr.splitlines() if EXTENSION_WARNING in line]
    assert any(".markdown" in line and "docs" in line for line in warning_lines), r.stderr
    assert _error_lines(r.stderr) == []


def test_shipped_sample_has_no_upload_extension_warning():
    """AC-D1-2: the shipped file accepts no uploads, so its count is zero."""
    cfg = _shipped_sample()

    assert cfg.upload.allow == []
    assert _extension_warnings(cfg.validate()) == []


def test_shipped_sample_warns_about_nine_extensions_once_docs_accepts_uploads():
    """AC-D1-2's fixture side, built from the shipped file's bytes."""
    cfg = _shipped_sample()
    cfg.upload.allow = ["docs"]

    named = _named_extensions(_extension_warnings(cfg.validate()))

    assert len(named) == 9, named
    assert set(named) == {
        ".markdown", ".doc", ".pptx", ".ppt", ".xlsx",
        ".xls", ".html", ".htm", ".csv",
    }
    for scanned in (".md", ".txt", ".pdf", ".docx"):
        assert scanned not in named
