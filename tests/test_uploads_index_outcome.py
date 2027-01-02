"""The upload/delete result's ``indexed`` field reports the index outcome.

guaipeca#264: ``save_upload`` and ``delete_upload`` assigned ``indexed = True``
whenever they *called* ``index_corpus``, so a refused run returned an object
that contradicted itself: ``{"indexed": True, "index": {"published": False,
"refused_reason": "domain_config"}}``.

Seven of the eight tests drive the shared core against a **real** ``Searcher``
(the ``deployment()`` helper of ``test_domain_assignment`` — ``StubEmbedder``
and ``StubConverter``, no model, no network), so every assertion reads a shape
production can actually return. They assert the specific keys ``published``,
``refused_reason`` and ``indexed`` and never a whole dict, so a stats key added
to ``index.py`` later cannot break them.

The eighth — the no-``published`` test — substitutes ``_LockRefusingSearcher``
because a held corpus lock cannot be arranged in-process without making the test
lock-flaky; the double is acceptable because its return value is
``index.py:1625-1631``'s dict verbatim — ``{"corpus", "error"}``, no
``published``.

AC1 (a run that indexed nothing reports a non-true ``indexed``) is covered for
both surfaces and both shapes: a run the indexer refuses (broken ``domains.yaml``,
or an emptied index over a live generation) and a run that publishes a generation
accounting for no document (an upload the scan steps over, and a delete that
leaves nothing to scan). AC2's success half is covered on both surfaces too.
"""

from __future__ import annotations

from test_domain_assignment import PLAIN, REPORT, deployment, overrides_for

from guaipeca.config import UploadConfig
from guaipeca.uploads import delete_upload, save_upload


def _upload_config(searcher, corpus_name: str = "alpha", allowed_extensions=(".md",)):
    """Give the deployment's config the upload section production carries.

    ``deployment()`` builds the corpus and the index dirs but no ``upload``
    section; the CLI and the MCP adapter share one config object between the
    core and the searcher, so attaching it here is the production arrangement.
    """
    searcher.config.upload = UploadConfig(
        allow=[corpus_name], allowed_extensions=list(allowed_extensions)
    )
    return searcher.config


def _broken_domains_deployment(tmp_path):
    """A deployment whose override names a document no scan can match.

    ``typo.md`` does not exist, so the key-form guard refuses the index run
    with ``refused_reason == "domain_config"`` before any file is processed
    (``index.py:1751-1768``). This is the "broken ``domains.yaml``" observable
    of AC1, reached through the per-corpus override file.
    """
    return deployment(
        tmp_path,
        {"a.md": REPORT},
        overrides_for(
            (str(tmp_path / "docs" / "a.md"), ["dom:finance@1"]),
            (str(tmp_path / "docs" / "typo.md"), ["dom:finance@1"]),
        ),
    )


class _LockRefusingSearcher:
    """``index.py:1625-1631``'s shape verbatim: ``corpus`` + ``error``, no ``published``."""

    def index_corpus(self, corpus_name: str = "all", force: bool = False) -> dict:
        return {
            "corpus": corpus_name,
            "error": (
                f"could not acquire lock for corpus {corpus_name}: held elsewhere; "
                "refusing to index"
            ),
        }


# ---------------------------------------------------------------------------
# AC1 — a refusing run reports an ``indexed`` that is not true
# ---------------------------------------------------------------------------


def test_upload_reports_not_indexed_when_domains_yaml_is_broken(tmp_path):
    searcher = _broken_domains_deployment(tmp_path)
    config = _upload_config(searcher)

    result = save_upload(
        config, "alpha", "b.md", REPORT.encode("utf-8"), do_index=True, searcher=searcher
    )

    assert result["saved"] is True
    assert result["index"]["published"] is False
    assert result["index"]["refused_reason"] == "domain_config"
    assert result["indexed"] is False


def test_delete_reports_not_indexed_when_domains_yaml_is_broken(tmp_path):
    searcher = _broken_domains_deployment(tmp_path)
    config = _upload_config(searcher)

    # Put the file under the manifest's authority without running an index.
    saved = save_upload(
        config, "alpha", "b.md", REPORT.encode("utf-8"), do_index=False
    )
    assert saved["saved"] is True

    result = delete_upload(
        config, "alpha", "b.md", do_index=True, searcher=searcher
    )

    assert result["deleted"] is True
    assert result["index"]["published"] is False
    assert result["index"]["refused_reason"] == "domain_config"
    assert result["indexed"] is False


def test_delete_reports_not_indexed_when_the_index_was_emptied(tmp_path):
    searcher = deployment(tmp_path, {})
    config = _upload_config(searcher)

    # A published generation first, so the deleted document leaves chunks
    # behind: the empty-scan guard fires only against a populated live index.
    first = save_upload(
        config, "alpha", "only.md", REPORT.encode("utf-8"), do_index=True, searcher=searcher
    )
    assert first["index"]["published"] is True

    result = delete_upload(
        config, "alpha", "only.md", do_index=True, searcher=searcher
    )

    assert result["deleted"] is True
    assert result["index"]["published"] is False
    assert result["index"]["refused_reason"] == "empty_scan"
    assert result["indexed"] is False


def test_upload_reports_not_indexed_when_the_scan_steps_over_the_file(tmp_path):
    """guaipeca#307: an uploadable extension the corpus's scan never reads.

    The corpus scans ``.md`` and the upload surface accepts ``.markdown``, so
    the file is saved and the index run publishes a generation that accounts
    for no document at all — ``files_indexed`` and ``files_skipped`` are both
    zero. Reporting ``indexed: True`` beside that would tell the client the
    document is searchable when nothing was indexed.
    """
    searcher = deployment(tmp_path, {})
    config = _upload_config(searcher, allowed_extensions=(".md", ".markdown"))

    result = save_upload(
        config,
        "alpha",
        "b.markdown",
        REPORT.encode("utf-8"),
        do_index=True,
        searcher=searcher,
    )

    assert result["saved"] is True
    assert result["index"]["published"] is True
    assert result["index"]["files_indexed"] == 0
    assert result["indexed"] is False


def test_delete_reports_not_indexed_when_the_run_indexes_no_documents(tmp_path):
    """The delete surface obeys the same rule as the upload surface.

    Deleting the only document of a corpus with no live generation leaves the
    run nothing to index: it publishes a deliberately empty generation, so
    ``indexed`` must not claim the corpus holds a document.
    """
    searcher = deployment(tmp_path, {})
    config = _upload_config(searcher)

    saved = save_upload(
        config, "alpha", "note.md", REPORT.encode("utf-8"), do_index=False
    )
    assert saved["saved"] is True

    result = delete_upload(
        config, "alpha", "note.md", do_index=True, searcher=searcher
    )

    assert result["deleted"] is True
    assert result["index"]["published"] is True
    assert result["index"]["files_indexed"] == 0
    assert result["indexed"] is False


# ---------------------------------------------------------------------------
# AC2 — a publishing run still reports the success value, on both surfaces
# ---------------------------------------------------------------------------


def test_upload_reports_indexed_when_the_run_published(tmp_path):
    searcher = deployment(tmp_path, {"a.md": REPORT})
    config = _upload_config(searcher)

    result = save_upload(
        config, "alpha", "b.md", PLAIN.encode("utf-8"), do_index=True, searcher=searcher
    )

    assert result["saved"] is True
    assert result["index"]["published"] is True
    assert result["indexed"] is True


def test_delete_reports_indexed_when_the_run_published(tmp_path):
    searcher = deployment(tmp_path, {"a.md": REPORT, "b.md": PLAIN})
    config = _upload_config(searcher)

    save_upload(
        config, "alpha", "c.md", REPORT.encode("utf-8"), do_index=True, searcher=searcher
    )
    result = delete_upload(
        config, "alpha", "c.md", do_index=True, searcher=searcher
    )

    assert result["deleted"] is True
    assert result["index"]["published"] is True
    assert result["indexed"] is True


# ---------------------------------------------------------------------------
# The shapes with no ``published`` key at all: absent means "not published"
# ---------------------------------------------------------------------------


def test_upload_reports_not_indexed_when_the_result_has_no_published_key(tmp_path):
    """A held lock returns ``{"corpus", "error"}`` — no ``published``, no crash."""
    searcher = deployment(tmp_path, {"a.md": REPORT})
    config = _upload_config(searcher)

    result = save_upload(
        config,
        "alpha",
        "b.md",
        PLAIN.encode("utf-8"),
        do_index=True,
        searcher=_LockRefusingSearcher(),
    )

    assert result["saved"] is True
    assert result["indexed"] is False
    assert "published" not in result["index"]
