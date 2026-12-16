"""Page, escaping and route-table tests for the read-only UI (#87)."""

from __future__ import annotations

import json
from pathlib import Path

from _ui_fakes import FakeSearcher, FakeState, make_config, make_doc
from starlette.testclient import TestClient

from guaipeca.ui import templates
from guaipeca.ui.app import create_app, document_id

BASE_URL = "http://127.0.0.1:8091"


def _client(config, searcher):
    app = create_app(
        config,
        state=FakeState(searcher),
        token=None,
        host="127.0.0.1",
    )
    return TestClient(app, base_url=BASE_URL)


def test_corpora_list_shows_stats_uploads_flags_indexed_at(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",), upload_allow=("docs",))
    docs = [make_doc(tmp_path, "alpha.md", chunk_count=3, file_size=2048)]
    client = _client(config, FakeSearcher(documents={"docs": docs}))

    r = client.get("/")
    assert r.status_code == 200
    text = r.text
    assert "docs" in text
    assert str(Path(tmp_path) / "docs") in text
    assert "docs topic" in text
    assert ">3<" in text
    assert "2023-11-14" in text
    assert "allowed" in text
    assert "no replace-all" in text


def test_corpus_page_documents_table_and_uploads_status(tmp_path):
    corpus_dir = Path(tmp_path) / "uploads"
    corpus_dir.mkdir()
    (corpus_dir / "tracked.md").write_text("changed content", encoding="utf-8")
    (corpus_dir / "orphan.md").write_text("orphan", encoding="utf-8")
    (corpus_dir / "uploaded.json").write_text(
        json.dumps(
            {
                "tracked.md": {"sha256": "deadbeef"},
                "missing.md": {"sha256": "cafebabe"},
            }
        ),
        encoding="utf-8",
    )
    config = make_config(
        tmp_path, corpus_names=("uploads",), upload_allow=("uploads",)
    )
    docs = [make_doc(tmp_path, "tracked.md")]
    docs[0]["corpus"] = "uploads"
    docs[0]["source_path"] = str(corpus_dir / "tracked.md")
    client = _client(config, FakeSearcher(documents={"uploads": docs}))

    r = client.get("/corpus/uploads")
    assert r.status_code == 200
    text = r.text
    assert "tracked.md" in text
    assert "Tracked: 1" in text
    assert "Drifted: 1" in text
    assert "Orphans: 1" in text
    assert "Missing: 1" in text
    assert "orphan.md" in text
    assert "missing.md" in text
    # A document link uses the opaque id, not the path.
    assert f"/doc/{document_id(docs[0]['source_path'])}" in text
    assert str(corpus_dir / "tracked.md") not in text.split("<tbody>")[0]


def test_non_upload_corpus_has_no_uploads_table(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    docs = [make_doc(tmp_path, "alpha.md")]
    client = _client(config, FakeSearcher(documents={"docs": docs}))

    r = client.get("/corpus/docs")
    assert r.status_code == 200
    assert "Tracked:" not in r.text
    assert "Orphans:" not in r.text


def test_document_page_resolves_doc_id_by_membership(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    doc = make_doc(tmp_path, "alpha.md")
    searcher = FakeSearcher(
        documents={"docs": [doc]},
        texts={doc["source_path"]: "UNIQUE-MARKER document text"},
    )
    client = _client(config, searcher)

    r = client.get(f"/corpus/docs/doc/{document_id(doc['source_path'])}")
    assert r.status_code == 200
    assert "UNIQUE-MARKER" in r.text
    assert searcher.document_calls == [("docs", doc["source_path"])]


def test_document_page_404_unknown_doc_id_corpus_and_raw_path(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    doc = make_doc(tmp_path, "alpha.md")
    searcher = FakeSearcher(documents={"docs": [doc]})
    client = _client(config, searcher)

    assert client.get("/corpus/docs/doc/" + "0" * 32).status_code == 404
    assert client.get("/corpus/nope/doc/" + document_id(doc["source_path"])).status_code == 404
    # A raw path (encoded or not) is not a 32-hex id.
    assert client.get("/corpus/docs/doc/alpha.md").status_code == 404
    assert client.get("/corpus/docs/doc/..%2Falpha.md").status_code == 404
    assert searcher.document_calls == []


def test_search_renders_chunk_text_heading_score_and_doc_link(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    doc = make_doc(tmp_path, "alpha.md")
    chunk_id = "docs:c1"
    searcher = FakeSearcher(
        documents={"docs": [doc]},
        chunks={
            chunk_id: {
                "chunk_id": chunk_id,
                "text": "full chunk text",
                "source": doc["source_path"],
                "heading": "Section",
                "corpus": "docs",
                "heading_path": ["Title", "Section"],
            }
        },
        search_result={
            "results": [
                {
                    "chunk_id": chunk_id,
                    "summary": "summary text",
                    "source_path": doc["source_path"],
                    "filename": "alpha.md",
                    "corpus": "docs",
                    "score": 0.75,
                    "heading_path": ["Title", "Section"],
                }
            ],
            "total": 1,
        },
    )
    client = _client(config, searcher)

    r = client.get("/search", params={"q": "marker", "corpus": "docs"})
    assert r.status_code == 200
    text = r.text
    assert "full chunk text" in text
    assert "Title" in text and "Section" in text
    assert "0.7500" in text
    assert f"/corpus/docs/doc/{document_id(doc['source_path'])}" in text
    assert "alpha.md" in text


def test_search_empty_query_unknown_corpus_and_error(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    searcher = FakeSearcher(
        documents={"docs": [make_doc(tmp_path, "alpha.md")]},
        search_result={"results": [], "total": 0, "error": "<script>bad</script>"},
    )
    client = _client(config, searcher)

    r = client.get("/search")
    assert r.status_code == 200
    assert "<form" in r.text

    r = client.get("/search", params={"q": "x", "corpus": "missing"})
    assert r.status_code == 404

    r = client.get("/search", params={"q": "x", "corpus": "docs"})
    assert r.status_code == 200
    assert "&lt;script&gt;bad&lt;/script&gt;" in r.text
    assert "<script>bad</script>" not in r.text


def test_html_escaping_in_filename_heading_and_text(tmp_path):
    config = make_config(tmp_path, corpus_names=("docs",))
    doc = make_doc(tmp_path, "<script>name</script>.md")
    chunk_id = "docs:c1"
    searcher = FakeSearcher(
        documents={"docs": [doc]},
        chunks={
            chunk_id: {
                "chunk_id": chunk_id,
                "text": "<script>chunk</script>",
                "source": doc["source_path"],
                "corpus": "docs",
                "heading_path": ["<script>heading</script>"],
            }
        },
        search_result={
            "results": [
                {
                    "chunk_id": chunk_id,
                    "source_path": doc["source_path"],
                    "filename": doc["filename"],
                    "corpus": "docs",
                    "score": 0.5,
                    "heading_path": ["<script>heading</script>"],
                }
            ],
            "total": 1,
        },
    )
    client = _client(config, searcher)

    r = client.get("/search", params={"q": "x"})
    assert "<script>" not in r.text
    assert "&lt;script&gt;chunk&lt;/script&gt;" in r.text
    assert "&lt;script&gt;heading&lt;/script&gt;" in r.text
    assert "&lt;script&gt;name&lt;/script&gt;.md" in r.text

    r = client.get("/corpus/docs")
    assert "<script>" not in r.text
    assert "&lt;script&gt;name&lt;/script&gt;.md" in r.text


def test_templates_do_not_use_safe():
    for name, source in templates._TEMPLATES.items():
        assert "|safe" not in source, f"{name} bypasses autoescaping"


def test_read_only_route_table(tmp_path):
    config = make_config(tmp_path)
    app = create_app(
        config, state=FakeState(FakeSearcher()), token=None, host="127.0.0.1"
    )
    allowed = {
        ("/", "GET"),
        ("/corpus/{corpus}", "GET"),
        ("/corpus/{corpus}/doc/{doc_id}", "GET"),
        ("/search", "GET"),
        ("/login", "GET"),
        ("/login", "POST"),
        ("/logout", "POST"),
    }
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or set()
        for method in methods:
            seen.add((path, method))
        assert not any(word in path for word in ("upload", "delete", "adopt")), path
    # Starlette adds HEAD wherever GET is routable.
    assert seen == allowed | {(path, "HEAD") for path, method in allowed if method == "GET"}
    assert {method for _, method in seen} <= {"GET", "HEAD", "POST"}


def test_404_and_500_no_traceback(tmp_path):
    config = make_config(tmp_path)
    client = _client(config, FakeSearcher())
    r = client.get("/does-not-exist")
    assert r.status_code == 404
    assert "Not found" in r.text
    assert "Traceback" not in r.text

    class BrokenSearcher(FakeSearcher):
        @property
        def status(self):
            raise RuntimeError("SECRET-INTERNAL-PATH")

    broken = TestClient(
        create_app(
            config,
            state=FakeState(BrokenSearcher()),
            token=None,
            host="127.0.0.1",
        ),
        base_url=BASE_URL,
        raise_server_exceptions=False,
    )
    r = broken.get("/")
    assert r.status_code == 500
    assert "Server error" in r.text
    assert "SECRET-INTERNAL-PATH" not in r.text
    assert "Traceback" not in r.text
