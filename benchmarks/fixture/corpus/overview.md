# Project Overview

Guaipeca is a retrieval-augmented generation (RAG) assistant for structured
document corpora. It indexes Markdown, PDF, and plain-text files into dense
(FAISS) and sparse (BM25) indexes, then answers questions by retrieving the
most relevant chunks and fusing the results.

## Architecture

The pipeline consists of three stages:

1. **Ingestion** — documents are converted to Markdown and chunked.
2. **Indexing** — each chunk is embedded and stored in FAISS; BM25 is built
   from the raw chunk texts.
3. **Search** — queries are embedded and searched across all configured
   corpora with optional hybrid fusion.

## Quick Start

```bash
pip install guaipeca
guaipeca index --corpus my-docs
guaipeca search "How do I configure retries?"
```

## Support

For questions, open an issue on the project repository.
