#!/usr/bin/env python3
"""Acquire the DevDocs `flask` supplement corpus from CodeRAG-Bench.

Reads `code-rag-bench/library-documentation` (`library_docs.json`: a JSON list
of `{doc_id, doc_content}` records), selects the binding subset from
`plan-devdocs.md:§6.1`, and writes one Markdown page per record:

    ## <doc_id>\\n
    \\n
    <doc_content, byte-identical>

The heading is level 2 because `_split_on_headings` only splits on `##` and
treats a later `#` line as content (`src/guaipeca/chunking.py`); a level-1
heading would leave every page unstructured. The transform is exactly one
prepended heading line and one blank line — the body is not touched, which is
also the licence proof, enforced by `tests/test_devdocs_supplement.py` against
pinned per-page hashes (`plan-devdocs.md:§7.4`).

## Filename scheme — flat stem, substring-free for Python doc ids

`tools/eval_retrieval.py:_matches` is a **plain substring test on the
basename**, so a golden row expecting page A also matches page B whenever A is
a substring of B. A class page (`flask.Blueprint`) is naturally a prefix of its
method pages (`flask.Blueprint.route`), so the naive flat stem collides. The
scheme here terminates every stem with a **role marker** that no stem can carry
as an interior substring of a longer name:

    anchor = doc_id after '#'   e.g. flask.Blueprint / flask.Blueprint.route
    lib    = anchor.split('.')[0]            e.g. flask

A page is a **class page** iff its dotted parent is NOT itself an anchor in the
payload; otherwise it is a **member page** (its name has the parent anchor as a
proper dotted prefix, so `flask.cli.FlaskGroup` is a class despite the dot in
`cli`, while `flask.cli.FlaskGroup.main` is its member).

    class page:   <lib>-<dotted owner, '.'→'-'>-class     e.g. flask-Blueprint-class
                                                          flask-cli-FlaskGroup-class
    member page:  <lib>-<dotted owner, '.'→'-'>-<member>() e.g. flask-Blueprint-route()
                                                          flask-cli-FlaskGroup-main()

Why it is substring-free (for this id shape):

- A class stem ends in `-class`; every member stem ends in `()`. Neither marker
  occurs inside the other (`()` is never an interior substring of `-class`,
  `-class` never terminates a `()` stem), so no class stem can be a substring of
  a member stem and vice versa.
- Two member stems that collide differ only in that one member name is a prefix
  of another (`after_request` vs `after_request_funcs`): the shorter stem ends
  in `request()` and the longer in `request_funcs()`, and `)` breaks the prefix.
- Within one owner group the readable `<lib>-<owner>-` prefix is shared; the
  distinct `-class`/`<member>()` tail makes the full stems distinct, which is
  checked exhaustively by `acquire` (`assert_no_substring_relations`).

Precondition, stated rather than assumed: the rule is collision-free for Python
anchor ids, not by construction. A member named literally `class`
(`flask.Owner.class` → `flask-Owner-class()`) would put the class stem
`flask-Owner-class` inside the member stem; and because `.` and `-` both flatten
to `-`, `flask.a.b` and `flask.a-b` would share one stem. Neither can occur for
doc ids — `class` is a keyword and anchor names carry no hyphen — and both are
fail-safe here: the stem map is built and checked before `--out` is created or
written, so a collision exits before anything reaches disk.

The `##` heading keeps the **real `doc_id`** (`flask.Blueprint.route`), so the
page stays human-identifiable and the section id is derived from the upstream
identity; the filename stem is only the collision-free handle. Heading and stem
are allowed to differ because `_matches` matches on basenames and never on
headings — the heading is free-form.

Usage:

    python tools/devdocs_supplement.py --source /tmp/library_docs.json \\
        --out benchmarks/fixture-devdocs/corpus

The upstream payload is the provenance and stays outside the repository; only
the script's output is committed. A rerun on the same payload reproduces the
directory byte for byte.
"""

from __future__ import annotations

import argparse
import collections.abc as collection_abc
import hashlib
import json
import statistics
import sys
from pathlib import Path

LIBRARY = "flask"
MIN_CHARS = 400
CAP = 100

# Measured this retry (T1/T2) on the same `/tmp/library_docs.json`: raw and
# transformed byte counts, and the chunk count, are all in **bytes/chars as
# measured**, not the plan's mixed-unit estimates. A mismatch means the payload
# changed and the committed corpus would no longer be the subset measured.
EXPECTED_AVAILABLE = 174
EXPECTED_SELECTED = 100
EXPECTED_RAW_BYTES = 199_849
EXPECTED_TRANSFORMED_BYTES = 204_686
EXPECTED_MEDIAN_CHARS = 620
# Chunk count is deliberately not pinned here: it depends on the chunker's
# heading semantics, not on the payload, and it is enforced against the
# committed tree by `tests/test_devdocs_supplement.py`.


def library_of(doc_id: str) -> str:
    """The library a `doc_id` belongs to (`flask` for `flask.api.index#flask.Flask`)."""
    return doc_id.split(".", 1)[0]


def select(records: list[dict]) -> tuple[list[dict], int]:
    """Return (selected records, available count) per the plan's subset rule.

    `len >= 400` on the raw payload and a cap of 100 applied after a `doc_id`
    sort, so the cap keeps the lowest ids deterministically.
    """
    flask = sorted(
        (r for r in records if library_of(r["doc_id"]) == LIBRARY),
        key=lambda r: r["doc_id"],
    )
    available = [r for r in flask if len(r["doc_content"]) >= MIN_CHARS]
    return available[:CAP], len(available)


def slug(doc_id: str, anchors: collection_abc.Set[str] | None = None) -> str:
    """The collision-free file stem for a `doc_id` (see the module docstring).

    Class page → `<lib>-<owner>-class`; member page → `<lib>-<owner>-<member>()`.
    A page is a member iff its dotted parent is itself an anchor (passed in as
    `anchors`); without `anchors` the rule falls back to the component count,
    which only misclassifies a dotted-owner class page — `acquire` always passes
    the real anchor set. The stem is flat (no dot nesting) and, given the real
    anchor set, no stem is a substring of another.
    """
    anchor = doc_id.split("#", 1)[1] if "#" in doc_id else doc_id
    parts = anchor.split(".")
    lib, rest = parts[0], parts[1:]
    if not rest:
        return f"{lib}-class"
    parent = ".".join(parts[:-1])
    is_member = len(rest) >= 2 and (anchors is None or parent in anchors)
    if is_member:
        return f"{lib}-{'-'.join(rest[:-1])}-{rest[-1]}()"
    return f"{lib}-{'-'.join(rest)}-class"


def render(record: dict) -> bytes:
    """The page bytes: `## <doc_id>\\n\\n` then the body, unmodified."""
    return f"## {record['doc_id']}\n\n{record['doc_content']}".encode("utf-8")


def assert_no_substring_relations(stems: list[str]) -> None:
    """Fail if any stem is a substring of another (case-insensitive, as `_matches`)."""
    lowered = [(s, s.lower()) for s in stems]
    for a, la in lowered:
        for b, lb in lowered:
            if a is b or a == b:
                continue
            if la in lb:
                raise SystemExit(f"substring collision: {a!r} is inside {b!r}")


def acquire(source: Path, out: Path) -> dict:
    """Write the subset to `out` and return the measured counts."""
    records = json.loads(source.read_text(encoding="utf-8"))
    anchors = {r["doc_id"].split("#", 1)[1] for r in records if "#" in r["doc_id"]}
    selected, available = select(records)

    pages = {}
    for record in selected:
        stem = slug(record["doc_id"], anchors)
        if stem in pages:
            raise SystemExit(f"basename collision: {stem} from {record['doc_id']}")
        pages[stem] = render(record)

    assert_no_substring_relations(list(pages))

    out.mkdir(parents=True, exist_ok=True)
    for stem, data in sorted(pages.items()):
        (out / f"{stem}.md").write_bytes(data)

    raw = sum(len(r["doc_content"].encode("utf-8")) for r in selected)
    transformed = sum(len(data) for data in pages.values())
    return {
        "available": available,
        "selected": len(selected),
        "raw_bytes": raw,
        "transformed_bytes": transformed,
        "median_chars": statistics.median(len(r["doc_content"]) for r in selected),
        "pages": pages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, type=Path, help="library_docs.json payload")
    parser.add_argument("--out", required=True, type=Path, help="corpus directory to write")
    args = parser.parse_args(argv)

    stats = acquire(args.source, args.out)
    print(f"available: {stats['available']} (expected {EXPECTED_AVAILABLE})")
    print(f"selected:  {stats['selected']} (expected {EXPECTED_SELECTED})")
    print(f"raw bytes: {stats['raw_bytes']} (expected {EXPECTED_RAW_BYTES})")
    print(f"transformed bytes: {stats['transformed_bytes']} (expected {EXPECTED_TRANSFORMED_BYTES})")
    print(f"median chars: {stats['median_chars']} (expected {EXPECTED_MEDIAN_CHARS})")
    digest = hashlib.sha256(b"".join(v for _, v in sorted(stats["pages"].items()))).hexdigest()
    print(f"corpus sha256: {digest}")

    mismatched = (
        stats["available"] != EXPECTED_AVAILABLE
        or stats["selected"] != EXPECTED_SELECTED
        or stats["raw_bytes"] != EXPECTED_RAW_BYTES
        or stats["transformed_bytes"] != EXPECTED_TRANSFORMED_BYTES
        or stats["median_chars"] != EXPECTED_MEDIAN_CHARS
    )
    if mismatched:
        print("ERROR: counts do not reproduce the measured subset — report, do not commit.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
