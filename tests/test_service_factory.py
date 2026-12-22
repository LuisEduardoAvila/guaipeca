"""The service factory: one field list, every entry point.

guaipeca#212: the embedder, converter and searcher used to be constructed by hand
in five places with five copies of the same six-field argument list. These tests
pin two of the things that were unverified — the field list reaches the
constructor, and every entry point builds through the factory and uses what the
factory returned. The third, "no construction site survives outside the factory",
is ``tests/test_service_construction_guard.py``.

Nothing here loads a model: ``EmbeddingService`` imports its model lazily, and
the entry-point tests replace the builders with recorders.

``tests/`` is outside AC-7's lint criterion, which names ``ruff check src`` only;
the issue lists the test-only lint baseline as out of scope. The
``import guaipeca.services as services`` alias below is therefore one ``PLR0402``
finding on that baseline, not a regression this change is measured against.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import guaipeca.services as services
from guaipeca import cli
from guaipeca.cli import build_parser
from guaipeca.config import EmbeddingConfig, GuaipecaConfig
from guaipeca.mcp_server import GuaipecaMCPServer
from guaipeca.ui.state import UiState


def _config(tmp_path: Path) -> GuaipecaConfig:
    config = GuaipecaConfig()
    config.indexing.data_dir = str(tmp_path / "data")
    return config


# ---- AC-1, AC-2, AC-3: what the factory forwards ---------------------------


def test_embedder_is_built_from_every_configured_field(tmp_path):
    """AC-1: all six non-default fields reach the constructor."""
    config = _config(tmp_path)
    config.embedding.model = "unit-test-model"
    config.embedding.cache_dir = str(tmp_path / "models")
    config.embedding.dimensions = 96
    config.embedding.preprocess = False
    config.embedding.cache_ttl_seconds = 17
    config.embedding.cache_max_entries = 23

    embedder = services.build_embedder(config)

    assert embedder.model_name == "unit-test-model"
    assert embedder.cache_dir == str(tmp_path / "models")
    assert embedder.dimensions == 96
    assert embedder.preprocess is False
    # The two cache fields are only observable through the cache they configure.
    assert embedder.cache_stats["ttl_seconds"] == 17
    assert embedder.cache_stats["enabled"] is True

    # The field set is compared through the factory's field→parameter map, not by
    # literal name equality. ``EmbeddingConfig.model`` is forwarded as
    # ``model_name`` (config.py "model", embedding.py "model_name"), so a literal
    # name comparison fails for every correct implementation — do not "fix" this
    # into one. A seventh EmbeddingConfig field fails here until the map carries
    # it, which is the whole point of the map.
    assert set(services.EMBEDDING_PARAMETERS) == set(EmbeddingConfig.__dataclass_fields__), (
        "EMBEDDING_PARAMETERS must name every EmbeddingConfig field "
        "(field → EmbeddingService keyword; model maps to model_name)"
    )


def test_zero_cache_settings_disable_the_embedding_cache(tmp_path):
    """AC-2: ``cache_ttl_seconds: 0`` and ``cache_max_entries: 0`` still switch
    the cache off when the values are forwarded by the factory."""
    config = _config(tmp_path)
    config.embedding.cache_ttl_seconds = 0
    config.embedding.cache_max_entries = 0

    embedder = services.build_embedder(config)

    assert embedder.cache_stats["enabled"] is False
    # ``enabled`` is ``maxsize > 0 and ttl > 0``, so it stays ``False`` while
    # *either* field is forwarded: a build that dropped ``cache_max_entries``
    # keeps the cache at its 10000 default and still reads as disabled. Read the
    # two configured values back off the cache the constructor built — that is
    # the observation that proves both fields were forwarded, not defaulted.
    assert embedder._cache.maxsize == 0
    assert embedder._cache.ttl == 0
    # Construction must stay model-free, which is what keeps this test offline.
    assert embedder.is_loaded is False


def test_converter_caches_under_the_configured_data_dir(tmp_path):
    """AC-3: the converter's cache directory is ``<data_dir>/converted``."""
    config = _config(tmp_path)

    converter = services.build_converter(config)

    assert converter.cache_dir == tmp_path / "data" / "converted"
    assert converter.cache_dir.is_dir()


def test_default_converter_has_no_cache_directory():
    """The config-less path keeps the documented cacheless contract."""
    converter = services.build_default_converter()

    assert converter.cache_dir is None


# ---- AC-4, AC-5: who builds what -------------------------------------------


class _Recorder:
    """Stands in for the factory's builders, recording every call.

    The objects it returns are the *only* source of services for the entry point
    under test, and every assertion below is an identity check: an entry point
    that still constructs its own service fails the identity assertions. Do not
    weaken that into "did not raise" — ``GuaipecaMCPServer.__init__`` probes the
    embedder twice (``_check_model_cached`` and ``_warmup_model``) and both
    probes swallow exceptions, so a recorder missing an attribute can never fail
    the test through them.
    """

    def __init__(self, tmp_path: Path):
        self.calls: list[tuple[str, object, object]] = []
        models = tmp_path / "models"
        models.mkdir()
        (models / "model.onnx").write_text("stub", encoding="utf-8")
        self.embedder = SimpleNamespace(
            cache_dir=str(models),
            model_name="recorder-embedder",
            dimensions=4,
            preprocess=False,
        )
        self.embedder.embed = lambda texts: [[0.0] * 4 for _ in texts]
        self.converter = SimpleNamespace(cache_dir=str(tmp_path / "converted"))
        self.searcher = SimpleNamespace(
            corpora={},
            status={
                "embedding_model": "recorder-searcher",
                "dimensions": 4,
                "hybrid_enabled": False,
                "max_distance": None,
                "corpora": [],
            },
        )

    def install(self, monkeypatch) -> None:
        def build_embedder(config):
            self.calls.append(("embedder", config, None))
            return self.embedder

        def build_converter(config):
            self.calls.append(("converter", config, None))
            return self.converter

        def build_default_converter():
            self.calls.append(("default_converter", None, None))
            return self.converter

        def build_searcher(config, embedder, converter=None):
            self.calls.append(("searcher", config, (embedder, converter)))
            return self.searcher

        monkeypatch.setattr(services, "build_embedder", build_embedder)
        monkeypatch.setattr(services, "build_converter", build_converter)
        monkeypatch.setattr(services, "build_default_converter", build_default_converter)
        monkeypatch.setattr(services, "build_searcher", build_searcher)

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


def test_create_services_builds_through_the_factory(tmp_path, monkeypatch):
    """AC-4, entry point 1: the CLI helper."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)

    converter, embedder, searcher = cli._create_services(_config(tmp_path))

    assert converter is recorder.converter
    assert embedder is recorder.embedder
    assert searcher is recorder.searcher
    assert recorder.names() == ["converter", "embedder", "searcher"]
    # The searcher got exactly the objects the other two builders returned.
    assert recorder.calls[2][2] == (recorder.embedder, recorder.converter)


def test_status_command_builds_through_the_factory(tmp_path, monkeypatch, capsys):
    """AC-4, entry point 2: ``status`` — and it still passes no converter."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)
    monkeypatch.setattr(cli, "_load_config", lambda *a, **k: _config(tmp_path))

    cli.cmd_status(build_parser().parse_args(["status", "--json"]))

    assert json.loads(capsys.readouterr().out)["embedding_model"] == "recorder-searcher"
    assert recorder.names() == ["embedder", "searcher"]
    embedder, converter = recorder.calls[1][2]
    assert embedder is recorder.embedder
    # No converter: Searcher substitutes its own cacheless default.
    assert converter is None


def test_check_model_command_builds_through_the_factory(tmp_path, monkeypatch, capsys):
    """AC-4, entry point 3: ``--check-model`` builds an embedder and nothing else."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)
    monkeypatch.setattr(cli, "_load_config", lambda *a, **k: _config(tmp_path))

    cli.cmd_check_model(build_parser().parse_args(["--check-model"]))

    # The cache directory it reports is the recorder's object, not a fresh one.
    assert recorder.embedder.cache_dir in capsys.readouterr().out
    assert recorder.names() == ["embedder"]


def test_mcp_server_builds_through_the_factory(tmp_path, monkeypatch):
    """AC-4, entry point 4: the MCP server's initialiser."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)

    server = GuaipecaMCPServer(_config(tmp_path))

    assert server.converter is recorder.converter
    assert server.embedder is recorder.embedder
    assert server.searcher is recorder.searcher
    assert recorder.names() == ["converter", "embedder", "searcher"]


def test_ui_state_builds_eagerly_and_keeps_the_searcher_lazy(tmp_path, monkeypatch):
    """AC-4, entry point 5 + AC-5: the UI's lazy searcher stays lazy."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)

    state = UiState(_config(tmp_path))

    assert recorder.names() == ["embedder", "converter"]
    assert state._embedder is recorder.embedder
    assert state._converter is recorder.converter

    assert state.get_searcher() is recorder.searcher
    assert recorder.names() == ["embedder", "converter", "searcher"]
    embedder, converter = recorder.calls[2][2]
    assert embedder is recorder.embedder
    assert converter is recorder.converter


def test_ui_state_with_injected_services_builds_nothing(tmp_path, monkeypatch):
    """AC-5: injected services mean no builder call at all."""
    recorder = _Recorder(tmp_path)
    recorder.install(monkeypatch)
    injected_embedder = SimpleNamespace(cache_dir=None)
    injected_converter = SimpleNamespace(cache_dir=None)

    state = UiState(
        _config(tmp_path),
        embedder=injected_embedder,
        converter=injected_converter,
    )

    assert recorder.names() == []
    assert state._embedder is injected_embedder
    assert state._converter is injected_converter

    state.get_searcher()
    assert recorder.names() == ["searcher"]
    embedder, converter = recorder.calls[0][2]
    assert embedder is injected_embedder
    assert converter is injected_converter
