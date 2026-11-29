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
