#!/usr/bin/env python3
"""Acquire the DevDocs supplement corpus (`flask` + `pandas`) from CodeRAG-Bench.

Reads `code-rag-bench/library-documentation` (`library_docs.json`: a JSON list
of `{doc_id, doc_content}` records), selects the binding subset from
`plan-devdocs.md:§6.1` — one bundle per entry of `BUNDLES` (issue #290 added
`pandas` beside the shipped `flask`) — and writes one Markdown page per record:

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

## Per-family output layout (issue #290)

`--out` is the corpus root. The shipped `flask` bundle is written **flat** into
`<out>/` (as it was before #290), and the `pandas` bundle into `<out>/pandas/`,
because each family carries its own notice and the pandas pages sit beside
`LICENCE` §2 in the committed tree. The subset rule, the slug scheme and the
transform are unchanged; only the library/cap/subdirectory triple became a
table (`BUNDLES`). The `flask` bundle is byte-identical to the single-family
output this script wrote before #290: same payload, same floor, same cap, same
sort, so the golden rows' target files and pinned body hashes do not move.
"""

from __future__ import annotations

import argparse
import collections.abc as collection_abc
import hashlib
import json
import statistics
import sys
from pathlib import Path

MIN_CHARS = 400

# The pinned payload. Re-acquisition from any other file must fail before a
# single page is written: a payload with the same counts could still differ.
PAYLOAD_SHA256 = "340a9d88eef54ce96050633194e90994162ccf0204783586cef8cfe09761f1e9"

# (library, cap, subdirectory under --out). Order is the write order.
#
# `flask` is the shipped bundle (unchanged: cap 100 of the 174 pages >= 400
# chars). `pandas` is the #290 addition: at cap 240 it is the only candidate
# that clears the distinctness gate (Test B, body-inside-any-other-page) at the
# 0.90 line — measured 240/240 = 1.000 distinct, 305 chunks, `{1: 240}` sections.
BUNDLES: tuple[tuple[str, int, str], ...] = (
    ("flask", 100, ""),
    ("pandas", 240, "pandas"),
)

# Measured on `/tmp/library_docs.json`, sha256 `340a9d88…6f1e9`: raw and
# transformed byte counts and the chunk count are in **bytes/chars as
# measured**, not the plan's mixed-unit estimates. A mismatch means the payload
# changed and the committed corpus would no longer be the subset measured.
# Keyed by (library, subdir) -> the five figures.
EXPECTED: dict[tuple[str, str], dict[str, int | float]] = {
    ("flask", ""): {
        "available": 174,
        "selected": 100,
        "raw_bytes": 199_849,
        "transformed_bytes": 204_686,
        "median_chars": 620,
    },
    ("pandas", "pandas"): {
        "available": 1_056,
        "selected": 240,
        "raw_bytes": 370_276,
        "transformed_bytes": 385_431,
        "median_chars": 1_081,
    },
}
# Chunk count is deliberately not pinned here: it depends on the chunker's
# heading semantics, not on the payload, and it is enforced against the
# committed tree by `tests/test_devdocs_supplement.py`.


def library_of(doc_id: str) -> str:
    """The library a `doc_id` belongs to (`flask` for `flask.api.index#flask.Flask`)."""
    return doc_id.split(".", 1)[0]


def select(records: list[dict], library: str, cap: int) -> tuple[list[dict], int]:
    """Return (selected records, available count) per the plan's subset rule.

    `len >= 400` on the raw payload and a cap applied after a `doc_id` sort, so
    the cap keeps the lowest ids deterministically.
    """
    bundle = sorted(
        (r for r in records if library_of(r["doc_id"]) == library),
        key=lambda r: r["doc_id"],
    )
    available = [r for r in bundle if len(r["doc_content"]) >= MIN_CHARS]
    return available[:cap], len(available)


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


def build_pages(
    records: list[dict], anchors: set[str], library: str, cap: int
) -> tuple[dict[str, bytes], int, list[dict]]:
    """Render one bundle into {stem: page bytes}, in memory; nothing written."""
    selected, available = select(records, library, cap)
    pages: dict[str, bytes] = {}
    for record in selected:
        stem = slug(record["doc_id"], anchors)
        if stem in pages:
            raise SystemExit(f"basename collision: {stem} from {record['doc_id']}")
        pages[stem] = render(record)
    assert_no_substring_relations(list(pages))
    return pages, available, selected


def acquire(source: Path, out: Path) -> dict:
    """Write every bundle to `<out>/<family>/` and return per-family counts."""
    records = json.loads(source.read_text(encoding="utf-8"))
    anchors = {r["doc_id"].split("#", 1)[1] for r in records if "#" in r["doc_id"]}

    # Build every bundle first: a collision in the second bundle must not leave
    # the first one written (`--out` stays empty on abort).
    built = []
    for library, cap, subdir in BUNDLES:
        pages, available, selected = build_pages(records, anchors, library, cap)
        built.append((library, cap, subdir, pages, available, selected))

    out.mkdir(parents=True, exist_ok=True)
    stats = {}
    for library, cap, subdir, pages, available, selected in built:
        target = out / subdir if subdir else out
        target.mkdir(parents=True, exist_ok=True)
        for stem, data in sorted(pages.items()):
            (target / f"{stem}.md").write_bytes(data)
        raw = sum(len(r["doc_content"].encode("utf-8")) for r in selected)
        stats[library] = {
            "library": library,
            "subdir": subdir,
            "cap": cap,
            "available": available,
            "selected": len(selected),
            "raw_bytes": raw,
            "transformed_bytes": sum(len(data) for data in pages.values()),
            "median_chars": statistics.median(len(r["doc_content"]) for r in selected),
            "pages": pages,
        }
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, type=Path, help="library_docs.json payload")
    parser.add_argument("--out", required=True, type=Path, help="corpus directory to write")
    args = parser.parse_args(argv)

    payload_sha = hashlib.sha256(args.source.read_bytes()).hexdigest()
    if payload_sha != PAYLOAD_SHA256:
        print(
            f"ERROR: payload sha256 {payload_sha} != pinned {PAYLOAD_SHA256} — "
            "report, do not commit.",
            file=sys.stderr,
        )
        return 1

    stats = acquire(args.source, args.out)
    mismatched = False
    for library, family in stats.items():
        expected = EXPECTED[(library, family["subdir"])]
        label = family["subdir"] or library
        print(f"[{label}] available: {family['available']} (expected {expected['available']})")
        print(f"[{label}] selected:  {family['selected']} (expected {expected['selected']})")
        print(f"[{label}] raw bytes: {family['raw_bytes']} (expected {expected['raw_bytes']})")
        print(
            f"[{label}] transformed bytes: {family['transformed_bytes']}"
            f" (expected {expected['transformed_bytes']})"
        )
        print(f"[{label}] median chars: {family['median_chars']} (expected {expected['median_chars']})")
        digest = hashlib.sha256(b"".join(v for _, v in sorted(family["pages"].items()))).hexdigest()
        print(f"[{label}] corpus sha256: {digest}")
        mismatched = mismatched or any(
            family[key] != expected[key]
            for key in ("available", "selected", "raw_bytes", "transformed_bytes", "median_chars")
        )
    if mismatched:
        print("ERROR: counts do not reproduce the measured subset — report, do not commit.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
