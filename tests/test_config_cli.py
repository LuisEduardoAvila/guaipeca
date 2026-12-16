"""CLI tests for ``guaipeca config set`` (issue #129, phase P2).

Subprocess style, like tests/test_cli_version.py: the command runs as
``python -m guaipeca --config <tmp> config set ...`` so the real entry
point, parser wiring, and editor are all exercised. Effective values are
asserted by loading the file with yaml.safe_load; every refusal asserts
byte-identity of the file and a single ``Error:`` line.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).parent.parent
SAMPLE_CONFIG = PROJECT_ROOT / "config" / "guaipeca.yaml"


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


@pytest.fixture
def cfg(tmp_path) -> Path:
    """A copy of the bundled sample config; every test edits this copy."""
    p = tmp_path / "guaipeca.yaml"
    p.write_bytes(SAMPLE_CONFIG.read_bytes())
    return p


def _load(p: Path):
    return yaml.safe_load(p.read_text())


def _one_error_line(result: subprocess.CompletedProcess) -> str:
    """Assert the refusal shape: rc 1, exactly one line, starting 'Error:'."""
    assert result.returncode == 1, result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 1, f"expected exactly one stderr line, got: {result.stderr!r}"
    assert lines[0].startswith("Error:"), result.stderr
    assert result.stdout == "", result.stdout
    return lines[0]


def test_set_int_replaces_value(cfg):
    """`config set server.port 9091` writes the int and confirms one line."""
    before = _load(cfg)
    r = _run_cli("--config", str(cfg), "config", "set", "server.port", "9091")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "server.port = 9091"
    data = _load(cfg)
    assert data["server"]["port"] == 9091
    assert isinstance(data["server"]["port"], int)
    # Nothing outside the target leaf changed.
    before["server"]["port"] = data["server"]["port"]
    assert data == before


def test_quoted_value_stays_string(cfg):
    """A quoted value is forced to a string even where YAML would guess."""
    r = _run_cli("--config", str(cfg), "config", "set", "server.host", '"127.0.0.1"')
    assert r.returncode == 0, r.stderr
    host = _load(cfg)["server"]["host"]
    assert host == "127.0.0.1"
    assert isinstance(host, str)


def test_token_write_hides_the_value(cfg):
    """server.auth_token: the token never appears in stdout or stderr."""
    r = _run_cli(
        "--config", str(cfg), "config", "set", "server.auth_token", "s3cr3t-token"
    )
    assert r.returncode == 0, r.stderr
    assert "(set, value hidden)" in r.stdout
    assert "s3cr3t-token" not in r.stdout
    assert "s3cr3t-token" not in r.stderr
    assert _load(cfg)["server"]["auth_token"] == "s3cr3t-token"


def test_token_null_prints_null(cfg):
    """`set server.auth_token null` writes null and prints `null`."""
    r = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "null")
    assert r.returncode == 0, r.stderr
    assert "server.auth_token = null" in r.stdout
    assert _load(cfg)["server"]["auth_token"] is None


def test_empty_token_refused_byte_identical(cfg):
    """`set server.auth_token ''` reaches the loader guard: refused, untouched."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "")
    _one_error_line(r)
    assert cfg.read_bytes() == before


def test_absent_key_refused_byte_identical(cfg):
    """An absent key is a refusal, not an insert."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.no_such_key", "1")
    _one_error_line(r)
    assert cfg.read_bytes() == before


def test_key_without_dot_refused(cfg):
    """A key without a dot is a one-line refusal, not a traceback."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "nodot", "1")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 1, r.stderr
    assert lines[0].startswith("Error:")
    # Pinned to the CLI's own refusal, not the editor's: removing the
    # no-dot check would still exit 1 (the editor refuses the unknown
    # section), and this assertion is what makes that control go red.
    assert "section.key" in lines[0]
    assert "Traceback" not in r.stderr
    assert cfg.read_bytes() == before


def test_newline_value_refused_byte_identical(cfg):
    """A value carrying a real newline is refused; the file stays identical."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "embedding.model", "a\nb")
    _one_error_line(r)
    assert cfg.read_bytes() == before


def test_dry_run_prints_diff_and_writes_nothing(cfg):
    """--dry-run prints the unified diff, leaves the file byte-identical."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.port", "9091", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "---" in r.stdout and "+++" in r.stdout and "@@" in r.stdout
    assert "+  port: 9091" in r.stdout
    assert cfg.read_bytes() == before
    # A dry run takes no lock and leaves nothing beside the file.
    assert not (cfg.parent / ".guaipeca-config.lock").exists()


def test_token_dry_run_hides_old_and_new(cfg):
    """Dry-run on the token: neither the current nor the new token appears."""
    w = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "old-secret")
    assert w.returncode == 0, w.stderr
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "new-secret", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "old-secret" not in r.stdout
    assert "new-secret" not in r.stdout
    assert "old-secret" not in r.stderr
    assert "new-secret" not in r.stderr
    assert "@@ server.auth_token @@" in r.stdout
    assert "(current value hidden)" in r.stdout
    assert "(set, value hidden)" in r.stdout
    assert cfg.read_bytes() == before


def test_dry_run_of_other_key_masks_block_token(cfg):
    """P0: dry-run of a NON-token key must not print the live auth_token.

    The sample config's ``# auth_token:`` sample line is uncommented in
    place by the write, so the next dry-run's diff carries the token as
    context - the marker must be masked there, the port edit still shown.
    """
    w = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "MARKER-BLOCK")
    assert w.returncode == 0, w.stderr
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.port", "9000", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "MARKER-BLOCK" not in r.stdout
    assert "MARKER-BLOCK" not in r.stderr
    assert "+  port: 9000" in r.stdout
    assert cfg.read_bytes() == before


def test_dry_run_of_other_key_masks_flow_token(tmp_path):
    """P0, flow shape: the token inside a flow mapping is masked in the diff."""
    p = tmp_path / "guaipeca.yaml"
    p.write_text("server: {host: 127.0.0.1, auth_token: MARKER-FLOW, port: 8080}\n")
    before = p.read_bytes()
    r = _run_cli("--config", str(p), "config", "set", "server.port", "9999", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "MARKER-FLOW" not in r.stdout
    assert "MARKER-FLOW" not in r.stderr
    assert "9999" in r.stdout
    assert p.read_bytes() == before


def test_dry_run_of_other_key_masks_duplicate_tokens(tmp_path):
    """P0, duplicate-key shape: both values are masked, not just the first."""
    p = tmp_path / "guaipeca.yaml"
    p.write_text(
        "server: {port: 8090, auth_token: FIRST-SECRET, auth_token: SECOND-SECRET}\n"
    )
    before = p.read_bytes()
    r = _run_cli("--config", str(p), "config", "set", "server.port", "9999", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "FIRST-SECRET" not in r.stdout
    assert "SECOND-SECRET" not in r.stdout
    assert r.stdout.count("(hidden)") >= 2
    assert p.read_bytes() == before


def test_nel_value_refused_byte_identical(cfg):
    """U+0085 (NEL) is a YAML line break: refused like \n and \r, one line."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "embedding.model", "prod\u0085corp")
    _one_error_line(r)
    assert cfg.read_bytes() == before


def test_newline_in_key_section_part_refused_one_line(cfg):
    """A newline in the section part: one refusal line, no raw-key echo."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "ser\nver.port", "9000")
    _one_error_line(r)
    assert "section.key" in r.stderr.splitlines()[0]
    assert cfg.read_bytes() == before


def test_newline_in_key_key_part_refused_one_line(cfg):
    """A newline in the key part: one refusal line, no raw-key echo."""
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.por\nt", "9000")
    _one_error_line(r)
    assert "section.key" in r.stderr.splitlines()[0]
    assert cfg.read_bytes() == before


def test_token_dry_run_null_prints_null_preview(cfg):
    """P2-c: dry-run of `server.auth_token null` previews `+  null`, matching
    what the real write prints, instead of '(set, value hidden)'."""
    w = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "old-secret")
    assert w.returncode == 0, w.stderr
    before = cfg.read_bytes()
    r = _run_cli("--config", str(cfg), "config", "set", "server.auth_token", "null", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "+  null" in r.stdout
    assert "(set, value hidden)" not in r.stdout
    assert "old-secret" not in r.stdout
    assert "old-secret" not in r.stderr
    assert cfg.read_bytes() == before


def test_flow_continuation_replaces_whole_flow_value(tmp_path):
    """Flow continuation must not inject a key (the issue's first case).

    Fixture adjustment, documented in the phase report: the issue body uses
    ``host: 0.0.0.0``, which the serve guard refuses as an unauthenticated
    public bind without a token. 127.0.0.1 keeps the test about the flow
    value, not the guard; the guard itself is not weakened.
    """
    p = tmp_path / "guaipeca.yaml"
    p.write_text(
        "server:\n"
        "  port: {a: 1,\n"
        "  auth_token: evil}\n"
        "  host: 127.0.0.1\n"
        "  transport: http\n"
    )
    r = _run_cli("--config", str(p), "config", "set", "server.port", "9999")
    assert r.returncode == 0, r.stderr
    data = _load(p)
    assert data["server"]["port"] == 9999
    assert "auth_token" not in data["server"]
    assert data["server"]["host"] == "127.0.0.1"
    assert data["server"]["transport"] == "http"


def test_config_without_subcommand_prints_usage(cfg):
    """`guaipeca config` alone: non-zero, usage, no traceback."""
    r = _run_cli("--config", str(cfg), "config")
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()
    assert "Traceback" not in r.stderr


def test_multiline_quoted_scalar_hides_no_key(tmp_path):
    """The issue's fixture: a multi-line quoted scalar hides ``port``.

    ``server.port`` is not a key here - ``port: 9999`` sits inside the
    quoted string - so the set must refuse and leave every byte untouched
    (the prototype rewrote text inside the multi-line quoted scalar).
    """
    p = tmp_path / "guaipeca.yaml"
    p.write_text(
        "server:\n"
        "  allowed_origins:\n"
        '    - "a\n'
        "  port: 9999\n"
        '  b"\n'
    )
    before = p.read_bytes()
    r = _run_cli("--config", str(p), "config", "set", "server.port", "8090")
    _one_error_line(r)
    assert p.read_bytes() == before


def test_two_concurrent_sets_both_survive(tmp_path):
    """Two real processes racing on different keys: no lost update.

    Both processes start before either is waited on, so their
    read-modify-write windows overlap; the advisory lock must serialise
    them so both values land.
    """
    p = tmp_path / "guaipeca.yaml"
    p.write_bytes(SAMPLE_CONFIG.read_bytes())
    env = dict(os.environ)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src

    def _spawn(*args: str) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "guaipeca", "--config", str(p), "config", "set", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

    # Start both before waiting on either, so the windows overlap.
    proc_a = _spawn("server.port", "9091")
    proc_b = _spawn("embedding.dimensions", "256")
    _out_a, err_a = proc_a.communicate(timeout=120)
    _out_b, err_b = proc_b.communicate(timeout=120)
    assert proc_a.returncode == 0, err_a
    assert proc_b.returncode == 0, err_b

    data = _load(p)
    assert data["server"]["port"] == 9091
    assert data["embedding"]["dimensions"] == 256

    # No temp file left beside the config; the lock file itself is
    # expected to remain after a real write.
    leftovers = [q.name for q in tmp_path.iterdir() if q.name.startswith(".guaipeca-set-")]
    assert leftovers == []

# ---- browser UI token masking (#87) ---------------------------------------


def test_set_ui_auth_token_output_hidden(tmp_path):
    """`config set ui.auth_token` never prints the old or new secret."""
    p = tmp_path / "guaipeca.yaml"
    p.write_text(
        "ui:\n  host: 127.0.0.1\n  port: 8091\n  auth_token: MARKER-OLD\n",
        encoding="utf-8",
    )
    r = _run_cli("--config", str(p), "config", "set", "ui.auth_token", "MARKER-NEW")
    assert r.returncode == 0, r.stderr
    assert "ui.auth_token = (set, value hidden)" in r.stdout
    assert "MARKER-OLD" not in r.stdout + r.stderr
    assert "MARKER-NEW" not in r.stdout + r.stderr

    before = p.read_bytes()
    r = _run_cli(
        "--config", str(p), "config", "set", "ui.auth_token", "MARKER-OTHER",
        "--dry-run",
    )
    assert r.returncode == 0, r.stderr
    assert "@@ ui.auth_token @@" in r.stdout
    assert "(current value hidden)" in r.stdout
    assert "MARKER-NEW" not in r.stdout + r.stderr
    assert "MARKER-OTHER" not in r.stdout + r.stderr
    assert p.read_bytes() == before


def test_dry_run_of_ui_port_masks_ui_token(tmp_path):
    p = tmp_path / "guaipeca.yaml"
    p.write_text(
        "ui:\n  host: 127.0.0.1\n  port: 8091\n  auth_token: MARKER-UI-TOKEN\n",
        encoding="utf-8",
    )
    r = _run_cli("--config", str(p), "config", "set", "ui.port", "8092", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "MARKER-UI-TOKEN" not in r.stdout + r.stderr
    assert "(hidden)" in r.stdout
    assert "+  port: 8092" in r.stdout
