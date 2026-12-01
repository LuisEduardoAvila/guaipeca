# Troubleshooting

## Common Issues

### High Memory Usage

If the indexer consumes more than 2 GB of RAM, reduce the `max_size` chunking
parameter or enable incremental indexing.

### Slow Search

Check that the FAISS index file exists and that the corpus has been indexed.
If BM25 is slow, ensure `bm25s` is installed:

```bash
pip install bm25s
```

### Missing Results

Verify that the expected files are inside the corpus path and that their
extensions match the corpus configuration.

## Escalation Contact

If the issue persists after following the steps above, contact the on-call
engineer via the escalation runbook.
