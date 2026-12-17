"""A blank ``corpora[].path`` or ``indexing.data_dir`` is a config error (#144).

``Path("")`` is the process working directory, so a blank path made every
reader and writer address wherever Guaipeca was started. ``type_errors()``
refuses it now; ``validate()`` no longer contradicts that refusal with a
``Corpus path does not exist`` warning. Relative, ``~`` and absolute paths are
unchanged (non-regression, plan T5).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from guaipeca.config import GuaipecaConfig

PROJECT_ROOT = Path(__file__).parent.parent


def _run_cli(
    *args: str,
    cwd: Path | None = None,
    env_extra: dict[str, str] | None = None,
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
        cwd=cwd,
        timeout=120,
        check=False,
    )


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# load-time rejection
# ---------------------------------------------------------------------------

def test_blank_corpus_path_is_rejected_at_load(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n",
    )

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(cfg)

    message = str(excinfo.value)
    assert message.startswith("corpora[0].path is empty (or whitespace only), got: ''")
    assert "process working directory" in message
    assert "\n" not in message


@pytest.mark.parametrize("blank", ["''", "'   '"])
def test_whitespace_only_corpus_path_is_rejected_at_load(tmp_path, blank):
    cfg = _write(
        tmp_path,
        "ws.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {blank}\n",
    )

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(cfg)

    assert str(excinfo.value).startswith("corpora[0].path is empty (or whitespace only)")


def test_tab_only_corpus_path_is_rejected_at_load(tmp_path):
    # Double quotes: YAML parses "\t" as a real tab; single quotes keep it literal.
    cfg = _write(
        tmp_path,
        "tab.yaml",
        "corpora:\n"
        "  - name: docs\n"
        '    path: "\\t"\n',
    )

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(cfg)

    assert str(excinfo.value).startswith("corpora[0].path is empty (or whitespace only)")


@pytest.mark.parametrize("blank", ["''", "'   '"])
def test_blank_indexing_data_dir_is_rejected_at_load(tmp_path, blank):
    cfg = _write(
        tmp_path,
        "dd.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "indexing:\n"
        f"  data_dir: {blank}\n",
    )

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(cfg)

    assert str(excinfo.value).startswith("indexing.data_dir is empty (or whitespace only)")
    assert "process working directory" in str(excinfo.value)


def test_blank_path_message_names_the_corpus_index(tmp_path):
    cfg = _write(
        tmp_path,
        "second.yaml",
        "corpora:\n"
        "  - name: ok\n"
        f"    path: {tmp_path / 'ok'}\n"
        "  - name: docs\n"
        "    path: ''\n",
    )

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(cfg)

    message = str(excinfo.value)
    assert message.startswith("corpora[1].path is empty")
    assert "corpora[0]" not in message


def test_blank_paths_aggregate_in_type_errors(tmp_path):
    cfg = _write(
        tmp_path,
        "agg.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n"
        "server:\n"
        "  port: 70000\n",
    )
    config = GuaipecaConfig.from_yaml(cfg, validate_types=False)

    errors = config.type_errors()

    assert len(errors) == 2
    assert errors[0].startswith("corpora[0].path is empty")
    assert errors[1] == "server.port must be an integer 1-65535, got: 70000"
    with pytest.raises(ValueError) as excinfo:
        config._validate_types()
    assert str(excinfo.value) == errors[0]


def test_blank_path_config_still_decodes_when_types_are_not_validated(tmp_path):
    """The repair path: ``config get``/``config set`` load without validation."""
    cfg = _write(
        tmp_path,
        "repair.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n"
        "indexing:\n"
        "  data_dir: ''\n",
    )

    config = GuaipecaConfig.from_yaml(cfg, validate_types=False)

    assert config.corpora[0].path == ""
    assert config.indexing.data_dir == ""


def test_blank_paths_sort_inside_their_sections(tmp_path):
    cfg = _write(
        tmp_path,
        "order.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n"
        "chunking:\n"
        "  max_size: 0\n"
        "indexing:\n"
        "  data_dir: ''\n"
        "upload:\n"
        "  allow: [docs]\n",
    )
    errors = GuaipecaConfig.from_yaml(cfg, validate_types=False).type_errors()

    keys = [e.split(" ", 1)[0] for e in errors]
    assert keys == [
        "corpora[0].path",
        "chunking.max_size",
        "indexing.data_dir",
    ]
    assert errors[1] == "chunking.max_size must be a positive integer, got: 0"
    assert errors[2].startswith("indexing.data_dir is empty")


def test_type_errors_are_empty_for_valid_path_forms(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "data").mkdir()
    cfg = _write(
        tmp_path,
        "valid.yaml",
        "corpora:\n"
        "  - name: abs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "  - name: rel\n"
        "    path: corpus\n"
        "  - name: home\n"
        "    path: '~/somewhere'\n"
        "indexing:\n"
        f"  data_dir: {tmp_path / 'data'}\n",
    )

    config = GuaipecaConfig.from_yaml(cfg)

    assert config.type_errors() == []
    assert config.corpora[1].path == "corpus"
    assert config.corpora[2].path == str(Path.home() / "somewhere")


# ---------------------------------------------------------------------------
# config validate: one Error, no contradicting Warning
# ---------------------------------------------------------------------------

def test_config_validate_reports_blank_path_as_one_error_not_a_warning(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n",
    )

    r = _run_cli("--config", str(cfg), "config", "validate")

    assert r.returncode == 1, (r.stdout, r.stderr)
    error_lines = [line for line in r.stderr.splitlines() if line.startswith("Error:")]
    assert len(error_lines) == 1, r.stderr
    assert "corpora[0].path is empty" in error_lines[0]
    assert "Corpus path does not exist" not in r.stderr
    assert "Config is valid" not in r.stdout


def test_validate_reports_blank_path_as_error_not_a_warning(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n",
    )
    config = GuaipecaConfig.from_yaml(cfg, validate_types=False)

    warnings = config.validate()

    assert warnings == []


def test_validate_still_warns_for_missing_non_blank_path(tmp_path):
    missing = tmp_path / "definitely-not-here"
    cfg = _write(
        tmp_path,
        "missing.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {missing}\n",
    )
    config = GuaipecaConfig.from_yaml(cfg, validate_types=False)

    warnings = config.validate()

    assert warnings == [f"Corpus path does not exist: {missing} (docs)"]


def test_validate_keeps_other_advisories_next_to_a_blank_path(tmp_path):
    cfg = _write(
        tmp_path,
        "adv.yaml",
        "corpora:\n"
        "  - name: docs\n"
        "    path: ''\n"
        "  - name: docs\n"
        "    path: ''\n"
        "server:\n"
        "  max_body_size: 209715200\n",
    )
    warnings = GuaipecaConfig.from_yaml(cfg, validate_types=False).validate()

    assert "Duplicate corpus name: docs" in warnings
    assert any("max_body_size" in w for w in warnings)
    assert not any("Corpus path does not exist" in w for w in warnings)


# ---------------------------------------------------------------------------
# repair path stays usable: config get / config set
# ---------------------------------------------------------------------------

def test_config_get_reads_blank_data_dir(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "indexing:\n"
        "  data_dir: ''\n",
    )

    r = _run_cli("--config", str(cfg), "config", "get", "indexing.data_dir")

    assert r.returncode == 0, r.stderr
    assert r.stdout == "\n"


def test_config_set_repairs_blank_data_dir(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "indexing:\n"
        "  data_dir: ''\n",
    )

    r = _run_cli(
        "--config", str(cfg), "config", "set", "indexing.data_dir", str(tmp_path / "data")
    )

    assert r.returncode == 0, (r.stdout, r.stderr)
    assert GuaipecaConfig.from_yaml(cfg).indexing.data_dir == str(tmp_path / "data")


def test_config_set_refuses_blank_data_dir(tmp_path):
    cfg = _write(
        tmp_path,
        "blank.yaml",
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {tmp_path / 'docs'}\n"
        "indexing:\n"
        "  data_dir: /tmp/original\n",
    )
    before = cfg.read_bytes()

    r = _run_cli("--config", str(cfg), "config", "set", "indexing.data_dir", "''")

    assert r.returncode == 1, (r.stdout, r.stderr)
    # The editor's refusal is deliberately value-free (it never echoes file
    # values back, so an unrelated edit cannot leak a token) and names the
    # strict-load gate rather than the blank-path rule.
    assert "the edited config would not load with the current checks" in r.stderr
    assert cfg.read_bytes() == before
