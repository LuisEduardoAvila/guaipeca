"""Contracts for ``GuaipecaConfig.type_errors()`` (issue #71).

``type_errors()`` is the aggregate form of the old single-raise
``_validate_types()``. The two invariants pinned here are:

* the first entry is byte-identical to the ValueError the old path raised, and
* a bad value in one dependent check cannot turn into a TypeError/AttributeError
  that hides the rest.
"""

from __future__ import annotations

import pytest

from guaipeca.config import (
    ChunkingConfig,
    GuaipecaConfig,
    SearchConfig,
    ServerConfig,
)


def _first_raised(config: GuaipecaConfig) -> str:
    with pytest.raises(ValueError) as excinfo:
        config._validate_types()
    return str(excinfo.value)


def test_type_errors_returns_all_and_first_equals_raise():
    config = GuaipecaConfig(
        chunking=ChunkingConfig(max_size=0),
        server=ServerConfig(port=70000),
        search=SearchConfig(rrf_k=0),
    )
    errors = config.type_errors()
    assert len(errors) == 3
    assert errors[0].startswith("chunking.max_size must be a positive integer")
    assert errors[1] == "server.port must be an integer 1-65535, got: 70000"
    assert errors[2] == "search.rrf_k must be a positive integer, got: 0"
    # The first message is exactly what the raise path produces.
    assert _first_raised(config) == errors[0]


def test_type_errors_dependent_chunking_does_not_typeerror():
    config = GuaipecaConfig(chunking=ChunkingConfig(max_size="abc", overlap=5))
    errors = config.type_errors()
    assert errors == [
        "chunking.max_size must be a positive integer, got: 'abc'"
    ]
    # No comparison ever ran on the string max_size.
    assert all("must be less than" not in e for e in errors)


def test_type_errors_bad_overlap_and_max_size_first_is_max_size():
    config = GuaipecaConfig(chunking=ChunkingConfig(max_size=0, overlap=-1))
    errors = config.type_errors()
    assert errors[0].startswith("chunking.max_size must be a positive integer")
    assert errors[1].startswith("chunking.overlap must be a non-negative integer")
    assert _first_raised(config) == errors[0]


def test_type_errors_non_string_token_does_not_crash():
    config = GuaipecaConfig(server=ServerConfig(auth_token=5))
    errors = config.type_errors()
    assert errors == ["server.auth_token must be a string or null, got: int"]


def test_type_errors_non_int_max_body_size_does_not_crash():
    config = GuaipecaConfig(server=ServerConfig(max_body_size="big"))
    errors = config.type_errors()
    assert errors == [
        "server.max_body_size must be a positive integer, got: 'big'"
    ]


def test_type_errors_sse_is_one_message():
    config = GuaipecaConfig(server=ServerConfig(transport="sse"))
    errors = config.type_errors()
    assert len(errors) == 1
    assert "legacy SSE transport was removed" in errors[0]


def test_type_errors_search_duplicates_are_gone():
    config = GuaipecaConfig(
        search=SearchConfig(
            toc_rerank_weight="x", fusion_alpha="x", toc_rerank="x"
        )
    )
    errors = config.type_errors()
    assert sum("toc_rerank_weight" in e for e in errors) == 1
    assert sum("fusion_alpha" in e for e in errors) == 1
    assert sum("toc_rerank " in e or "toc_rerank must" in e for e in errors) == 1


@pytest.mark.parametrize("host", [5, None, ["127.0.0.1"]])
def test_type_errors_non_string_host_is_an_error(host):
    config = GuaipecaConfig(server=ServerConfig(host=host))
    errors = config.type_errors()
    assert errors == [
        f"server.host must be a string, got: {type(host).__name__}"
    ]
    assert _first_raised(config) == errors[0]


def test_from_yaml_deferred_validation(tmp_path):
    path = tmp_path / "guaipeca.yaml"
    path.write_text(
        "server:\n"
        "  port: abc\n"
        "  transport: stdio\n"
    )
    with pytest.raises(ValueError, match=r"server\.port must be an integer"):
        GuaipecaConfig.from_yaml(str(path))

    config = GuaipecaConfig.from_yaml(str(path), validate_types=False)
    assert config.server.port == "abc"
    assert config.type_errors() == [
        "server.port must be an integer 1-65535, got: 'abc'"
    ]
