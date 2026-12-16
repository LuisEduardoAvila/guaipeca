"""Small in-memory fakes for the UI tests (no model, no FAISS)."""

from __future__ import annotations

from pathlib import Path

from guaipeca.config import CorpusConfig, GuaipecaConfig


class FakeCorpus:
    def __init__(self, name: str, documents=None, signature=(1, 2, 3)):
        self.name = name
        self.documents = list(documents or [])
        self._signature = signature

    def index_signature(self):
        return self._signature

    @property
    def indexed_at(self):
        return 1_700_000_000

    @property
    def stats(self):
        return {
            "corpus": self.name,
            "total_chunks": sum(d.get("chunk_count", 0) for d in self.documents),
            "total_vectors": sum(d.get("chunk_count", 0) for d in self.documents),
            "files_tracked": len(self.documents),
            "bm25_available": True,
            "max_distance": None,
        }

    def list_documents(self):
        return [dict(d) for d in self.documents]


class FakeSearcher:
    """Duck-typed Searcher: everything the UI pages call, nothing else."""

    def __init__(self, corpora=None, documents=None, texts=None, chunks=None,
                 search_result=None):
        documents = documents or {}
        self.corpora = {
            name: FakeCorpus(name, documents.get(name, []))
            for name in (corpora or documents)
        }
        self._texts = texts or {}
        self._chunks = chunks or {}
        self._search_result = search_result or {"results": [], "total": 0}
        self.document_calls: list[tuple[str, str]] = []

    @property
    def status(self):
        return {"corpora": [c.stats for c in self.corpora.values()]}

    def list_documents(self, corpus=None):
        if corpus is not None:
            if corpus not in self.corpora:
                return {"error": f"corpus not found: {corpus}"}
            docs = self.corpora[corpus].list_documents()
        else:
            docs = [d for c in self.corpora.values() for d in c.list_documents()]
        return {"documents": docs, "total": len(docs)}

    def get_document(self, corpus, source_path):
        self.document_calls.append((corpus, source_path))
        if corpus not in self.corpora:
            return None
        for doc in self.corpora[corpus].documents:
            if doc["source_path"] == source_path:
                item = dict(doc)
                item["text"] = self._texts.get(source_path, "")
                return item
        return None

    def get_chunk(self, chunk_id):
        return self._chunks.get(chunk_id)

    def search(self, query, top_k=5, corpora=None, **kwargs):
        return self._search_result


class FakeState:
    def __init__(self, searcher):
        self.searcher = searcher

    def get_searcher(self):
        return self.searcher


def make_config(tmp_path, corpus_names=("docs",), upload_allow=()):
    config = GuaipecaConfig()
    config.corpora = [
        CorpusConfig(name=name, path=str(Path(tmp_path) / name), topic=f"{name} topic")
        for name in corpus_names
    ]
    config.indexing.data_dir = str(Path(tmp_path) / "data")
    config.upload.allow = list(upload_allow)
    config.ui.host = "127.0.0.1"
    config.ui.port = 8091
    return config


def make_doc(tmp_path, name, chunk_count=2, file_size=123, last_indexed=1_700_000_000):
    path = str(Path(tmp_path) / name)
    return {
        "source_path": path,
        "filename": name,
        "corpus": "docs",
        "chunk_count": chunk_count,
        "file_size": file_size,
        "last_indexed": last_indexed,
    }
