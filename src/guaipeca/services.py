"""The single place under ``src/guaipeca/`` where the three services are constructed.

Every entry point — the CLI commands, the MCP server and the browser UI — used to
carry its own copy of the six-field ``EmbeddingService`` argument list. The copies
agreed by inspection only; nothing failed when one of them was left behind. This
module owns that list once for the package (guaipeca#212).

Two rules keep the module usable from its callers:

* The classes are imported *inside* each builder, never at module scope. Two
  existing tests replace ``EmbeddingService`` / ``Searcher`` on their defining
  modules and then call a CLI command (``tests/test_install_guards.py``,
  ``tests/test_cli_json_output.py``); a module-scope ``from .embedding import …``
  would freeze the original class here and the patch would no longer reach the
  construction. That patchability is the only reason for the deferral, not import
  cost: ``mcp_server`` and ``index`` import this module at module scope themselves,
  and none of the three deferred modules pulls a heavy package.
* Callers import the *module* and call its attributes (``services.build_embedder``),
  so a test can replace a builder and have every entry point see the replacement.

Nothing about what the services do lives here — only how they are built.

Scope is the package. ``tools/eval_retrieval.py`` still builds the same three from
the same six fields; that harness is outside this change and deliberately not
migrated here, so it is the one hand-built copy left — and the drift this module
removes for ``src/guaipeca/`` still applies to it.
"""

# ``EmbeddingConfig`` field → ``EmbeddingService`` keyword argument.
#
# This mapping is the authoritative field list. A seventh ``EmbeddingConfig`` field
# reaches the constructor only by being added here, and the parity test in
# ``tests/test_service_factory.py`` fails until it is. ``model`` → ``model_name``
# is the one place the two names differ, so that test compares against this
# mapping rather than against literal name equality.
EMBEDDING_PARAMETERS = {
    "model": "model_name",
    "cache_dir": "cache_dir",
    "dimensions": "dimensions",
    "preprocess": "preprocess",
    "cache_ttl_seconds": "cache_ttl_seconds",
    "cache_max_entries": "cache_max_entries",
}


def build_embedder(config):
    """Return an ``EmbeddingService`` built from ``config.embedding``."""
    from .embedding import EmbeddingService

    embedding = config.embedding
    forwarded = {
        parameter: getattr(embedding, field)
        for field, parameter in EMBEDDING_PARAMETERS.items()
    }
    return EmbeddingService(**forwarded)


def build_converter(config):
    """Return a caching ``Converter`` writing under ``config.indexing.data_dir``."""
    from pathlib import Path

    from .converter import Converter

    return Converter(cache_dir=str(Path(config.indexing.data_dir) / "converted"))


def build_default_converter():
    """Return a cacheless ``Converter`` for callers with no config.

    ``Converter()`` keeps ``cache_dir is None``, which is the contract
    ``Searcher`` and ``CorpusIndex`` document for the converter-less case
    (``converter.py``: a ``None`` cache directory means no caching).
    """
    from .converter import Converter

    return Converter()


def build_searcher(config, embedder, converter=None):
    """Return a ``Searcher`` over ``config`` using *embedder* and *converter*.

    ``converter`` is forwarded as given, including ``None``: a searcher may be
    built without one, and ``Searcher`` substitutes its own cacheless default.
    """
    from .search import Searcher

    return Searcher(
        config=config,
        embedding_service=embedder,
        converter=converter,
    )
