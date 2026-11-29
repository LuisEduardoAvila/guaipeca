"""The ``guaipeca config`` command family: validate, get, set (issue #71).

``validate`` must be exactly as strict as ``serve`` - the same checks, the
same messages, warnings staying warnings. ``get`` prints one value and never
prints the auth token. ``set`` edits one value in place and must preserve
every byte it does not target.

Subprocess harness mirrors tests/test_cli_version.py: the CLI runs as
``python -m guaipeca`` with ``src/`` on PYTHONPATH, so each test exercises the
same code path a console-script user would.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    EmbeddingConfig,
    GuaipecaConfig,
    IndexingConfig,
    SearchConfig,
    ServerConfig,
    UploadConfig,
)

PROJECT_ROOT = Path(__file__).parent.parent


def _run_cli(
    *args: str, env_overrides: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        # `python -m guaipeca` (the __main__ shim), not `-m guaipeca.cli`:
        # cli.py is a library module whose main() is wired up by the console
        # script entry point, so -m on it would define nothing and exit 0.
        [sys.executable, "-m", "guaipeca", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def _write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "guaipeca.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# type_errors() identity: the loader's first error is the collector's first
# ---------------------------------------------------------------------------


def _config_with(**kwargs) -> GuaipecaConfig:
    base: dict = {"corpora": [CorpusConfig(name="docs", path="/docs")]}
    base.update(kwargs)
    return GuaipecaConfig(**base)


# Each entry builds a config with exactly one defect. The identity under test:
# for any config, the ValueError a load raises is exactly type_errors()[0].
# With one defect, the collector must also report exactly one error - no
# message the raise-on-first flow could never have produced, none missing.
T1_MATRIX = [
    (
        "string corpus weight",
        lambda: _config_with(
            corpora=[CorpusConfig(name="docs", path="/docs", weight="x")]
        ),
    ),
    (
        "negative corpus weight",
        lambda: _config_with(
            corpora=[CorpusConfig(name="docs", path="/docs", weight=-1)]
        ),
    ),
    (
        "negative corpus max_distance",
        lambda: _config_with(
            corpora=[CorpusConfig(name="docs", path="/docs", max_distance=-0.5)]
        ),
    ),
    (
        "string chunking.max_size",
        lambda: _config_with(chunking=ChunkingConfig(max_size="x")),
    ),
    (
        "chunking.overlap >= max_size",
        lambda: _config_with(chunking=ChunkingConfig(max_size=100, overlap=100)),
    ),
    (
        "string indexing.max_file_size",
        lambda: _config_with(indexing=IndexingConfig(max_file_size="x")),
    ),
    (
        "non-bool upload.auto_index",
        lambda: _config_with(upload=UploadConfig(auto_index="yes")),
    ),
    (
        "non-positive embedding.dimensions",
        lambda: _config_with(embedding=EmbeddingConfig(dimensions=0)),
    ),
    (
        "string server.port",
        lambda: _config_with(server=ServerConfig(port="8090")),
    ),
    (
        "empty server.auth_token",
        lambda: _config_with(server=ServerConfig(auth_token="")),
    ),
    (
        "transport sse",
        lambda: _config_with(server=ServerConfig(transport="sse")),
    ),
    (
        "unknown transport",
        lambda: _config_with(server=ServerConfig(transport="ftp")),
    ),
    (
        "search.fusion_alpha out of range",
        lambda: _config_with(search=SearchConfig(fusion_alpha=2)),
    ),
    (
        "search.rrf_k below 1",
        lambda: _config_with(search=SearchConfig(rrf_k=0)),
    ),
]


@pytest.mark.parametrize("label,build", T1_MATRIX, ids=[l for l, _ in T1_MATRIX])
def test_type_errors_identity_with_loader_error(label, build):
    """A load's ValueError is exactly type_errors()[0], and one defect yields
    exactly one message: the collector neither invents nor drops messages."""
    config = build()
    errors = config.type_errors()
    assert len(errors) == 1, errors
    with pytest.raises(ValueError) as exc:
        config._validate_types()
    assert exc.value.args[0] == errors[0]


# ---------------------------------------------------------------------------
# config validate
# ---------------------------------------------------------------------------


def _validate(cfg: Path) -> subprocess.CompletedProcess:
    return _run_cli("--config", str(cfg), "config", "validate")


def _error_block(stderr: str) -> str:
    """The text after the single ``Error: `` prefix, trailing newline stripped."""
    assert stderr.count("Error: ") == 1, stderr
    return stderr.split("Error: ", 1)[1].rstrip("\n")


def _clean_config_text(docs_dir: Path) -> str:
    return (
        "corpora:\n"
        f"  - name: docs\n"
        f"    path: {docs_dir}\n"
        "server:\n"
        "  transport: stdio\n"
    )


def test_config_validate_clean_config_exits_zero(tmp_path):
    """A config serve would accept exits 0 with no Error or Warning line."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(tmp_path, _clean_config_text(docs))
    result = _validate(cfg)
    assert result.returncode == 0, result.stderr
    assert "Error:" not in result.stderr
    assert "Warning:" not in result.stderr


def test_config_validate_missing_corpus_path_warns_but_exits_zero(tmp_path):
    """Warnings stay warnings: a missing corpus path is reported, exit stays 0."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: stdio\n",
    )
    result = _validate(cfg)
    assert result.returncode == 0, result.stderr
    assert "Warning: Corpus path does not exist: /no/such/corpus (docs)" in result.stderr
    assert "Error:" not in result.stderr


def test_config_validate_type_error_is_caught_and_reported(tmp_path):
    """A type error exits 1 with a clean Error line (serve would traceback)."""
    cfg = _write_config(
        tmp_path,
        "chunking:\n"
        "  max_size: not-a-number\n"
        "server:\n"
        "  transport: stdio\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert (
        "Error: chunking.max_size must be a positive integer, got: 'not-a-number'"
        in result.stderr
    )


def test_config_validate_missing_config_file_exits_one(tmp_path):
    result = _run_cli("--config", str(tmp_path / "nope.yaml"), "config", "validate")
    assert result.returncode == 1, result.stderr
    assert "Error: config file not found" in result.stderr


def test_config_validate_public_bind_without_token_matches_serve(tmp_path):
    """Public bind with no token: validate fails with serve's exact message,
    and serve now points the operator at validate."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        _clean_config_text(docs).replace(
            "transport: stdio\n", "transport: http\n  host: 0.0.0.0\n"
        ),
    )
    validate = _validate(cfg)
    assert validate.returncode == 1, validate.stderr
    assert _error_block(validate.stderr).startswith(
        "refusing to serve an unauthenticated public bind"
    )

    serve = _run_cli("--config", str(cfg), "serve", "--transport", "http")
    assert serve.returncode == 1, serve.stderr
    assert "guaipeca config validate" in serve.stderr
    # serve's error block is the same multi-line message; strip the hint line
    # that follows it, then the two must be byte-identical.
    serve_block = _error_block(serve.stderr).split(
        "\nRun 'guaipeca config validate'", 1
    )[0]
    assert serve_block == _error_block(validate.stderr)


def test_config_validate_reports_all_guard_failures_at_once(tmp_path):
    """Two guard failures (public bind, wildcard origin) appear in one run:
    validate is where an operator sees every problem at once."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        _clean_config_text(docs).replace(
            "transport: stdio\n",
            "transport: http\n"
            "  host: 0.0.0.0\n"
            "  allowed_origins:\n"
            "    - '*'\n",
        ),
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("Error: ") == 2, result.stderr
    assert "refusing to serve an unauthenticated public bind" in result.stderr
    assert "server.allowed_origins entry '*' contains '*'" in result.stderr


def test_bare_config_subcommand_is_an_error():
    """``guaipeca config`` with no subcommand is a usage error, not a crash."""
    result = _run_cli("config")
    assert result.returncode == 2, result.stderr


# ---------------------------------------------------------------------------
# config get
# ---------------------------------------------------------------------------


def test_config_get_server_host(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path, _clean_config_text(docs).replace("transport: stdio\n", "host: 10.1.2.3\n  transport: stdio\n")
    )
    result = _run_cli("--config", str(cfg), "config", "get", "server.host")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "10.1.2.3"


def test_config_get_auth_token_never_printed(tmp_path):
    """Absent token -> null; env-provided token -> hidden, never the secret."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(tmp_path, _clean_config_text(docs))
    plain = _run_cli("--config", str(cfg), "config", "get", "server.auth_token")
    assert plain.returncode == 0, plain.stderr
    assert plain.stdout.strip() == "null"

    secret = "s3cr3t-token-42"
    with_env = _run_cli(
        "--config", str(cfg), "config", "get", "server.auth_token",
        env_overrides={"GUAIPECA_AUTH_TOKEN": secret},
    )
    assert with_env.returncode == 0, with_env.stderr
    assert with_env.stdout.strip() == "(set, value hidden)"
    assert secret not in with_env.stdout + with_env.stderr


def test_config_get_unknown_key_exits_one(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(tmp_path, _clean_config_text(docs))
    for key in ("server.bogus", "corpora", "server", "server.host.extra"):
        result = _run_cli("--config", str(cfg), "config", "get", key)
        assert result.returncode == 1, (key, result.stderr)
        assert f"Error: Unknown config key: {key}" in result.stderr, result.stderr


def test_config_get_mapping_is_refused(tmp_path):
    """Mappings dump nested structure; get refuses them like set does."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(tmp_path, _clean_config_text(docs))
    result = _run_cli("--config", str(cfg), "config", "get", "upload.replace")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: config get supports scalars and lists, not mappings" in result.stderr
    )


def test_config_get_list_value_renders_items(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        _clean_config_text(docs)
        + "upload:\n"
        "  allow:\n"
        "    - docs\n",
    )
    result = _run_cli("--config", str(cfg), "config", "get", "upload.allow")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[docs]"
