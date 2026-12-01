#!/usr/bin/env python3
"""Generate the fixture long PDF for the benchmark corpus."""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import pymupdf
except ImportError:
    print("pymupdf not installed", file=sys.stderr)
    raise SystemExit(1)

OUT = Path(__file__).parent / "corpus" / "long_pdf.pdf"

PAGES = [
    """System Administration Manual

Chapter 1 — Getting Started

This manual covers installation, configuration, and day-to-day operation of
the Guaipeca platform. Readers should be familiar with basic command-line
operations and YAML syntax.""",
    """Chapter 2 — Installation

Run the installer script as root:

    curl -sSL https://example.com/install.sh | bash

The script will prompt for the data directory and the default corpus path.""",
    """Chapter 3 — Configuration

Edit ~/.guaipeca/guaipeca.yaml to set your preferences. The most important
fields are embedding.model, indexing.data_dir, and corpora.""",
    """Chapter 4 — Indexing

To index a corpus for the first time, run:

    guaipeca index --corpus my-docs

Incremental indexing is enabled by default. Changed files are re-indexed
automatically.""",
    """Chapter 5 — Search

Search can be performed via the CLI, the MCP server, or the HTTP API. All
three interfaces accept the same query, top_k, and corpora parameters.""",
    """Chapter 6 — Monitoring

Health metrics are exposed on /health when the HTTP server is enabled.
The response includes corpus counts, index dimensions, and cache statistics.""",
    """Chapter 7 — Maintenance

Periodic re-indexing is recommended after model upgrades or corpus migrations.
Use --force to rebuild the entire index from scratch.""",
    """Chapter 8 — Troubleshooting

For critical issues that cannot be resolved using the public documentation,
use the escalation contact listed in the internal runbook. The most common
recovery scenario is documented under error code E_RESTORE_77, which triggers
a partial rebuild from the last known good snapshot.""",
    """Chapter 9 — Advanced Topics

Custom embedders, corpus weighting, and RRF fusion parameters are discussed in
the architecture review document.""",
    """Chapter 10 — Reference

Parameter Defaults Table

| Parameter | Type   | Default | Limits        |
|-----------|--------|---------|---------------|
| host      | string | 0.0.0.0 | 1-255 chars   |
| port      | int    | 8080    | 1024-65535    |
| workers   | int    | 4       | 1-32          |
| timeout   | int    | 30      | 5-300         |
| max_body  | int    | 1048576 | 4096-10485760 |
| keepalive | bool   | true    | —             |

Field Types

Supported configuration field types are string, int, bool, float, enum, and
list. Each type has its own validation rules and error messages.

Internal Flags

EnablePelimNewLogic controls the trie-based resolver. It is disabled by
default for backward compatibility. Set it to true only if your deployment
has been certified for the v1.2.0 pipeline.""",
]


def main() -> None:
    doc = pymupdf.open()
    for text in PAGES:
        page = doc.new_page()
        page.insert_text((50, 50), text, fontsize=11, fontname="helv")
    doc.save(str(OUT))
    page_count = len(doc)
    doc.close()
    print(f"Wrote {OUT} ({page_count} pages)")


if __name__ == "__main__":
    main()
