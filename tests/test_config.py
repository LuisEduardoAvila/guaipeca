"""GuaipecaConfig.from_yaml: single source of truth for defaults (issue #67).

from_yaml used to restate every dataclass default as a literal ``.get()``
fallback, and the copies had drifted: ``search.hybrid`` was ``True`` in the
dataclass but ``False`` in the loader. ``_build()`` now filters YAML keys to
dataclass fields and lets the dataclass defaults apply, so the field
declaration is the only place a default is written.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import yaml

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


def _full_config_dict(tmp_path) -> dict:
    """A YAML mapping with an explicit value for every field of every section."""
    return {
        "corpora": [
            {
                "name": "docs",
                "path": str(tmp_path / "corpus"),
                "topic": "t",
                "weight": 1.5,
                "extensions": [".md"],
                "max_distance": 0.5,
            }
        ],
        "embedding": {
            "model": "m",
            "dimensions": 384,
            "cache_dir": str(tmp_path / "models"),
            "preprocess": False,
            "cache_ttl_seconds": 60,
            "cache_max_entries": 10,
        },
        "chunking": {
            "max_size": 1000,
            "overlap": 50,
            "table_aware": False,
            "split_on_headings": False,
        },
        "indexing": {
            "data_dir": str(tmp_path / "data"),
            "incremental": False,
            "max_file_size": 1024,
            "exclude_dirs": ["node_modules"],
        },
        "server": {
            "transport": "http",
            "port": 9999,
            "host": "0.0.0.0",
            "auth_token": "tok",
            "max_body_size": 12345,
            "allowed_origins": ["http://localhost:9999"],
            "allowed_hosts": ["192.168.x.y", "guaipeca.example.com:*"],
        },
        "upload": {
            "allow": ["docs"],
            "max_file_size": 2048,
            "allowed_extensions": [".md"],
            "auto_index": False,
            "replace": {"docs": True},
        },
        "search": {
            "hybrid": False,
            "bm25_weight": 0.5,
            "dense_weight": 1.5,
            "rrf_k": 30,
            "max_chars": 100,
            "toc_rerank": True,
            "toc_rerank_weight": 0.7,
            "fusion_alpha": 0.9,
            "max_distance": 0.25,
        },
    }


def _write(tmp_path, data: dict, name: str = "guaipeca.yaml") -> str:
    path = tmp_path / name
    path.write_text(yaml.dump(data), encoding="utf-8")
    return str(path)


PROJECT_ROOT = Path(__file__).parent.parent
_EXTENSION_WARNING_MARKER = "upload.allowed_extensions includes"


def _extension_warnings(warnings: list[str]) -> list[str]:
    """Only the warnings the upload-extension/scan-contract rule emits."""
    return [w for w in warnings if _EXTENSION_WARNING_MARKER in w]


def _named_extensions(warnings: list[str]) -> list[str]:
    """The extension each upload-contract warning names, in order."""
    return [
        match for w in warnings for match in re.findall(r"includes '([^']*)'", w)
    ]


def _shipped_sample() -> GuaipecaConfig:
    """The shipped sample config as it is written, types not validated."""
    return GuaipecaConfig.from_yaml(
        str(PROJECT_ROOT / "config" / "guaipeca.yaml"), validate_types=False
    )


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "guaipeca.config"
    ]


# ---------------------------------------------------------------------------
# Round trip: explicit values for every field load byte-identical
# ---------------------------------------------------------------------------


def test_round_trip_explicit_values(tmp_path):
    """A config that sets every field explicitly loads identically to direct
    construction of the same dataclasses — the loader neither rewrites nor
    re-defaults anything."""
    data = _full_config_dict(tmp_path)
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

    expected = GuaipecaConfig(
        corpora=[CorpusConfig(**data["corpora"][0])],
        embedding=EmbeddingConfig(**data["embedding"]),
        chunking=ChunkingConfig(**data["chunking"]),
        indexing=IndexingConfig(**data["indexing"]),
        server=ServerConfig(**data["server"]),
        upload=UploadConfig(**data["upload"]),
        search=SearchConfig(**data["search"]),
    )
    # Every parsed section must equal direct construction of the same values;
    # config_path is the path from_yaml was given, so it is compared separately.
    assert (cfg.corpora, cfg.embedding, cfg.chunking, cfg.indexing,
            cfg.server, cfg.upload, cfg.search) == (
        expected.corpora, expected.embedding, expected.chunking,
        expected.indexing, expected.server, expected.upload, expected.search,
    )
    assert cfg.config_path == str(tmp_path / "guaipeca.yaml")


def test_round_trip_preserves_explicit_hybrid_false(tmp_path):
    """Explicit search.hybrid: false must stay false (no default bleed-through)."""
    data = _full_config_dict(tmp_path)
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
    assert cfg.search.hybrid is False


# ---------------------------------------------------------------------------
# server.allowed_hosts (issue #59): exact Host header values, one trailing
# ":*" wildcard
# ---------------------------------------------------------------------------


def test_allowed_hosts_round_trip(tmp_path):
    """server.allowed_hosts round-trips: an explicit list in, the same list out."""
    data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
            "server": {"allowed_hosts": ["192.168.x.y", "guaipeca.example.com:*"]}}
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
    assert cfg.server.allowed_hosts == ["192.168.x.y", "guaipeca.example.com:*"]


def test_allowed_hosts_wrong_type_raises(tmp_path):
    """A string, a number, or a list with a non-string entry, is refused."""
    for bad in ("192.168.x.y", 8090, ["192.168.x.y", 8090]):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "server": {"allowed_hosts": bad}}
        with pytest.raises(
            ValueError, match="server.allowed_hosts must be a list of strings or null"
        ):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))


# ---------------------------------------------------------------------------
# Defaults come from the dataclass, not from loader copies
# ---------------------------------------------------------------------------


def test_omitted_sections_take_dataclass_defaults(tmp_path):
    """Sections the YAML omits must equal the bare dataclass instances."""
    data = {"corpora": [{"name": "t", "path": str(tmp_path)}]}
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
    assert cfg.embedding == EmbeddingConfig()
    assert cfg.chunking == ChunkingConfig()
    assert cfg.indexing == IndexingConfig()
    assert cfg.server == ServerConfig()
    assert cfg.upload == UploadConfig()
    assert cfg.search == SearchConfig()


def test_hybrid_default_is_the_dataclass_default(tmp_path):
    """Without a search section, hybrid takes the dataclass default (True),
    not a loader-side copy. The #67 drift (dataclass True, loader False) is
    structurally impossible now."""
    data = {"corpora": [{"name": "t", "path": str(tmp_path)}]}
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
    assert cfg.search.hybrid is True
    assert cfg.search.hybrid is SearchConfig().hybrid


def test_partial_section_merges_with_defaults(tmp_path):
    """Keys the YAML sets win; keys it omits fall back to dataclass defaults."""
    data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
            "search": {"rrf_k": 30}}
    cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
    assert cfg.search.rrf_k == 30
    assert cfg.search.hybrid is True
    assert cfg.search.bm25_weight == 1.0


# ---------------------------------------------------------------------------
# Unknown keys warn (naming key and section) instead of being dropped silently
# ---------------------------------------------------------------------------


def test_unknown_section_key_warns(tmp_path, caplog):
    data = {
        "corpora": [{"name": "t", "path": str(tmp_path)}],
        "embedding": {"model": "m", "bogus_key": 1},
        "search": {"rrf_k_typo": 5},
    }
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

    messages = _warnings(caplog)
    assert any("bogus_key" in m and "embedding" in m for m in messages)
    assert any("rrf_k_typo" in m and "search" in m for m in messages)
    # Unknown keys are dropped, not fatal; known keys still load.
    assert cfg.embedding.model == "m"
    assert cfg.search.rrf_k == 60


def test_unknown_top_level_key_warns(tmp_path, caplog):
    data = {
        "corpora": [{"name": "t", "path": str(tmp_path)}],
        "searching": {"hybrid": True},
    }
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

    messages = _warnings(caplog)
    assert any("searching" in m for m in messages)
    assert cfg.search.hybrid is True  # dataclass default, not the typo'd section


def test_unknown_corpus_key_warns_with_corpus_name(tmp_path, caplog):
    data = {"corpora": [
        {"name": "docs", "path": str(tmp_path), "extentions": [".md"]},
    ]}
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

    messages = _warnings(caplog)
    assert any("extentions" in m and "docs" in m for m in messages)
    # Corpus still loads with its default extensions.
    assert cfg.corpora[0].extensions == [".md", ".txt"]


def test_known_keys_do_not_warn(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        GuaipecaConfig.from_yaml(_write(tmp_path, _full_config_dict(tmp_path)))
    assert _warnings(caplog) == []


# ---------------------------------------------------------------------------
# Issue #66+99: config validation rejects wrong types and out-of-range values
# ---------------------------------------------------------------------------


class TestConfigValidation:
    """Validation for every field the issue calls out."""

    # fusion_alpha (issue #99)

    def test_fusion_alpha_out_of_range_rejected(self, tmp_path):
        for val in [5.0, -2.0]:
            data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                    "search": {"fusion_alpha": val}}
            with pytest.raises(ValueError, match=r"fusion_alpha.*\[0, 1\]"):
                GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_fusion_alpha_boundaries_accepted(self, tmp_path):
        for val in [0.0, 0.3, 1.0]:
            data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                    "search": {"fusion_alpha": val}}
            cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
            assert cfg.search.fusion_alpha == val

    def test_fusion_alpha_wrong_type_rejected(self, tmp_path):
        for val in ["0.3", True]:
            data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                    "search": {"fusion_alpha": val}}
            with pytest.raises(ValueError, match=r"fusion_alpha"):
                GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # toc_rerank_weight

    def test_toc_rerank_weight_negative_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"toc_rerank_weight": -1.0}}
        with pytest.raises(ValueError, match="toc_rerank_weight"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_toc_rerank_weight_wrong_type_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"toc_rerank_weight": "x"}}
        with pytest.raises(ValueError, match="toc_rerank_weight"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # toc_rerank

    def test_toc_rerank_string_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"toc_rerank": "yes"}}
        with pytest.raises(ValueError, match="toc_rerank must be a boolean"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # corpus.weight

    def test_corpus_weight_negative_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path), "weight": -1}]}
        with pytest.raises(ValueError, match="weight.*>= 0"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_corpus_weight_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path), "weight": True}]}
        with pytest.raises(ValueError, match="weight.*must be a number"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_corpus_weight_zero_accepted(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path), "weight": 0}]}
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
        assert cfg.corpora[0].weight == 0

    # rrf_k bool-as-int

    def test_rrf_k_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"rrf_k": True}}
        with pytest.raises(ValueError, match="rrf_k"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # max_body_size upper bound

    def test_max_body_size_exceeds_upper_bound_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "server": {"max_body_size": 2_000_000_000}}
        with pytest.raises(ValueError, match="max_body_size.*1 GB"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # upload.allow type check

    def test_upload_allow_string_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "upload": {"allow": "mydocs"}}
        with pytest.raises(ValueError, match="upload.allow"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # upload.max_file_size

    def test_upload_max_file_size_negative_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "upload": {"max_file_size": -100}}
        with pytest.raises(ValueError, match="upload.max_file_size"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # CorpusConfig.extensions=None coercion

    def test_corpus_extensions_none_coerced(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path), "extensions": None}]}
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
        assert cfg.corpora[0].extensions == [".md", ".txt"]

    # Bool-as-int for other integer fields

    def test_chunking_max_size_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "chunking": {"max_size": True}}
        with pytest.raises(ValueError, match="chunking.max_size"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_chunking_overlap_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "chunking": {"overlap": True}}
        with pytest.raises(ValueError, match="chunking.overlap"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_indexing_max_file_size_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "indexing": {"max_file_size": True}}
        with pytest.raises(ValueError, match="indexing.max_file_size"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_server_port_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "server": {"port": True}}
        with pytest.raises(ValueError, match="server.port"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_search_max_chars_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"max_chars": True}}
        with pytest.raises(ValueError, match="max_chars"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # Float fields bool-as-int

    def test_bm25_weight_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"bm25_weight": True}}
        with pytest.raises(ValueError, match="bm25_weight"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_dense_weight_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "search": {"dense_weight": True}}
        with pytest.raises(ValueError, match="dense_weight"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # max_body_size warning for > 100 MB

    def test_max_body_size_warning_above_100mb(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "server": {"max_body_size": 200 * 1024 * 1024}}
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
        warnings = cfg.validate()
        assert any("max_body_size" in w and "100 MB" in w for w in warnings)

    # #109 N5(a) - upload.allow element types at parse time

    def test_upload_allow_non_string_element_rejected(self, tmp_path):
        """The index in the message makes a long allow list debuggable."""
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "upload": {"allow": ["docs", 2]}}
        with pytest.raises(ValueError, match=r"upload\.allow\[1\]"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_upload_allow_first_non_string_element_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "upload": {"allow": [1, 2]}}
        with pytest.raises(ValueError, match=r"upload\.allow\[0\]"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_upload_allow_null_rejected_without_or_null_hint(self, tmp_path):
        """The old message said "or null" although null raised anyway."""
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "upload": {"allow": None}}
        with pytest.raises(ValueError, match="upload.allow") as excinfo:
            GuaipecaConfig.from_yaml(_write(tmp_path, data))
        assert "or null" not in str(excinfo.value)

    # #109 N5(b) - embedding.dimensions is an int field, so bool is not one

    def test_embedding_dimensions_bool_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "embedding": {"dimensions": True}}
        with pytest.raises(ValueError, match="embedding.dimensions"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # #109 N5(c) - a near-max overlap advances about one byte per chunk

    def test_chunking_overlap_near_max_rejected(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "chunking": {"max_size": 1000, "overlap": 999}}
        with pytest.raises(ValueError, match="chunking.overlap"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    def test_chunking_overlap_at_half_max_accepted(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "chunking": {"max_size": 1000, "overlap": 500}}
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
        assert cfg.chunking.overlap == 500

    def test_chunking_overlap_at_max_still_uses_less_than_message(self, tmp_path):
        data = {"corpora": [{"name": "t", "path": str(tmp_path)}],
                "chunking": {"max_size": 1000, "overlap": 1000}}
        with pytest.raises(ValueError, match=r"must be less than"):
            GuaipecaConfig.from_yaml(_write(tmp_path, data))

    # guaipeca#307 - an upload extension no upload-enabled corpus scans

    def test_upload_extension_warning_names_the_extension_and_the_corpus(self, tmp_path):
        """The warning is assertable by extension and by corpus name."""
        (tmp_path / "docs").mkdir()
        data = {
            "corpora": [
                {"name": "docs", "path": str(tmp_path / "docs"),
                 "extensions": [".md", ".txt"]},
            ],
            "upload": {"allow": ["docs"],
                       "allowed_extensions": [".md", ".markdown"]},
        }
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

        warnings = _extension_warnings(cfg.validate())

        assert len(warnings) == 1, warnings
        assert ".markdown" in warnings[0]
        assert "docs" in warnings[0]

    @pytest.mark.parametrize(
        "scan,upload",
        [
            ([".md", ".txt", ".pdf", ".docx"], [".md", ".txt"]),
            ([".md", ".txt"], [".md", ".txt"]),
        ],
    )
    def test_upload_extension_rule_is_silent_when_the_upload_list_is_scanned(
        self, tmp_path, scan, upload
    ):
        """Scanned-but-not-uploadable is the reversal the AC calls legitimate."""
        data = {
            "corpora": [
                {"name": "docs", "path": str(tmp_path), "extensions": scan},
            ],
            "upload": {"allow": ["docs"], "allowed_extensions": upload},
        }
        cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))

        assert _extension_warnings(cfg.validate()) == []

    def test_shipped_sample_warns_about_nine_extensions_once_docs_accepts_uploads(self):
        """The fixture's count, re-derived from the shipped bytes rather than trusted."""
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

    def test_shipped_sample_is_silent_when_it_accepts_no_uploads(self):
        """The shipped file's extension-warning count stays zero."""
        cfg = _shipped_sample()

        assert cfg.upload.allow == []
        assert _extension_warnings(cfg.validate()) == []

    def test_upload_extension_rule_is_silent_when_no_corpus_accepts_uploads(self, tmp_path):
        """An allow list naming no corpus, and zero corpora, have nothing to compare."""
        (tmp_path / "docs").mkdir()
        no_matching_corpus = {
            "corpora": [{"name": "docs", "path": str(tmp_path / "docs")}],
            "upload": {"allow": ["nope"], "allowed_extensions": [".xlsx"]},
        }
        no_corpora = {
            "corpora": [],
            "upload": {"allow": ["docs"], "allowed_extensions": [".xlsx"]},
        }

        for data in (no_matching_corpus, no_corpora):
            cfg = GuaipecaConfig.from_yaml(_write(tmp_path, data))
            assert _extension_warnings(cfg.validate()) == []

    def test_upload_allow_as_a_string_is_not_a_substring_test(self, tmp_path):
        """A str allow would make ``"docs" in allow`` match ``"mydocs2"``."""
        (tmp_path / "docs").mkdir()
        cfg = GuaipecaConfig(
            corpora=[
                CorpusConfig(name="docs", path=str(tmp_path / "docs"),
                             extensions=[".md"]),
            ],
            upload=UploadConfig(allow=["docs"], allowed_extensions=[".markdown"]),
        )
        cfg.upload.allow = "mydocs2"

        assert _extension_warnings(cfg.validate()) == []

    def test_upload_allow_string_from_yaml_reports_its_type_error_only(self, tmp_path):
        """A field type_errors() refuses is not also warned about by this rule."""
        (tmp_path / "docs").mkdir()
        cfg_path = tmp_path / "string-allow.yaml"
        cfg_path.write_text(
            "corpora:\n"
            "  - name: docs\n"
            f"    path: {tmp_path / 'docs'}\n"
            "    extensions: [.md]\n"
            "upload:\n"
            "  allow: docs\n"
            "  allowed_extensions: [.markdown]\n",
            encoding="utf-8",
        )
        cfg = GuaipecaConfig.from_yaml(str(cfg_path), validate_types=False)

        assert any("upload.allow" in error for error in cfg.type_errors())
        assert _extension_warnings(cfg.validate()) == []

    def test_default_upload_extensions_warn_once_a_corpus_accepts_uploads(self, tmp_path):
        """The constructor defaults: 13 uploadable extensions, .md/.txt scanned."""
        cfg = GuaipecaConfig(
            corpora=[CorpusConfig(name="alpha", path=str(tmp_path))],
            upload=UploadConfig(allow=["alpha"]),
        )

        named = _named_extensions(_extension_warnings(cfg.validate()))

        assert len(named) == 11, named
        assert ".md" not in named
        assert ".txt" not in named
