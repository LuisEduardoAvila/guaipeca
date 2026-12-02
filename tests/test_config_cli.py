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
        "non-string corpus path",
        lambda: _config_with(corpora=[CorpusConfig(name="docs", path=123)]),
    ),
    (
        "non-string corpus extension",
        lambda: _config_with(
            corpora=[CorpusConfig(name="docs", path="/docs", extensions=[123])]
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
        "non-string indexing.data_dir",
        lambda: _config_with(indexing=IndexingConfig(data_dir=123)),
    ),
    (
        "non-bool upload.auto_index",
        lambda: _config_with(upload=UploadConfig(auto_index="yes")),
    ),
    (
        "non-string upload.allowed_extensions entry",
        lambda: _config_with(
            upload=UploadConfig(allowed_extensions=[123])
        ),
    ),
    (
        "non-positive embedding.dimensions",
        lambda: _config_with(embedding=EmbeddingConfig(dimensions=0)),
    ),
    (
        "non-string embedding.cache_dir",
        lambda: _config_with(embedding=EmbeddingConfig(cache_dir=123)),
    ),
    (
        "string server.port",
        lambda: _config_with(server=ServerConfig(port="8090")),
    ),
    (
        "non-string server.host",
        lambda: _config_with(server=ServerConfig(host=123)),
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


def test_config_validate_reports_every_type_error_at_once(tmp_path):
    """Three independent bad values produce three Error lines in one run.

    A strict load raises on the first and would hide the rest; validate loads
    non-strictly so the report is complete, in the loader's check order.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {docs}\n"
        "    weight: heavy\n"
        "chunking:\n"
        "  max_size: big\n"
        "server:\n"
        "  transport: stdio\n"
        "  port: not-a-port\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("Error: ") == 3, result.stderr
    lines = [line for line in result.stderr.splitlines() if line.startswith("Error: ")]
    assert lines[0].startswith("Error: Corpus 'docs' weight must be a number")
    assert lines[1].startswith("Error: chunking.max_size must be a positive integer")
    assert lines[2].startswith("Error: server.port must be an integer 1-65535")


def test_config_validate_reports_one_message_per_problem(tmp_path):
    """A non-numeric value is one problem, not two: the collector must not
    repeat the message a weaker duplicate check used to add."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {docs}\n"
        "server:\n"
        "  transport: stdio\n"
        "search:\n"
        "  fusion_alpha: not-a-number\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("search.fusion_alpha") == 1, result.stderr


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


def test_serve_config_type_error_is_clean_and_names_validate(tmp_path):
    """A bad value used to traceback out of serve; now it is one Error block
    that names the command which reports the rest."""
    cfg = _write_config(
        tmp_path,
        "chunking:\n"
        "  max_size: not-a-number\n"
        "server:\n"
        "  transport: stdio\n",
    )
    result = _run_cli("--config", str(cfg), "serve", "--transport", "stdio")
    assert result.returncode == 1, result.stderr
    assert "Error: chunking.max_size must be a positive integer" in result.stderr
    assert "guaipeca config validate" in result.stderr
    assert "Traceback" not in result.stderr


def test_serve_yaml_syntax_error_is_clean_and_names_validate(tmp_path):
    cfg = _write_config(tmp_path, "server: [unclosed\n")
    result = _run_cli("--config", str(cfg), "serve", "--transport", "stdio")
    assert result.returncode == 1, result.stderr
    assert "Error: invalid YAML in" in result.stderr
    assert "guaipeca config validate" in result.stderr
    assert "Traceback" not in result.stderr


def test_config_validate_type_error_skips_the_guards(tmp_path):
    """A type-invalid config gets the type errors and nothing after: serve
    would have died in the load, earlier, so the guard messages (public bind,
    bad origins) would never have been reached - and the guards must not run
    on values their type check has already refused."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        _clean_config_text(docs).replace(
            "transport: stdio\n",
            "transport: http\n"
            "  host: 0.0.0.0\n"
            "  allowed_origins: 123\n",
        ),
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("Error: ") == 1, result.stderr
    assert (
        "Error: server.allowed_origins must be a list of strings or null, got: 123"
        in result.stderr
    )
    # The guard that the type-invalid config would also trip must not run.
    assert "refusing to serve an unauthenticated public bind" not in result.stderr
    assert "Traceback" not in result.stderr


def test_config_validate_non_string_host_is_a_type_error(tmp_path):
    """server.host has no type check at all, so a numeric host reached the
    bind-exposure guard and crashed it; it is a type error like any other."""
    docs = tmp_path / "docs"
    docs.mkdir()
    cfg = _write_config(
        tmp_path,
        _clean_config_text(docs).replace("transport: stdio\n", "transport: http\n  host: 123\n"),
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert "Error: server.host must be a string, got: 123" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "corpora:\n  - name: docs\n    path: 123\n",
            "corpora[docs].path must be a string, got: 123",
        ),
        (
            "corpora:\n  - name: docs\n    path: /docs\n    extensions: [123]\n",
            "corpora[docs].extensions must be a list of strings, got: [123]",
        ),
        (
            "embedding:\n  cache_dir: 123\n",
            "embedding.cache_dir must be a string, got: 123",
        ),
        (
            "indexing:\n  data_dir: 123\n",
            "indexing.data_dir must be a string, got: 123",
        ),
        (
            ("corpora:\n  - name: docs\n    path: /docs\n"
             "upload:\n  allowed_extensions: [123]\n"),
            "upload.allowed_extensions must be a list of strings, got: [123]",
        ),
    ],
    ids=[
        "int-corpus-path",
        "int-corpus-extension",
        "int-embedding-cache-dir",
        "int-indexing-data-dir",
        "int-upload-allowed-extensions",
    ],
)
def test_config_validate_non_string_path_and_list_fields_are_clean(
    tmp_path, text, expected
):
    """These fields are dereferenced in __post_init__ during the load
    (expanduser, ext.startswith), so a bad value used to escape validate as
    a TypeError/AttributeError traceback before any check ran. They are type
    errors now, reported like every other bad value."""
    cfg = _write_config(tmp_path, text + "server:\n  host: 127.0.0.1\n")
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert f"Error: {expected}" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr


def test_serve_non_string_corpus_path_matches_validate(tmp_path):
    """validate and serve agree on a non-string corpus path: serve's strict
    load raises the same first error validate reports, with the usual hint
    - where a TypeError out of expanduser used to be."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: 123\n"
        "server:\n"
        "  transport: stdio\n",
    )
    validate = _validate(cfg)
    assert validate.returncode == 1, validate.stderr
    assert "Error: corpora[docs].path must be a string, got: 123" in validate.stderr

    serve = _run_cli("--config", str(cfg), "serve", "--transport", "stdio")
    assert serve.returncode == 1, serve.stderr
    assert "Error: corpora[docs].path must be a string, got: 123" in serve.stderr
    assert "guaipeca config validate" in serve.stderr
    assert "Traceback" not in serve.stderr


def test_serve_non_string_host_matches_validate(tmp_path):
    """validate and serve agree on a non-string host: serve's strict load
    raises the same first error validate reports, cleanly."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: http\n"
        "  host: 123\n",
    )
    validate = _validate(cfg)
    assert validate.returncode == 1, validate.stderr
    assert "Error: server.host must be a string, got: 123" in validate.stderr

    serve = _run_cli("--config", str(cfg), "serve", "--transport", "http")
    assert serve.returncode == 1, serve.stderr
    assert "Error: server.host must be a string, got: 123" in serve.stderr
    assert "guaipeca config validate" in serve.stderr
    assert "Traceback" not in serve.stderr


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


@pytest.mark.parametrize(
    "corpora,expected",
    [
        ("{a: b}", "corpora must be a list of corpus mappings"),
        ('"x"', "corpora must be a list of corpus mappings"),
        ("null", "corpora must be a list of corpus mappings"),
        ("[just-a-string]", "corpora entry must be a mapping"),
    ],
    ids=["mapping", "string", "null", "string-entry"],
)
def test_loader_refuses_non_mapping_corpora(tmp_path, corpora, expected):
    """A corpora section that is not a list of mappings used to crash the
    loader (c.get('name') on a str); it is a clean ValueError like the other
    structural problems the loader refuses."""
    cfg = _write_config(tmp_path, f"corpora: {corpora}\n")
    with pytest.raises(ValueError) as exc:
        GuaipecaConfig.from_yaml(str(cfg))
    assert expected in str(exc.value), str(exc.value)


def test_config_validate_non_mapping_corpora_is_clean(tmp_path):
    for text in (
        "corpora: {a: b}\nserver:\n  transport: stdio\n",
        'corpora: "x"\nserver:\n  transport: stdio\n',
    ):
        cfg = _write_config(tmp_path, text)
        result = _validate(cfg)
        assert result.returncode == 1, result.stderr
        assert "Error: corpora" in result.stderr, result.stderr
        assert "Traceback" not in result.stderr


def test_config_get_non_mapping_corpora_is_clean(tmp_path):
    cfg = _write_config(tmp_path, "corpora: \"x\"\n")
    result = _run_cli("--config", str(cfg), "config", "get", "server.host")
    assert result.returncode == 1, result.stderr
    assert "Error: corpora must be a list of corpus mappings" in result.stderr
    assert "Traceback" not in result.stderr


def test_config_set_non_mapping_corpora_is_clean_and_leaves_file(tmp_path):
    cfg = _write_config(tmp_path, "corpora: \"x\"\n")
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 1, result.stderr
    assert "Error: corpora must be a list of corpus mappings" in result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before


def test_serve_non_mapping_corpora_is_clean_and_names_validate(tmp_path):
    """serve gains a clean error for this case only: the same ValueError the
    loader raises, with the usual validate hint, where a traceback used to be."""
    cfg = _write_config(tmp_path, "corpora: {a: b}\n")
    result = _run_cli("--config", str(cfg), "serve", "--transport", "stdio")
    assert result.returncode == 1, result.stderr
    assert "Error: corpora must be a list of corpus mappings" in result.stderr
    assert "guaipeca config validate" in result.stderr
    assert "Traceback" not in result.stderr


def test_bare_config_subcommand_is_an_error():
    """``guaipeca config`` with no subcommand is a usage error, not a crash."""
    result = _run_cli("config")
    assert result.returncode == 2, result.stderr


def test_config_validate_yaml_syntax_error_is_clean(tmp_path):
    """Unparseable YAML exits 1 with a clean Error line, not a traceback from
    inside the parser - serve points operators at validate, so the command it
    names must be the one that does not crash."""
    cfg = _write_config(tmp_path, "server: [unclosed\n")
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert "Error: invalid YAML in" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "text,missing_key",
    [
        ("corpora:\n  - name: docs\n", "'path'"),
        ("corpora:\n  - path: /docs\n", "'name'"),
    ],
    ids=["corpus-missing-path", "corpus-missing-name"],
)
def test_config_validate_corpus_missing_required_key_is_clean(
    tmp_path, text, missing_key
):
    """A corpus entry missing 'name' or 'path' used to traceback out of
    validate (KeyError from from_yaml); serve and get already refuse it with
    one Error line, and validate must agree - it is the command serve points
    at, so it cannot be the one that crashes on the very config it names."""
    cfg = _write_config(tmp_path, text + "server:\n  host: 127.0.0.1\n")
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert (
        f"Error: corpora entry is missing the required key {missing_key}"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "path_text,expected",
    [
        ("path:", "corpora[docs].path must be a string, got: None"),
        ("path: 1.5", "corpora[docs].path must be a string, got: 1.5"),
    ],
    ids=["null-corpus-path", "float-corpus-path"],
)
def test_config_validate_null_or_float_corpus_path_is_clean(
    tmp_path, path_text, expected
):
    """A null or float corpus path used to traceback out of validate: the
    type error printed first, then os.path.isdir(None) raised TypeError in
    the warning pass that follows it. The type error is the one line; the
    existence check skips paths that are not strings."""
    cfg = _write_config(
        tmp_path,
        f"corpora:\n  - name: docs\n    {path_text}\n"
        "server:\n  host: 127.0.0.1\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert f"Error: {expected}" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr
    assert "TypeError" not in result.stderr


def test_config_validate_reports_every_failure_past_a_load_time_error(tmp_path):
    """upload.max_file_size: 0 used to stop the load before any type check
    ran, so the fusion_alpha and port errors never printed. validate loads
    non-strictly, so every failure appears in one run."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  port: '8090'\n"
        "upload:\n"
        "  max_file_size: 0\n"
        "search:\n"
        "  fusion_alpha: 2\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("Error: ") == 3, result.stderr
    assert (
        "Error: upload.max_file_size must be a positive integer, got: 0"
        in result.stderr
    ), result.stderr
    assert (
        "Error: server.port must be an integer 1-65535, got: '8090'"
        in result.stderr
    ), result.stderr
    assert (
        "Error: search.fusion_alpha must be a number in [0, 1], got: 2"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr


def test_config_validate_reports_structural_error_with_type_errors(tmp_path):
    """A structural problem (a corpus entry missing 'path') used to end the
    run: the type errors after it never printed. Both appear in one run now,
    structural first - the order the load hit them."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "server:\n"
        "  port: '8090'\n",
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert result.stderr.count("Error: ") == 2, result.stderr
    assert (
        "Error: corpora entry is missing the required key 'path'"
        in result.stderr
    ), result.stderr
    assert (
        "Error: server.port must be an integer 1-65535, got: '8090'"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr


def test_config_validate_non_mapping_upload_is_clean(tmp_path):
    """upload: foo used to AttributeError out of the load (upl.get on a
    string) before any check ran; it is a clean structural error now."""
    cfg = _write_config(tmp_path, "upload: foo\n")
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert "Error: upload must be a mapping, got: 'foo'" in result.stderr, (
        result.stderr
    )
    assert "Traceback" not in result.stderr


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


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "server:\n  port: '8090'\n",
            "Error: server.port must be an integer 1-65535, got: '8090'",
        ),
        ("server: [unclosed\n", "Error: invalid YAML in"),
        ("", "Error: Empty config file"),
        ("corpora:\n  - path: /docs\n", "Error: corpora entry is missing the required key"),
    ],
    ids=["type-error", "yaml-syntax-error", "empty-file", "corpus-missing-name"],
)
def test_config_get_unloadable_config_is_clean(tmp_path, text, expected):
    """get loads through _load_config like every other command, so a config
    that fails to load is a clean Error line and exit 1 - never a traceback
    (the README promises get prints one value, not a stack)."""
    cfg = _write_config(tmp_path, text)
    result = _run_cli("--config", str(cfg), "config", "get", "server.host")
    assert result.returncode == 1, result.stderr
    assert expected in result.stderr, result.stderr
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------------------
# config set
# ---------------------------------------------------------------------------

# Mirrors the bundled sample's shape: comments, inline trailing comments, a
# block list, a flow list, and the commented auth_token example line. Every
# byte except the edited line must survive a set.
SET_FIXTURE = (
    "# Guaipeca - Lightweight Configurable RAG MCP Server\n"
    "# \n"
    "\n"
    "corpora:\n"
    "  # One corpus to start with: change `path` to a folder that exists\n"
    "  - name: docs\n"
    "    path: /path/to/your/docs\n"
    "    extensions: [.md, .txt]\n"
    "\n"
    "# Chunking configuration\n"
    "chunking:\n"
    "  max_size: 2000                 # max chunk size in characters\n"
    "  overlap: 200                    # overlap between consecutive chunks\n"
    "\n"
    "# Indexing configuration\n"
    "indexing:\n"
    "  data_dir: ~/.guaipeca/data     # where FAISS indexes are stored\n"
    "  exclude_dirs:                  # directories to skip\n"
    "    - node_modules\n"
    "    - .git\n"
    "\n"
    "# MCP Server configuration\n"
    "server:\n"
    "  transport: both                # stdio | http | both\n"
    "  port: 8090                     # HTTP port (if http or both)\n"
    "  host: 127.0.0.1                # HTTP bind address\n"
    "  # auth_token: <your-secret-token>  # Optional: set to require Bearer token auth on HTTP\n"
    "\n"
    "# Upload configuration\n"
    "upload:\n"
    "  allow: []                        # list of corpus names that accept uploads\n"
    "  allowed_extensions:              # file extensions permitted for upload\n"
    "    - .md\n"
    "    - .txt\n"
    "  auto_index: true                 # index the corpus automatically after upload\n"
    "\n"
    "# Search configuration\n"
    "search:\n"
    "  hybrid: true                     # Enable BM25 + FAISS search\n"
    "  rrf_k: 60                        # RRF constant\n"
    "  fusion_alpha: 0.3                 # Score-vs-rank blend\n"
)


def _set(
    cfg: Path,
    key: str,
    value: str,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    return _run_cli(
        "--config", str(cfg), "config", "set", key, value, env_overrides=env_overrides
    )


def _changed_lines(before: bytes, after: bytes) -> list[tuple[str, str]]:
    b = before.decode("utf-8").splitlines(keepends=True)
    a = after.decode("utf-8").splitlines(keepends=True)
    assert len(b) == len(a), (len(b), len(a))
    return [(x, y) for x, y in zip(b, a) if x != y]


def test_config_set_preserves_every_unchanged_byte(tmp_path):
    """Only the target line changes; comments, spacing and layout survive,
    including the inline trailing comment on the edited line."""
    cfg = _write_config(tmp_path, SET_FIXTURE)
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Wrote {cfg}: server.port = 9090"

    after = cfg.read_bytes()
    changed = _changed_lines(before, after)
    assert len(changed) == 1, changed
    old, new = changed[0]
    assert old == "  port: 8090                     # HTTP port (if http or both)\n"
    # Same-width value: every byte except the value itself is unchanged, so
    # the comment stays in its column.
    assert new == old.replace("8090", "9090")

    import yaml as _yaml

    assert _yaml.safe_load(after.decode("utf-8"))["server"]["port"] == 9090


def test_config_set_absent_key_inserted_in_right_section(tmp_path):
    """An absent key is inserted inside its section, not appended to the file."""
    fixture = SET_FIXTURE.replace(
        "  host: 127.0.0.1                # HTTP bind address\n", ""
    )
    cfg = _write_config(tmp_path, fixture)
    # A loopback value: set applies serve's bind guard, and a public bind
    # the file does not authenticate is not written (the insertion this
    # test pins is independent of the address).
    result = _set(cfg, "server.host", "127.0.0.1")
    assert result.returncode == 0, result.stderr

    before = fixture.splitlines(keepends=True)
    after = cfg.read_text(encoding="utf-8").splitlines(keepends=True)
    assert len(after) == len(before) + 1
    # Inserted after the section's last non-blank line (the commented
    # auth_token example), still before the upload section.
    insert_at = next(
        i for i, line in enumerate(before) if line.startswith("  # auth_token:")
    ) + 1
    assert after[insert_at] == "  host: 127.0.0.1\n"
    assert after[:insert_at] == before[:insert_at]
    assert after[insert_at + 1 :] == before[insert_at:]


def test_config_set_uncomments_example_line(tmp_path):
    """The commented auth_token example becomes the live line, keeping its
    trailing comment; the secret never appears on stdout."""
    cfg = _write_config(tmp_path, SET_FIXTURE)
    before = cfg.read_bytes()
    result = _set(cfg, "server.auth_token", "my-secret-token-123")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Wrote {cfg}: server.auth_token = (value hidden)"
    assert "my-secret-token-123" not in result.stdout

    changed = _changed_lines(before, cfg.read_bytes())
    assert len(changed) == 1, changed
    old, new = changed[0]
    assert old == (
        "  # auth_token: <your-secret-token>  "
        "# Optional: set to require Bearer token auth on HTTP\n"
    )
    assert new == (
        "  auth_token: my-secret-token-123  "
        "# Optional: set to require Bearer token auth on HTTP\n"
    )

    import yaml as _yaml

    assert (
        _yaml.safe_load(cfg.read_text(encoding="utf-8"))["server"]["auth_token"]
        == "my-secret-token-123"
    )


def test_config_set_invalid_value_leaves_file_byte_identical(tmp_path):
    """A value that fails validation is refused: exit 1, file untouched, no
    temp file left behind."""
    cfg = _write_config(tmp_path, SET_FIXTURE)
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "not-a-number")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: server.port must be an integer 1-65535, got: 'not-a-number'"
        in result.stderr
    )
    assert cfg.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["guaipeca.yaml"]

    # A value the file structure rejects (scalar for a mapping key) is refused
    # the same way.
    result = _set(cfg, "upload.replace", "true")
    assert result.returncode == 1, result.stderr
    assert "upload.replace must be a mapping" in result.stderr
    assert cfg.read_bytes() == before


def test_config_set_refuses_block_values_and_mappings(tmp_path):
    """Block-valued keys and mapping values are refused before any write."""
    cfg = _write_config(tmp_path, SET_FIXTURE)
    before = cfg.read_bytes()

    result = _set(cfg, "indexing.exclude_dirs", "node_modules")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: indexing.exclude_dirs holds a block value; edit the file directly"
        in result.stderr
    )
    assert cfg.read_bytes() == before

    result = _set(cfg, "corpora", "docs")
    assert result.returncode == 1, result.stderr
    assert "Error: corpora holds a block value; edit the file directly" in result.stderr

    result = _set(cfg, "upload.replace", "{docs: true}")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: config set supports scalars and lists, not mappings" in result.stderr
    )
    assert cfg.read_bytes() == before

    result = _set(cfg, "server.bogus", "x")
    assert result.returncode == 1, result.stderr
    assert "Error: Unknown config key: server.bogus" in result.stderr
    assert cfg.read_bytes() == before


def test_config_set_inline_list_value(tmp_path):
    """Inline list values are written in place, comment preserved."""
    cfg = _write_config(tmp_path, SET_FIXTURE)
    before = cfg.read_bytes()
    result = _set(cfg, "upload.allow", "[docs]")
    assert result.returncode == 0, result.stderr
    changed = _changed_lines(before, cfg.read_bytes())
    assert len(changed) == 1, changed
    old, new = changed[0]
    assert old == (
        "  allow: []                        # list of corpus names that accept uploads\n"
    )
    # The value grew from "[]" to "[docs]", so the comment cannot keep its
    # column unless the gap shrinks: it stays anchored at the same index.
    assert new.startswith("  allow: [docs]")
    assert new.index("#") == old.index("#"), (old, new)

    import yaml as _yaml

    assert _yaml.safe_load(cfg.read_text(encoding="utf-8"))["upload"]["allow"] == [
        "docs"
    ]


def test_config_set_missing_section_appended(tmp_path):
    """A file without the section gets the section appended at the end."""
    fixture = SET_FIXTURE.split("# Search configuration\n")[0]
    cfg = _write_config(tmp_path, fixture)
    result = _set(cfg, "search.rrf_k", "60")
    assert result.returncode == 0, result.stderr

    after = cfg.read_text(encoding="utf-8").splitlines(keepends=True)
    assert after[-3:] == ["\n", "search:\n", "  rrf_k: 60\n"]
    assert after[:-3] == fixture.splitlines(keepends=True)


def test_config_set_preserves_crlf_line_endings(tmp_path):
    """A CRLF file stays CRLF, including on the edited line."""
    fixture = "server:\r\n  transport: http\r\n  port: 8090\r\n"
    cfg = _write_config(tmp_path, fixture)
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert cfg.read_bytes() == b"server:\r\n  transport: http\r\n  port: 9090\r\n"


def test_config_set_yaml_syntax_error_is_clean_and_leaves_file(tmp_path):
    """A set on an unparseable file is refused before any write: clean Error
    line, exit 1, file byte-identical - no parser traceback."""
    cfg = _write_config(tmp_path, "server: [unclosed\n")
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 1, result.stderr
    assert "Error: invalid YAML in" in result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before


@pytest.mark.parametrize(
    "text,missing_key",
    [
        ("corpora:\n  - name: docs\n", "'path'"),
        ("corpora:\n  - path: /docs\n", "'name'"),
    ],
    ids=["corpus-missing-path", "corpus-missing-name"],
)
def test_config_set_corpus_missing_required_key_is_clean_and_leaves_file(
    tmp_path, text, missing_key
):
    """The load-first gate (read_config_for_edit) runs from_yaml, so a corpus
    entry missing a required key used to traceback out of set; it is refused
    like any other unloadable file: clean Error line, exit 1, file untouched."""
    cfg = _write_config(tmp_path, text + "server:\n  host: 127.0.0.1\n")
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 1, result.stderr
    assert (
        f"Error: corpora entry is missing the required key {missing_key}"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before


def test_config_set_flow_mapping_section_is_refused_and_leaves_file(tmp_path):
    """A section written as a flow mapping is invisible to the block-style
    key search: "section absent" appended a second top-level server: block,
    and PyYAML's last-wins rule silently discarded the flow values - the
    write reported success, the new port won, and transport fell back to the
    default. set refuses the file instead."""
    cfg = _write_config(
        tmp_path,
        "server: {transport: http, port: 8080, host: 127.0.0.1}\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: server holds a flow value; edit the file directly"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before

    # The flow values are intact: what get reads is still what the file says.
    get = _run_cli("--config", str(cfg), "config", "get", "server.transport")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "http"


def test_config_set_key_below_column_zero_comment_replaces_not_duplicates(
    tmp_path
):
    """The section span used to end at the first column-0 line, comment
    included, so a key below the comment was outside the span: set inserted
    a duplicate key, reported success, and the old value won. A column-0
    comment no longer ends the span while indented content follows it."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "# transport: stdio | http | both\n"
        "  transport: stdio\n"
        "  port: 8090\n",
    )
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    # Exactly one port: line - the old one replaced in place, not a second
    # key inserted. (A substring count would also hit "transport:", so
    # compare the lines.)
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server:",
        "# transport: stdio | http | both",
        "  transport: stdio",
        "  port: 9090",
    ]

    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "9090"


def test_config_set_absent_key_below_column_zero_comment_inserts_in_section(
    tmp_path
):
    """The insert path must see the same span: an absent key below a
    column-0 comment is inserted inside the section, after its last content
    line - not duplicated against a line the span stopped before."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "# transport: stdio | http | both\n"
        "  transport: stdio\n"
        "search:\n"
        "  hybrid: true\n",
    )
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "server:",
        "# transport: stdio | http | both",
        "  transport: stdio",
        "  port: 9090",
        "search:",
        "  hybrid: true",
    ]


# ---------------------------------------------------------------------------
# C2/C3: set never writes a file the loader would misread
# ---------------------------------------------------------------------------


def test_config_set_quoted_section_header_edits_in_place(tmp_path):
    """A quoted section header ("server":) is the same section YAML compares
    by key value: the old block-style search missed it, treated the section
    as absent, and appended a second top-level server: block whose values
    the loader kept over the quoted one's - while the quoted block stayed in
    the file, dead. set must find the live occurrence and edit it, keeping
    the header's bytes."""
    cfg = _write_config(
        tmp_path,
        'corpora:\n'
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        '"server":\n'
        "  port: 8090\n",
    )
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "corpora:",
        "  - name: docs",
        "    path: /no/such/corpus",
        '"server":',
        "  port: 9090",
    ]
    get = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert get.returncode == 0, get.stderr
    assert get.stdout.strip() == "9090"


def test_config_set_single_quoted_section_header_edits_in_place(tmp_path):
    cfg = _write_config(tmp_path, "server:\n  port: 8090\n".replace("server:", "'server':"))
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert cfg.read_text(encoding="utf-8").splitlines() == [
        "'server':",
        "  port: 9090",
    ]


def test_config_set_duplicate_top_level_section_refused(tmp_path):
    """Two top-level server: blocks: the loader keeps only the last one, so
    editing a key the first block holds would patch a dead line. set refuses
    the file with a named error instead of choosing."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  port: 8090\n"
        "  host: 127.0.0.1\n"
        "server:\n"
        "  port: 9999\n",
    )
    before = cfg.read_bytes()
    for key, value in (("server.port", "9090"), ("server.host", "10.0.0.5")):
        result = _set(cfg, key, value)
        assert result.returncode == 1, (key, result.stderr)
        assert "top-level server sections" in result.stderr, result.stderr
        assert "Traceback" not in result.stderr
        assert cfg.read_bytes() == before


def test_config_set_duplicate_key_in_section_refused(tmp_path):
    """A duplicate auth_token inside the section: the old code edited the
    first line, the loader kept the second, and the write reported success
    for a value that never took effect. A duplicate of any key in the
    section is refused: the file carries a value the loader ignores, and a
    one-line editor cannot repair it."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  auth_token: abc\n"
        "  auth_token: def\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.auth_token", "newtok")
    assert result.returncode == 1, result.stderr
    assert "server.auth_token appears 2 times" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before

    # A duplicate of a key the edit does not target is the same state:
    # writing host next to a duplicate port would leave a value the loader
    # ignores, so it is refused too.
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  port: 8090\n"
        "  port: 9999\n"
        "  host: 127.0.0.1\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.host", "10.0.0.5")
    assert result.returncode == 1, result.stderr
    assert "server.port appears 2 times" in result.stderr, result.stderr
    assert cfg.read_bytes() == before


def test_config_set_block_scalar_target_refused(tmp_path):
    """A block-scalar value (host: |) continues on the following lines: the
    old code replaced the header line and orphaned the block's content,
    which the parser then folded into the new value - the write reported
    success for a value the loader read as something else. Refuse it like
    any other block value."""
    cfg = _write_config(
        tmp_path,
        "server:\n"
        "  host: |\n"
        "    127.0.0.1\n",
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.host", "10.0.0.5")
    assert result.returncode == 1, result.stderr
    assert (
        "Error: server.host holds a block value; edit the file directly"
        in result.stderr
    ), result.stderr
    assert "Traceback" not in result.stderr
    assert cfg.read_bytes() == before

    for header in ("|-", "|+", ">-", "|2"):
        cfg = _write_config(
            tmp_path, f"server:\n  host: {header}\n    127.0.0.1\n"
        )
        before = cfg.read_bytes()
        result = _set(cfg, "server.host", "10.0.0.5")
        assert result.returncode == 1, (header, result.stderr)
        assert "holds a block value" in result.stderr, (header, result.stderr)
        assert cfg.read_bytes() == before


def test_config_set_section_holding_a_scalar_refused(tmp_path):
    """A section written as an inline value (server: 5) is not a section the
    editor can address: treating it as absent would append a second
    top-level server block, and PyYAML's last-wins rule would keep the
    append over the line the loader ignores. Refuse it, like the flow case,
    and name the shape."""
    for line in ("server: 5\n", "server: 5  # a note\n", '"server": 5\n'):
        cfg = _write_config(tmp_path, line)
        before = cfg.read_bytes()
        result = _set(cfg, "server.port", "9090")
        assert result.returncode == 1, (line, result.stderr)
        assert "server holds a scalar value" in result.stderr, result.stderr
        assert "Traceback" not in result.stderr, result.stderr
        assert cfg.read_bytes() == before


def test_config_set_no_trailing_newline_not_glued_into_comment(tmp_path):
    """A file without a final newline whose last line is a trailing comment:
    the insert path used to splice the new key directly onto that line. The
    new key must start on its own line and the file must keep having no
    final newline."""
    # A loopback value: the file carries no token, and set applies serve's
    # bind guard, so a public address would be refused before the edit.
    cfg = _write_config(tmp_path, "server:\n  port: 8090  # comment")
    result = _set(cfg, "server.host", "127.0.0.1")
    assert result.returncode == 0, result.stderr
    assert cfg.read_bytes() == b"server:\n  port: 8090  # comment\n  host: 127.0.0.1"
    assert not cfg.read_bytes().endswith(b"\n")

    # Replacing an existing key on such a file must not gain a newline either.
    cfg = _write_config(tmp_path, "server:\n  port: 8090  # comment")
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 0, result.stderr
    assert cfg.read_bytes() == b"server:\n  port: 9090  # comment"


def test_config_set_missing_section_appended_keeps_missing_final_newline(
    tmp_path
):
    """Appending an absent section to a file without a final newline keeps
    the final-newline state: the separator the new section needs is added,
    but no newline is appended after the last line."""
    cfg = _write_config(tmp_path, "server:\n  port: 8090")
    result = _set(cfg, "search.rrf_k", "60")
    assert result.returncode == 0, result.stderr
    assert (
        cfg.read_bytes()
        == b"server:\n  port: 8090\n\nsearch:\n  rrf_k: 60"
    )


# ---------------------------------------------------------------------------
# C5: no command tracebacks on the shapes a user can hand it
# ---------------------------------------------------------------------------
#
# Each shape below used to escape a command as a TypeError/AttributeError:
# a section given as a scalar or list (the field loop iterated it), a
# top-level scalar or list (the loader called .get on it), and a corpus
# whose name is a list (the duplicate-name set hashed it in validate()).


C5_SHAPES = [
    ("server: 5\n", "server"),
    ("server:\n  - port: 8090\n", "server"),
    ("chunking: 5\n", "chunking"),
    ("just a plain string\n", "top-level"),
    ("- a\n- b\n", "top-level"),
    ("corpora:\n  - name: [a, b]\n    path: /no/such/corpus\n", "corpora"),
]


@pytest.mark.parametrize(
    "text,section", C5_SHAPES, ids=[s for _, s in C5_SHAPES]
)
def test_validate_never_tracebacks_on_bad_shapes(tmp_path, text, section):
    """validate reports a clean Error line and exits 1 on every shape: no
    traceback from inside the loader, no partial report."""
    cfg = _write_config(tmp_path, text)
    result = _validate(cfg)
    assert result.returncode == 1, (result.stderr)
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr


def test_validate_bad_shape_names_the_problem(tmp_path):
    """The Error line names the offending section, so the operator knows
    which line to fix."""
    for text, expected in (
        ("server: 5\n", "Error: server must be a mapping, got: 5"),
        ("server:\n  - port: 8090\n", "Error: server must be a mapping"),
        ("chunking: 5\n", "Error: chunking must be a mapping, got: 5"),
        ("just a plain string\n", "Error: Top-level config must be a mapping"),
        ("- a\n- b\n", "Error: Top-level config must be a mapping"),
    ):
        cfg = _write_config(tmp_path, text)
        result = _validate(cfg)
        assert result.returncode == 1, result.stderr
        assert expected in result.stderr, (text, result.stderr)


def test_validate_list_corpus_name_is_a_type_error(tmp_path):
    """A corpus name that is not a string cannot be looked up by any tool;
    it is a type error like any other, and validate() must not hash it into
    the duplicate-name set."""
    cfg = _write_config(
        tmp_path, "corpora:\n  - name: [a, b]\n    path: /no/such/corpus\n"
    )
    result = _validate(cfg)
    assert result.returncode == 1, result.stderr
    assert "Error: corpora" in result.stderr, result.stderr
    assert ".name must be a string" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr


@pytest.mark.parametrize(
    "text,section", C5_SHAPES, ids=[s for _, s in C5_SHAPES]
)
def test_get_never_tracebacks_on_bad_shapes(tmp_path, text, section):
    cfg = _write_config(tmp_path, text)
    result = _run_cli("--config", str(cfg), "config", "get", "server.port")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr


@pytest.mark.parametrize(
    "text,section", C5_SHAPES, ids=[s for _, s in C5_SHAPES]
)
def test_set_never_tracebacks_on_bad_shapes_and_leaves_file(
    tmp_path, text, section
):
    cfg = _write_config(tmp_path, text)
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "9090")
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr
    assert cfg.read_bytes() == before


@pytest.mark.parametrize(
    "text,section", C5_SHAPES, ids=[s for _, s in C5_SHAPES]
)
def test_serve_never_tracebacks_on_bad_shapes(tmp_path, text, section):
    cfg = _write_config(tmp_path, text)
    result = _run_cli(
        "--config", str(cfg), "serve", "--transport", "stdio"
    )
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Error:" in result.stderr, result.stderr
    assert "guaipeca config validate" in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# C4/C1/C6: set reports success only for a value that takes effect
# ---------------------------------------------------------------------------
#
# The gate and the post-write check must judge the file exactly as written,
# the way serve would run it in a clean environment: a strict load before
# editing is a gate that refuses to repair the file (a string port is a type
# error serve trips on, and set must be able to fix exactly those), and a
# post-write check that honours GUAIPECA_AUTH_TOKEN would let set write a
# tokenless public bind that serve in a clean environment refuses.


def test_config_set_repairs_a_value_validate_refuses(tmp_path):
    """The gate before editing is lenient: a strict load raises on the
    string port before set could ever repair it. The repair succeeds, and
    the result loads strict - the written value is the effective value."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        '  port: "8090"\n',
    )
    assert _validate(cfg).returncode == 1
    result = _set(cfg, "server.port", "8091")
    assert result.returncode == 0, result.stderr
    assert "port: 8091" in cfg.read_text(encoding="utf-8")
    assert "Wrote" in result.stdout
    after = _validate(cfg)
    assert after.returncode == 0, after.stderr


def test_config_set_tokenless_public_bind_refused_with_and_without_env(tmp_path):
    """set applies serve's bind guard to the file as written: a public bind
    with no token in the file is not written, whether or not the calling
    shell carries GUAIPECA_AUTH_TOKEN - the env token is not the file's, and
    serve in a clean environment would refuse exactly this file."""
    text = (
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n"
    )
    for env in (None, {"GUAIPECA_AUTH_TOKEN": "envtok"}):
        cfg = _write_config(tmp_path, text)
        before = cfg.read_bytes()
        result = _set(cfg, "server.port", "8091", env_overrides=env)
        assert result.returncode == 1, (env, result.stderr)
        assert "refusing to serve an unauthenticated public bind" in result.stderr, result.stderr
        assert "Traceback" not in result.stderr, result.stderr
        assert "Wrote" not in result.stdout
        assert cfg.read_bytes() == before


def test_config_set_wildcard_origin_refused(tmp_path):
    """The same applies to serve's origin guard: a wildcard entry is a
    misconfiguration that would be silent at runtime, so set does not write
    it."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: http\n"
        '  allowed_origins:\n'
        '    - "*"\n',
    )
    before = cfg.read_bytes()
    result = _set(cfg, "server.port", "8091")
    assert result.returncode == 1, result.stderr
    assert "contains '*'" in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "Wrote" not in result.stdout
    assert cfg.read_bytes() == before


def test_config_set_public_bind_with_token_in_file_succeeds(tmp_path):
    """The guard is on the file's own token, not on the environment's: a
    public bind the file authenticates is a legitimate configuration, and
    set must not start refusing it."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: http\n"
        "  host: 0.0.0.0\n"
        "  port: 8090\n"
        "  auth_token: filetok123\n",
    )
    result = _set(cfg, "server.port", "8091")
    assert result.returncode == 0, result.stderr
    assert "port: 8091" in cfg.read_text(encoding="utf-8")
    assert "Wrote" in result.stdout


def test_config_set_env_token_does_not_mask_written_value(tmp_path):
    """The post-write check loads the file as written: with
    GUAIPECA_AUTH_TOKEN in the shell, a write of server.auth_token must
    still be judged against the file's value, not the env's."""
    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  auth_token: filetok123\n",
    )
    result = _set(
        cfg, "server.auth_token", "newtok456",
        env_overrides={"GUAIPECA_AUTH_TOKEN": "envtok"},
    )
    assert result.returncode == 0, result.stderr
    assert "auth_token: newtok456" in cfg.read_text(encoding="utf-8")
    assert "(value hidden)" in result.stdout


def test_write_config_value_refuses_when_written_value_not_effective(
    tmp_path, monkeypatch
):
    """C1 as a backstop: whatever the editor produced, success is reported
    only if the written value is the one the file reads back. A file the
    loader reads differently (a second server block wins by last-wins) is
    refused, and the original file is left byte-identical."""
    from guaipeca import config_tool

    cfg = _write_config(tmp_path, "server:\n  port: 8090\n")
    before = cfg.read_bytes()

    def divergent_editor(text, section, key, value):
        return text + "server:\n  port: 9999\n"

    monkeypatch.setattr(config_tool, "set_value_in_text", divergent_editor)
    with pytest.raises(ValueError) as exc:
        config_tool.write_config_value(str(cfg), "server", "port", 9091)
    assert "9999" in str(exc.value)
    assert "9091" in str(exc.value)
    assert cfg.read_bytes() == before


def test_validate_does_not_announce_unauthenticated_loopback(
    tmp_path, caplog
):
    """validate reports; it does not perform serve's announcement. The
    unauthenticated-loopback warning is a start-of-service statement, and
    the _BIND_ANNOUNCED flag it sets is process state serve owns: a
    validator that set it would silence serve's own warning in the same
    process, and the line on the operator's stderr would claim a service is
    running that the validator only checked."""
    import logging

    from guaipeca.config_tool import collect_failures
    from guaipeca.mcp_sdk import http as http_mod

    cfg = _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: docs\n"
        "    path: /no/such/corpus\n"
        "server:\n"
        "  transport: http\n",
    )
    # CLI level: the announcement line must not reach the operator's stderr.
    result = _validate(cfg)
    assert result.returncode == 0, result.stderr
    assert "serving without authentication" not in result.stderr, result.stderr

    # Library level: collect_failures neither logs the announcement nor
    # flips the process-wide flag.
    config = GuaipecaConfig.from_yaml(str(cfg), strict=False)
    http_mod._BIND_ANNOUNCED = False
    with caplog.at_level(logging.WARNING, logger="guaipeca.mcp_sdk.http"):
        failures = collect_failures(config)
    assert failures == []
    assert not any(
        "serving without authentication" in r.message for r in caplog.records
    )
    assert http_mod._BIND_ANNOUNCED is False
