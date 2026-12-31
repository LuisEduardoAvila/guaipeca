"""Generate the DevDocs corpus taxonomy for a run — into a scratch path, never the tree.

The taxonomy (`domains.yaml`) is a **generated run input**, not a committed
file (guaipeca#292). Two facts force that:

* A `domains.yaml` beside `config.yaml` is a feature flip, not a quiet
  addition: the next index run classifies the corpus and the committed
  `probe-run.json` — an **unscoped** record — can never be reproduced again.
  `tests/test_devdocs_supplement.py::test_config_carries_no_taxonomy` asserts
  the live provider is `None`, so a committed taxonomy here is a named red.
* The scoped arm needs the taxonomy beside a **scratch** config, never beside
  the committed one. This tool is what puts it there.

    PYTHONPATH=src .venv/bin/python tools/generate_domains_taxonomy.py --check
    PYTHONPATH=src .venv/bin/python tools/generate_domains_taxonomy.py --out <dir>

`--check` regenerates the taxonomy in memory and compares its bytes to the
digest pinned in `benchmarks/fixture-devdocs/domains.rationale.yaml`
(`taxonomy_sha256`). That digest is what pins the content now that the file is
not in git: the rationale is committed, keyed by `doc_id`, and both the
generator and the pin travel with every checkout.

`--out` writes `domains.yaml` into the directory given, so a run can point a
scratch config's directory at it. It refuses a path inside any git work tree,
for the same reason `tools/project_domains.py` does: a generated file whose
home is a scratch directory must not become commit-able by accident.

Changing the taxonomy is therefore a two-file edit made in one commit: the
generator below, and the `taxonomy_sha256` value it prints under `--print-sha256`.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RATIONALE = REPO_ROOT / "benchmarks" / "fixture-devdocs" / "domains.rationale.yaml"

# The taxonomy's content. Kept as text in the generator (not read from a
# committed file) so the generator is the single source of the bytes the pin
# is computed over.
TAXONOMY_TEXT = '''\
# Deployment taxonomy for the DevDocs corpus (guaipeca#292).
#
# GENERATED — do not commit. `tools/generate_domains_taxonomy.py` writes it into
# a scratch directory; the scoped run copies it beside a scratch config. Its
# bytes are pinned by `taxonomy_sha256` in `domains.rationale.yaml`, and
# `--check` refuses a generator whose output no longer matches that pin.
#
# A domain is a query-side category: the member an agent could pick from the
# query alone, before it has seen a result. Each non-reserved member carries a
# positive membership rule; none is defined as "everything else". The reserved
# dom:unknown@1 is the report for documents with no stored assignment and may
# not be named by an override.
#
# Two members, because this corpus has two documentation families and the
# pandas half admits no concept axis of its own: its 240 pages share one
# doc_id namespace, and its second level is a URL path (`core`, `api`,
# `arrays`), not a concept a query could name. Every page of the flask family
# is a component of an HTTP request or the application object that owns one;
# every page of the pandas family is a data structure or an operation on one.
# The per-page justification is in `domains.rationale.yaml`.
#
# This file must NOT sit beside `config.yaml`: a taxonomy there reclassifies
# the corpus and the committed `probe-run.json` can never be reproduced again
# (`tests/test_devdocs_supplement.py` asserts it is absent). The scoped run is
# made from a scratch config with a copy of this file beside it.
taxonomy_version: 1
domains:
  - id: dom:web-request@1
    label: Web request/response and application structure
    description: >-
      Documents a developer consults to build or debug a web application's
      request handling: an application or blueprint object, a route, a request
      or response object, a view/context-hook registration, a session or cookie
      operation, CLI entry points, and the extension protocol they plug into.
      Positive rule: the document's subject is a component of an HTTP request
      or response cycle, or of the application object that owns one.
  - id: dom:data-array@1
    label: Data structures, arrays and computation
    description: >-
      Documents a developer consults to compute over or reshape a data
      structure: a DataFrame, Series, Index, array or categorical, and the
      operations on them (aggregation, alignment, dtype and NaN handling,
      missing-data fill, string and window operations). Positive rule: the
      document's subject is a data structure or an operation on one, with no
      HTTP request or response in it.
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
'''


def taxonomy_bytes() -> bytes:
    """The taxonomy exactly as `--out` writes it."""
    return TAXONOMY_TEXT.encode("utf-8")


def taxonomy_sha256() -> str:
    return hashlib.sha256(taxonomy_bytes()).hexdigest()


def pinned_sha256(rationale_path: Path = DEFAULT_RATIONALE) -> str | None:
    """The digest committed in the rationale, or `None` if it carries no pin."""
    raw = yaml.safe_load(rationale_path.read_text(encoding="utf-8")) or {}
    value = raw.get("taxonomy_sha256")
    return str(value) if value else None


def _inside_work_tree(path: Path) -> bool:
    """True when *path* sits inside a git work tree (this checkout or another)."""
    try:
        resolved = path.resolve()
    except OSError:
        return True
    return any((parent / ".git").exists() for parent in resolved.parents) or (
        resolved / ".git"
    ).exists()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rationale", type=Path, default=DEFAULT_RATIONALE,
                        help="file carrying the taxonomy_sha256 pin")
    parser.add_argument("--check", action="store_true",
                        help="fail unless the generated bytes match the pinned digest")
    parser.add_argument("--out", type=Path, default=None,
                        help="directory to write domains.yaml into (must not be in a work tree)")
    parser.add_argument("--print-sha256", action="store_true",
                        help="print the generated digest, for updating the pin")
    args = parser.parse_args(argv)

    if not args.check and args.out is None and not args.print_sha256:
        parser.error("pass --check, --out <dir>, or --print-sha256")

    actual = taxonomy_sha256()
    status = 0

    if args.check:
        pinned = pinned_sha256(args.rationale)
        if pinned is None:
            print(f"{args.rationale}: no taxonomy_sha256 pin", file=sys.stderr)
            status = 1
        elif pinned != actual:
            print(
                "taxonomy does not match its pin: the generator was edited without "
                f"updating taxonomy_sha256\n  generator: {actual}\n  pinned:    {pinned}",
                file=sys.stderr,
            )
            status = 1
        else:
            print(f"taxonomy matches its pin: {actual}")

    if args.print_sha256:
        print(actual)

    if args.out is not None:
        target = args.out / "domains.yaml"
        if _inside_work_tree(target):
            print(
                f"refusing to write {target}: the taxonomy is generated per run and "
                "must not enter a checkout; write it to the run's scratch directory",
                file=sys.stderr,
            )
            return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(taxonomy_bytes())
        print(f"wrote {target}")

    return status


if __name__ == "__main__":
    sys.exit(main())
