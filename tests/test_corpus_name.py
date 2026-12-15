"""``corpus.name`` is validated before it reaches the filesystem (SP-8, #68).

The name is used as the ``data_dir/corpora/<name>`` path component and as the
``<name>:<chunk_id>`` stable-ID prefix, so a hand-edited config could escape the
data directory (``../../x``) or corrupt ID parsing (``:``). Validation runs in
``GuaipecaConfig.type_errors()`` so ``config validate`` reports it, and
``CorpusIndex.__init__`` guards defensively so a hand-built config cannot
escape either.

Only the listed cases are rejected. Leading dots and punctuation such as ``-``
or ``_`` are allowed: there is no evidence they break anything, and an
alphanumeric allowlist would reject names already in use.
"""

from __future__ import annotations

import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.index import CorpusIndex

BAD_NAMES = [
    pytest.param("", id="empty"),
    pytest.param("a/b", id="slash"),
    pytest.param("a\\b", id="backslash"),
    pytest.param("a\x00b", id="nul"),
    pytest.param("a:b", id="colon"),
    pytest.param(".", id="dot"),
    pytest.param("..", id="dotdot"),
]


def _config(name: str, tmp_path) -> GuaipecaConfig:
    return GuaipecaConfig(
        corpora=[CorpusConfig(name=name, path=str(tmp_path))],
    )


@pytest.mark.parametrize("name", BAD_NAMES)
def test_type_errors_rejects_bad_corpus_name(name, tmp_path):
    config = _config(name, tmp_path)
    errors = config.type_errors()
    assert errors, f"no violation reported for corpus name {name!r}"
    assert any("name" in e for e in errors)


@pytest.mark.parametrize("name", BAD_NAMES)
def test_validate_types_raises_for_bad_corpus_name(name, tmp_path):
    with pytest.raises(ValueError, match="name"):
        _config(name, tmp_path)._validate_types()


@pytest.mark.parametrize("name", ["docs", "test-docs", "a.b", ".hidden", "a_b"])
def test_acceptable_corpus_names_pass(name, tmp_path):
    assert _config(name, tmp_path).type_errors() == []


def test_corpus_index_refuses_escaping_name(tmp_path):
    """A hand-built config must not reach ``data_dir/corpora/<name>``."""
    corpus = CorpusConfig(name="../escape", path=str(tmp_path))
    with pytest.raises(ValueError) as excinfo:
        CorpusIndex(
            corpus=corpus,
            chunking=ChunkingConfig(),
            indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
            embedding_service=object(),
        )
    assert "../escape" in str(excinfo.value)
