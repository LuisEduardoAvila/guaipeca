#!/usr/bin/env python3
"""Lint the expansion fixture and compare its two recorded arms (Phase A of #274).

Two modes, both over committed text:

  --lint
      gates 1-3 over the fixture only: token disjointness, corpus-token
      blacklist, length band. No records, no index, no retrieval. A violation
      exits 1, names every offending entry and token, and computes no metric.

  --a0 <record> --a1 <record>
      the append-only comparison of two ``--record-results`` records
      (``schema_version`` 1.4). Preconditions P1-P8, the entry-wise join by
      index, the rank-order walk, the per-entry table, five aggregate lines and
      the AC5 provenance objects. Appended results are rows of A1, never a
      re-sliced or re-scored list.

Prohibitions, asserted by tests: this module imports no ``guaipeca.*`` code,
never opens an index or a model, never reads ``~/.guaipeca/benchmark-data``,
never imports ``eval_retrieval``, and never reads a budget field
(``budget_hit``/``delivered_chars``/``chars_to_expected``/``recall@budget``).
``identity_id`` is read from the row and never substituted for a composed
value; P8 checks the recorded id against the composition of the row's own
fields and refuses a disagreement (a prefix-stripped id) rather than repairing
it. Nothing here hashes an identity or builds one to walk with.

Exit codes: 0 ok; 1 lint violation (or a report that drifts from a fresh
run under ``--check``); 2 precondition/refusal; 3 append or ``hit@1``
defect. A 1, 2 or 3 prints no metric.

The lint's tokenizer is the retrieval path's own call -- ``eval_retrieval``
scores BM25 through ``bm25s.tokenize`` with the library defaults at
``src/guaipeca/index.py:599`` (corpus) and ``:842`` (query), both passing no
override. A private stoplist here would certify tokens the retriever ignores,
or ignore tokens it scores; either way the gate would certify nothing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import bm25s
import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURE = ROOT / "benchmarks/fixture/expansion.yaml"
FIXTURE_CONFIG = ROOT / "benchmarks/fixture/config.yaml"

EXIT_OK = 0
EXIT_LINT = 1
EXIT_PRECONDITION = 2
EXIT_DEFECT = 3

GRAINS = ("chunk", "section", "file")
FIELDS = ("query", "corpus", "expect", "kind", "alternate", "evidence", "anchor")
EVIDENCE_SHAPE = re.compile(r"^[a-z0-9-]+:[0-9a-f]{16}$")
HEADING = re.compile(r"^#{1,6}\s")
# A PDF's converted text carries no ATX lines: ``Converter`` falls back to
# markitdown, whose headings are ``Chapter N · Title`` lines. Reading only
# ``#`` lines leaves the PDF contributing its filename stem and nothing else,
# so gate 2 would not cover the vocabulary of the one file three of ten
# entries declare. Line-anchored, not a stemmer: the gate must tokenize the
# way the retrieval path does (``tokens``), or it certifies nothing.
PDF_HEADING = re.compile(r"^\s*Chapter\s+\d+\b.*$", re.MULTILINE)
COMPOUND = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
RATIO_LOW, RATIO_HIGH = 0.5, 1.5
MIN_ALTERNATE_TOKENS = 3


class Refusal(Exception):
    """A precondition failure: exit 2, no metric printed."""


class Defect(Exception):
    """An append or hit@1 defect: exit 3, the defect table only."""


# ---------------------------------------------------------------------------
# Tokens, and the corpus vocabulary the gate reads
# ---------------------------------------------------------------------------


def tokens(text: str) -> set[str]:
    """The retrieval path's own call, same arguments as ``index.py:599,842``.

    ``bm25s.tokenize`` is invoked with the library defaults explicitly written
    out (``lower``, ``token_pattern``, ``stopwords="english"``, ``stemmer``),
    so an upgrade that changes a default reddens
    ``tests/test_compare_expansion.py`` instead of silently moving the gate.
    ``return_ids=False`` returns token strings rather than vocabulary ids;
    ``show_progress=False`` is what ``index.py`` passes too.
    """
    return set(
        bm25s.tokenize(
            text,
            lower=True,
            token_pattern=r"(?u)\b\w\w+\b",
            stopwords="english",
            stemmer=None,
            return_ids=False,
            show_progress=False,
        )[0]
    )


def corpus_tokens(fixture: dict) -> set[str]:
    """Tokens of every corpus filename and heading.

    Derived at run time so a corpus edit changes the blacklist with it. The
    corpus directory and its extensions come from ``benchmarks/fixture/config.yaml``
    by corpus name, resolved against the repository root (the config stores
    paths relative to it).

    Two sources, because the shipped fixture showed two gaps:

    * filename stems, split on ``_``/``-`` and on camel-case boundaries, so
      ``retention_policy`` contributes ``retention``. No shipped filename is
      camelCase, so the camel-case split contributes nothing on this corpus;
    * ``#``-heading lines in ``.md`` files, and ``Chapter N · Title`` lines in
      a converted PDF, which carries no ATX marks. Heading text enters whole:
      the heading ``DisableLegacyMode`` contributes only ``disablelegacymode``,
      not ``legacy`` or ``mode``; ``disable`` is in the vocabulary because
      ``faq.md`` carries the heading "Can I disable BM25?".

    The PDF's headings are read from the PDF's own text: ``pymupdf`` (a
    declared dependency) yields the page text, and ``Chapter N · Title`` lines
    are matched there. No ``guaipeca`` import: this module must not pull in the
    retrieval path, so ``Converter`` is not used -- and a corpus that cannot
    be read is a refusal, never a silently thinner vocabulary.
    """
    try:
        config = yaml.safe_load(FIXTURE_CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refusal(f"{FIXTURE_CONFIG}: missing; the corpus vocabulary cannot be derived")
    by_name = {c.get("name"): c for c in config.get("corpora", [])}
    found: set[str] = set()
    for name in fixture["corpora"]:
        corpus = by_name.get(name)
        if corpus is None:
            raise Refusal(f"{FIXTURE_CONFIG}: corpus {name!r} is not declared")
        base = Path(corpus["path"])
        if not base.is_absolute():
            base = ROOT / base
        if not base.is_dir():
            raise Refusal(f"{base}: corpus directory not found for {name!r}")
        extensions = tuple(corpus.get("extensions") or (".md", ".txt", ".pdf"))
        for path in sorted(base.iterdir()):
            if not path.is_file() or path.suffix.lower() not in extensions:
                continue
            for part in re.split(r"[_-]", path.stem):
                if part:
                    found |= tokens(part)
                for piece in COMPOUND.split(part or ""):
                    if piece:
                        found |= tokens(piece)
            if path.suffix.lower() == ".md":
                lines = path.read_text(encoding="utf-8").splitlines()
                found |= _heading_tokens(lines)
            elif path.suffix.lower() == ".pdf":
                found |= _heading_tokens(_converted_lines(path))
    return found


def _heading_tokens(lines: list[str]) -> set[str]:
    found: set[str] = set()
    for line in lines:
        if HEADING.match(line) or PDF_HEADING.match(line):
            found |= tokens(line.lstrip("# "))
    return found


def _converted_lines(path: Path) -> list[str]:
    """The PDF's own text, one string per line.

    ``pymupdf`` is the converter's own PDF reader and a declared dependency;
    reading it here rather than through ``guaipeca.converter`` keeps this
    module free of retrieval-path imports (asserted by the tests).
    """
    try:
        import pymupdf
    except ImportError:
        raise Refusal(
            f"{path}: pymupdf is needed to read this file's headings; without it "
            "the corpus vocabulary would miss them"
        )
    try:
        with pymupdf.open(str(path)) as document:
            return [line for page in document for line in page.get_text().splitlines()]
    except Exception as exc:
        raise Refusal(f"{path}: text extraction failed ({exc}); the corpus vocabulary is incomplete")


# ---------------------------------------------------------------------------
# The fixture
# ---------------------------------------------------------------------------


def load_fixture(path: Path) -> dict:
    """Read the raw fixture; the keys the loader drops are this tool's input."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refusal(f"fixture not found: {path}")
    except yaml.YAMLError as exc:
        raise Refusal(f"invalid YAML in {path}: {exc}")
    if not isinstance(data, dict):
        raise Refusal(f"{path}: expected a top-level mapping")
    grain = data.get("evidence_grain")
    if grain not in GRAINS:
        raise Refusal(f"{path}: evidence_grain must be one of {GRAINS}, got {grain!r}")
    entries = data.get("queries")
    if not isinstance(entries, list) or not entries:
        raise Refusal(f"{path}: expected a non-empty top-level 'queries' list")
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise Refusal(f"{path}: entry {i} is not a mapping")
        for field in FIELDS:
            if field not in entry:
                raise Refusal(f"{path}: entry {i} (query={entry.get('query')!r}): missing {field!r}")
        anchor = entry["anchor"]
        if not isinstance(anchor, dict) or not anchor.get("source_path") or not anchor.get("quote"):
            raise Refusal(f"{path}: entry {i}: anchor needs source_path and quote")
        if not EVIDENCE_SHAPE.match(str(entry["evidence"])):
            raise Refusal(
                f"{path}: entry {i}: evidence {entry['evidence']!r} is not "
                "'<corpus>:<16 hex>'"
            )
        if not str(entry["alternate"]).strip():
            raise Refusal(f"{path}: entry {i}: alternate is empty")
        if not isinstance(entry["expect"], list) or not entry["expect"]:
            raise Refusal(f"{path}: entry {i}: expect must be a non-empty list")
    return {"grain": grain, "entries": entries, "corpora": sorted({e["corpus"] for e in entries})}


# ---------------------------------------------------------------------------
# The lint: three gates, failures not warnings
# ---------------------------------------------------------------------------


def lint(fixture: dict, fixture_path: Path) -> list[str]:
    """Return one line per gate violation; empty means the fixture passes.

    Gate 1: ``tokens(alternate) & tokens(query) == set()``.
    Gate 2: ``(tokens(alternate) - tokens(query)) & corpus_tokens == set()``.
    Gate 3: ``0.5 <= |A|/|Q| <= 1.5`` and ``|A| >= 3``.
    """
    blacklist = corpus_tokens(fixture)
    problems: list[str] = []
    failures = 0
    print(f"fixture: {fixture_path}")
    print(f"grain: {fixture['grain']}")
    print(f"corpus tokens: {len(blacklist)} (filenames, headings)")
    for i, entry in enumerate(fixture["entries"]):
        query = str(entry["query"])
        alternate = str(entry["alternate"])
        q_tokens, a_tokens = tokens(query), tokens(alternate)
        label = f"entry {i:02d} (query={query!r})"
        gates: list[str] = []
        shared = q_tokens & a_tokens
        if shared:
            gates.append(f"gate 1 shared token(s) {sorted(shared)} also in the query")
        named = (a_tokens - q_tokens) & blacklist
        if named:
            gates.append(f"gate 2 corpus token(s) {sorted(named)} named from the corpus vocabulary")
        ratio = len(a_tokens) / len(q_tokens) if q_tokens else 0.0
        if len(a_tokens) < MIN_ALTERNATE_TOKENS:
            gates.append(
                f"gate 3 length: |A|={len(a_tokens)} below the floor of "
                f"{MIN_ALTERNATE_TOKENS}"
            )
        elif not RATIO_LOW <= ratio <= RATIO_HIGH:
            gates.append(
                f"gate 3 length: |A|={len(a_tokens)} |Q|={len(q_tokens)} "
                f"ratio={ratio:.2f} outside [{RATIO_LOW:.2f}, {RATIO_HIGH:.2f}]"
            )
        if gates:
            failures += 1
            problems.extend(f"{label}: {gate}" for gate in gates)
            print(f"entry {i:02d} FAIL  alternate={alternate!r}")
            for gate in gates:
                print(f"    {gate}")
        else:
            print(
                f"entry {i:02d} ok    |Q|={len(q_tokens)} |A|={len(a_tokens)} "
                f"ratio={ratio:.2f}"
            )
    passed = len(fixture["entries"]) - failures
    print(f"{passed} of {len(fixture['entries'])} entries pass")
    if problems:
        print("lint failed; no metric is computed", file=sys.stderr)
    return problems


# ---------------------------------------------------------------------------
# Records and preconditions
# ---------------------------------------------------------------------------


def load_record(path: Path, arm: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refusal(f"{arm} record not found: {path}")
    except json.JSONDecodeError as exc:
        raise Refusal(f"{arm} record is not JSON: {path}: {exc}")
    if not isinstance(data, dict):
        raise Refusal(f"{arm} record {path}: expected a top-level object")
    return data


def _report(record: dict, arm: str) -> dict:
    reports = record.get("reports")
    if not isinstance(reports, list) or len(reports) != 1:
        raise Refusal(
            f"{arm}: expected exactly one entry in 'reports', found "
            f"{len(reports) if isinstance(reports, list) else reports!r}; re-run with "
            "--modes dense"
        )
    return reports[0]


def _grain_of(record: dict, arm: str) -> str:
    rows = [
        row
        for per_query in _report(record, arm).get("per_query", [])
        for row in per_query.get("results", [])
    ]
    if not rows:
        raise Refusal(f"{arm}: no recorded result rows; re-run with --record-results")
    grains = {row.get("grain") for row in rows}
    if len(grains) != 1:
        raise Refusal(f"{arm}: rows carry mixed grains {sorted(map(str, grains))}")
    return grains.pop()


MISSING_ID = "missing"


def _strip_corpus_prefix(value: str, corpus: str) -> str:
    """The id with every leading ``<corpus>:`` removed."""
    prefix = f"{corpus}:"
    while value.startswith(prefix):
        value = value[len(prefix):]
    return value


def composed_identities(row: dict, grain: str, corpora: list[str]) -> set[str]:
    """What ``tools/evidence_identity.py`` would compose from this row's fields.

    Reproduced here to be checked *against* the recorded ``identity_id`` -- the
    way P7 checks the matcher against the harness's rank -- never to replace
    the recorded value, which is what the walk reads. Rule 1 there strips every
    leading ``<corpus>:`` and adds exactly one back for ``chunk``, so a doubled
    prefix composes to the same single-prefixed id and is accepted; ``section``
    prefixes the bare id once (a two-colon ``unstructured:<hex>`` therefore
    stays intact); ``file`` is ``source_path`` verbatim.
    """
    if grain == "chunk":
        value = row.get("chunk_id")
        if value is None:
            return {MISSING_ID}
        return {
            f"{corpus}:{_strip_corpus_prefix(str(value), corpus)}" for corpus in corpora
        }
    if grain == "section":
        value = row.get("section_id")
        if value is None:
            return {MISSING_ID}
        return {f"{corpus}:{value}" for corpus in corpora}
    value = row.get("source_path")
    return {MISSING_ID if value is None else str(value)}


def check_identities(
    rows: list[dict], arm: str, index: int, grain: str, corpora: list[str]
) -> None:
    """P8: every recorded ``identity_id`` is the composition of its own row.

    A record whose id lost its corpus prefix (``x`` where the fields compose
    ``<corpus>:x``) makes every A0 identity look new and reads yield 1.0 while
    each row's ``grain`` field still says ``chunk``, so P6 cannot see it. The
    check is a refusal (exit 2), not a repair: re-prefixing the value would let
    the tool *make* the two arms agree, which is the re-derivation §6.6
    forbids. P4 refuses a record that declares no corpora, so ``corpora`` is
    never empty here and there is no path that skips this check.
    """
    assert corpora, "P4 refuses an empty corpora list; P8 cannot be skipped"
    for row in rows:
        recorded = row.get("identity_id")
        allowed = composed_identities(row, grain, corpora)
        if recorded not in allowed:
            raise Refusal(
                f"{arm}: entry {index} rank {row.get('rank')}: identity_id "
                f"{recorded!r} is not the composition of the recorded fields "
                f"({sorted(allowed)}); a prefix-stripped or re-derived identity is "
                "refused, never repaired"
            )


def preconditions(fixture: dict, a0: dict, a1: dict, arm_paths: dict[str, Path]) -> dict:
    """P2-P8 plus the entry-wise join assertions; every failure is a refusal."""
    entries = fixture["entries"]
    for arm, record in (("A0", a0), ("A1", a1)):
        version = record.get("schema_version")
        if version != "1.4":
            raise Refusal(
                f"{arm} record {arm_paths[arm]} has schema_version {version!r}; the "
                "comparison needs recorded results -- re-run the arm with --record-results"
            )
        grain = _grain_of(record, arm)
        if grain != fixture["grain"]:
            raise Refusal(
                f"{arm}: rows are grain {grain!r} but the fixture declares "
                f"{fixture['grain']!r}"
            )

    report_a0, report_a1 = _report(a0, "A0"), _report(a1, "A1")
    for field in ("mode", "cutoffs", "max_k"):
        if report_a0.get(field) != report_a1.get(field):
            raise Refusal(
                f"A0 and A1 differ on {field}: {report_a0.get(field)!r} vs "
                f"{report_a1.get(field)!r}; both arms must be one mode at one cut"
            )

    corpora_a0 = {c.get("name"): c for c in a0.get("corpora", [])}
    corpora_a1 = {c.get("name"): c for c in a1.get("corpora", [])}
    if not corpora_a0 or not corpora_a1:
        # An empty list is not a match: P8 composes identities from the
        # declared corpora, so a record that declares none would skip the
        # prefix-stripped refusal and read yield 1.000 at exit 0. The fixture
        # names its corpora, so an empty list is a malformed record.
        raise Refusal(
            f"{'A0' if not corpora_a0 else 'A1'} record declares no corpora; the "
            "fixture names its corpora and P8 composes identities from them, so a "
            "record that declares none is refused rather than compared"
        )
    if sorted(corpora_a0) != sorted(fixture["corpora"]):
        raise Refusal(
            f"A0 record names corpora {sorted(corpora_a0)} but the fixture declares "
            f"{sorted(fixture['corpora'])}; the comparison needs the declared "
            "corpora to compose identities against"
        )
    if sorted(corpora_a0) != sorted(corpora_a1):
        raise Refusal(
            f"A0 and A1 name different corpora: {sorted(corpora_a0)} vs "
            f"{sorted(corpora_a1)}"
        )
    for name, corpus_a0 in corpora_a0.items():
        for field in ("chunks", "vectors"):
            if corpus_a0.get(field) != corpora_a1[name].get(field):
                raise Refusal(
                    f"corpora[{name!r}].{field} differs between arms: "
                    f"{corpus_a0.get(field)!r} vs {corpora_a1[name].get(field)!r}; "
                    "the arms were recorded against different index builds"
                )

    for arm, record, entry_key in (
        ("A0", a0, "query"),
        ("A1", a1, "alternate"),
    ):
        per_query = _report(record, arm).get("per_query", [])
        if len(per_query) != len(entries):
            raise Refusal(
                f"{arm}: {len(per_query)} per_query entries but the fixture has "
                f"{len(entries)}; the arm file is out of step with the fixture"
            )
        for i, (entry, pq) in enumerate(zip(entries, per_query)):
            if pq.get("query") != entry[entry_key]:
                raise Refusal(
                    f"{arm}: entry {i} query mismatch: record has {pq.get('query')!r}, "
                    f"fixture expects {entry[entry_key]!r}; the join is by entry index"
                )
            if list(pq.get("expect", [])) != list(entry["expect"]):
                raise Refusal(
                    f"{arm}: entry {i} expect mismatch: record has {pq.get('expect')!r}, "
                    f"fixture has {entry['expect']!r}"
                )
            rows = pq.get("results") or []
            if not rows:
                raise Refusal(f"{arm}: entry {i} has no recorded results")
            ranks = [row.get("rank") for row in rows]
            if sorted(ranks) != list(range(1, len(rows) + 1)):
                raise Refusal(
                    f"{arm}: entry {i} ranks are not the contiguous set 1..{len(rows)}: "
                    f"{ranks!r}; a truncated, budgeted or re-ranked row list is refused"
                )
            corpora = sorted(corpora_a0 if arm == "A0" else corpora_a1)
            check_identities(rows, arm, i, fixture["grain"], corpora)
            first = first_match_on_rows(rows, entry["expect"])
            if first != pq.get("rank"):
                raise Refusal(
                    f"{arm}: entry {i} matcher disagreement: rows say the first "
                    f"expect match is at rank {first!r}, the harness recorded "
                    f"{pq.get('rank')!r}; refusing to compare numbers the harness "
                    "would not reproduce"
                )
    return {"report_a0": report_a0, "report_a1": report_a1}


def first_match_on_rows(rows: list[dict], expect: list[str]) -> int | None:
    """1-based position of the first row whose source_path matches ``expect``.

    The harness's ``_matches`` (``tools/eval_retrieval.py:261-277``) checks
    ``source_path``/``location``/``filename``, each whole and as a basename. A
    recorded row carries only ``source_path`` of those three, and every fixture
    ``expect`` is a basename, so this is the same verdict -- and P7 checks that
    claim against the harness's recorded ``rank`` on both arms.
    """
    needles = [e.lower().strip() for e in expect if e and e.strip()]
    for position, row in enumerate(rows, start=1):
        path = str(row.get("source_path") or "").lower()
        keys = {path, path.rsplit("/", 1)[-1]}
        if any(needle in key for needle in needles for key in keys):
            return position
    return None


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------


def walk(rows0: list[dict], rows1: list[dict]) -> dict:
    """Partition R1 against R0 and itself, first occurrence wins in rank order."""
    identities0 = {row["identity_id"] for row in rows0}
    seen = set(identities0)
    new: list[dict] = []
    dupe_orig: list[dict] = []
    dupe_app: list[dict] = []
    for row in rows1:
        identity = row["identity_id"]
        if identity in identities0:
            dupe_orig.append(row)
        elif identity in seen:
            dupe_app.append(row)
        else:
            new.append(row)
            seen.add(identity)
    if len(new) + len(dupe_orig) + len(dupe_app) != len(rows1):
        raise Defect(
            f"append partition broke: new={len(new)} dupe_orig={len(dupe_orig)} "
            f"dupe_app={len(dupe_app)} against |R1|={len(rows1)}"
        )
    return {"new": new, "dupe_orig": dupe_orig, "dupe_app": dupe_app, "identities0": identities0}


def file_walk(rows0: list[dict], rows1: list[dict]) -> dict:
    """The same walk at file grain, on ``source_path`` read verbatim."""
    files0 = {str(row.get("source_path")) for row in rows0}
    seen = set(files0)
    new: list[str] = []
    for row in rows1:
        path = str(row.get("source_path"))
        if path not in seen:
            new.append(path)
            seen.add(path)
    return {"new": new}


def compare_entry(entry: dict, pq0: dict, pq1: dict) -> dict:
    rows0, rows1 = pq0["results"], pq1["results"]
    walked = walk(rows0, rows1)
    files = file_walk(rows0, rows1)
    total = len(rows1)
    evidence = str(entry["evidence"])
    evidence_rank0 = next(
        (row["rank"] for row in rows0 if row["identity_id"] == evidence), None
    )
    evidence_rank1 = next(
        (row["rank"] for row in rows1 if row["identity_id"] == evidence), None
    )
    new_ids = [row["identity_id"] for row in walked["new"]]
    hit0 = 1 if pq0.get("rank") == 1 else 0
    concatenated = list(rows0) + walked["new"]
    if concatenated[: len(rows0)] != rows0:
        raise Defect("the concatenation does not start with R0 row for row")
    hit_concat = 1 if first_match_on_rows(concatenated, entry["expect"]) == 1 else 0
    if hit0 != hit_concat:
        raise Defect(
            f"entry {entry['_index']:02d}: hit@1 moved when appended results were "
            f"included ({hit0} -> {hit_concat}); appending is not append-only"
        )
    identities1 = {row["identity_id"] for row in rows1}
    return {
        "entry_index": entry["_index"],
        "query": entry["query"],
        "alternate": entry["alternate"],
        "expect": list(entry["expect"]),
        "evidence": evidence,
        "r0": len(rows0),
        "r1": total,
        "new": len(walked["new"]),
        "dupe_orig": len(walked["dupe_orig"]),
        "dupe_app": len(walked["dupe_app"]),
        "yield": len(walked["new"]) / total if total else 0.0,
        "dupe_orig_rate": len(walked["dupe_orig"]) / total if total else 0.0,
        "dupe_app_rate": len(walked["dupe_app"]) / total if total else 0.0,
        "overlap": len(walked["identities0"] & identities1) / total if total else 0.0,
        "evidence_rank_a0": evidence_rank0,
        "evidence_rank_a1": evidence_rank1,
        "evidence_new": 1 if evidence in set(new_ids) else 0,
        "hit_at_1_a0": hit0,
        "hit_at_1_concat": hit_concat,
        "file_new": len(files["new"]),
        "file_yield": len(files["new"]) / total if total else 0.0,
        "new_ids": new_ids,
        "dupe_orig_ids": [row["identity_id"] for row in walked["dupe_orig"]],
        "dupe_app_ids": [row["identity_id"] for row in walked["dupe_app"]],
        "r0_ids": [row["identity_id"] for row in rows0],
        "r1_ids": [row["identity_id"] for row in rows1],
    }


def aggregates(results: list[dict], chunks: int) -> dict:
    total_r1 = sum(r["r1"] for r in results)
    new = sum(r["new"] for r in results)
    dupe_orig = sum(r["dupe_orig"] for r in results)
    dupe_app = sum(r["dupe_app"] for r in results)
    macro = sum(r["yield"] for r in results) / len(results) if results else 0.0
    r1_values = {r["r1"] for r in results}
    reference = None
    if len(r1_values) == 1 and chunks:
        k = r1_values.pop()
        reference = 1 - k / chunks
    return {
        "micro_yield": new / total_r1 if total_r1 else 0.0,
        "macro_yield": macro,
        "micro_dupe_orig_rate": dupe_orig / total_r1 if total_r1 else 0.0,
        "micro_dupe_app_rate": dupe_app / total_r1 if total_r1 else 0.0,
        "new": new,
        "dupe_orig": dupe_orig,
        "dupe_app": dupe_app,
        "total_r1": total_r1,
        "evidence_new": [r["entry_index"] for r in results if r["evidence_new"]],
        "reference_yield": reference,
        "n_entries": len(results),
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _ratio(value: float) -> str:
    return f"{value:.3f}"


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|")


def render_table(results: list[dict]) -> str:
    header = (
        "| entry | query | alternate | expect | evidence | |R0| | |R1| | new | dupe_orig | "
        "dupe_app | yield | dupe_orig_rate | dupe_app_rate | overlap | evidence_rank_A0 | "
        "evidence_rank_A1 | evidence_new | hit@1 A0 | hit@1 concat | file_new | file_yield |"
    )
    rule = "|" + "---|" * 21
    lines = [header, rule]
    for r in results:
        cells = [
            f"{r['entry_index']:02d}",
            r["query"],
            r["alternate"],
            ", ".join(r["expect"]),
            r["evidence"],
            r["r0"],
            r["r1"],
            r["new"],
            r["dupe_orig"],
            r["dupe_app"],
            _ratio(r["yield"]),
            _ratio(r["dupe_orig_rate"]),
            _ratio(r["dupe_app_rate"]),
            _ratio(r["overlap"]),
            r["evidence_rank_a0"],
            r["evidence_rank_a1"],
            r["evidence_new"],
            r["hit_at_1_a0"],
            r["hit_at_1_concat"],
            r["file_new"],
            _ratio(r["file_yield"]),
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    return "\n".join(lines)


def render_aggregates(agg: dict, chunk_count: int) -> str:
    named = ", ".join(f"{i:02d}" for i in agg["evidence_new"]) or "none"
    if agg["reference_yield"] is None:
        reference_line = "reference yield: n/a (|R1| is not constant across entries)"
    else:
        reference_line = (
            f"reference yield (1 - k/U, k = |R1|, U = {chunk_count}): "
            f"{_ratio(agg['reference_yield'])}"
        )
    return "\n".join(
        [
            f"micro yield: {agg['new']}/{agg['total_r1']} = {_ratio(agg['micro_yield'])}",
            f"macro yield (mean of per-entry yields): {_ratio(agg['macro_yield'])}",
            (
                f"micro dupe_orig_rate: {agg['dupe_orig']}/{agg['total_r1']} = "
                f"{_ratio(agg['micro_dupe_orig_rate'])}"
            ),
            (
                f"micro dupe_app_rate: {agg['dupe_app']}/{agg['total_r1']} = "
                f"{_ratio(agg['micro_dupe_app_rate'])}"
            ),
            (
                f"evidence_new: {len(agg['evidence_new'])} of {agg['n_entries']} "
                f"entries named: {named}"
            ),
            reference_line,
        ]
    )


def checked_sections(text: str) -> tuple[str, str]:
    """The per-entry table and the aggregate block, as the report carries them.

    The report hand-copies two blocks from this tool's output, so a fixture or
    record change leaves it stale silently. ``--check`` compares these two
    blocks against a fresh run; prose is not compared, because the report is
    an argument around the numbers, not a second rendering of them.
    """
    table = next(
        (line for line in text.splitlines() if line.startswith("| entry | query |")),
        None,
    )
    if table is None:
        raise Refusal("no per-entry table (a line starting '| entry | query |') to compare")
    rows: list[str] = []
    started = False
    for line in text.splitlines():
        if line == table:
            started = True
        if started:
            if not line.startswith("|"):
                break
            rows.append(line)
    aggregates = []
    for line in text.splitlines():
        # Fence-agnostic: the committed report fences the block, the tool's own
        # ``--md`` output does not, and the lines are the same six either way.
        if (line.startswith("micro ") or line.startswith("macro ")
                or line.startswith("evidence_new: ") or line.startswith("reference yield")):
            aggregates.append(line)
    return "\n".join(rows), "\n".join(aggregates)


def drift(rendered: str, report_text: str, report_path: Path) -> list[str]:
    """Lines of the report's table/aggregates that a fresh run does not produce."""
    table, aggregates = checked_sections(rendered)
    report_table, report_aggregates = checked_sections(report_text)
    problems: list[str] = []
    if table != report_table:
        problems.append(f"{report_path}: per-entry table drifts from a fresh run")
        problems.extend(_first_difference(table, report_table))
    if aggregates != report_aggregates:
        problems.append(f"{report_path}: aggregate block drifts from a fresh run")
        problems.extend(_first_difference(aggregates, report_aggregates))
    return problems


def _first_difference(expected: str, actual: str) -> list[str]:
    for i, (want, got) in enumerate(zip(expected.splitlines(), actual.splitlines()), start=1):
        if want != got:
            return [f"  line {i}: tool {want!r}", f"  line {i}: report {got!r}"]
    return [f"  line count: tool {len(expected.splitlines())}, report {len(actual.splitlines())}"]


def provenance_objects(results: list[dict]) -> list[dict]:
    objects = []
    for r in results:
        for identity in r["new_ids"]:
            rank = r["r1_ids"].index(identity) + 1
            objects.append(
                {
                    "entry_index": r["entry_index"],
                    "original_query": r["query"],
                    "alternate_query": r["alternate"],
                    "source_arm": "A1",
                    "trigger_result": None,
                    "identity_id": identity,
                    "rank_in_A1": rank,
                }
            )
    return objects


def worked_entry(results: list[dict]) -> dict:
    for r in results:
        if r["new"]:
            return r
    return results[0]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def compare(args: argparse.Namespace, fixture: dict, fixture_path: Path) -> int:
    problems = lint(fixture, fixture_path)
    if problems:
        return EXIT_LINT
    a0_path, a1_path = Path(args.a0), Path(args.a1)
    a0, a1 = load_record(a0_path, "A0"), load_record(a1_path, "A1")
    arm_paths = {"A0": a0_path, "A1": a1_path}
    checked = preconditions(fixture, a0, a1, arm_paths)

    per_query0 = checked["report_a0"]["per_query"]
    per_query1 = checked["report_a1"]["per_query"]
    for i, pq in enumerate(per_query0):
        ranks = [row["rank"] for row in pq["results"]]
        if ranks != list(range(1, len(ranks) + 1)):
            raise Defect(
                f"A0 entry {i:02d}: results are not in rank order (found {ranks!r}); "
                "the recorded list was re-sorted after the harness ranked it"
            )
    for i, pq in enumerate(per_query1):
        ranks = [row["rank"] for row in pq["results"]]
        if ranks != list(range(1, len(ranks) + 1)):
            raise Defect(
                f"A1 entry {i:02d}: results are not in rank order (found {ranks!r}); "
                "the appended list was re-sorted after the harness ranked it"
            )

    entries = []
    for i, entry in enumerate(fixture["entries"]):
        entry = dict(entry)
        entry["_index"] = i
        entries.append(compare_entry(entry, per_query0[i], per_query1[i]))

    chunks = checked["report_a0"].get("corpora") or a0.get("corpora") or []
    chunk_count = next((c.get("chunks") for c in chunks if c.get("name")), 0)
    agg = aggregates(entries, chunk_count)

    table = render_table(entries)
    aggregate_text = render_aggregates(agg, chunk_count)
    provenance = provenance_objects(entries)
    for item in provenance:
        if item["trigger_result"] is not None:
            raise Defect("A1 provenance carries a trigger result; A1 has no trigger")

    lines = [
        f"fixture: {fixture_path}",
        f"A0: {a0_path}",
        f"A1: {a1_path}",
        (
            f"grain: {fixture['grain']}  mode: {checked['report_a0'].get('mode')}  "
            f"cutoffs: {checked['report_a0'].get('cutoffs')}  max_k: "
            f"{checked['report_a0'].get('max_k')}"
        ),
        "",
        table,
        "",
        "## Aggregates",
        "",
        aggregate_text,
        "",
        "## Overlap report (reported, never a gate)",
        "",
        ", ".join(
            f"entry {r['entry_index']:02d}: {_ratio(r['overlap'])}" for r in entries
        ),
    ]
    worked = worked_entry(entries)
    lines += [
        "",
        f"## Worked entry {worked['entry_index']:02d}",
        "",
        f"R0 = {worked['r0_ids']}",
        "",
        f"R1 = {worked['r1_ids']}",
        "",
        f"new = {worked['new_ids']}",
        f"dupe_orig = {worked['dupe_orig_ids']}",
        f"dupe_app = {worked['dupe_app_ids']}",
        "",
        "## Provenance (one object per appended result)",
        "",
        "```json",
        json.dumps(provenance, indent=2),
        "```",
    ]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.check:
        report_path = Path(args.check)
        try:
            report_text = report_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise Refusal(f"{report_path}: report not found; nothing to drift-check")
        problems = drift(text, report_text, report_path)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            print("drift: the report is stale; regenerate its table and aggregates",
                  file=sys.stderr)
            return EXIT_LINT
        print(f"{report_path}: table and aggregates match a fresh run")
    if args.md:
        Path(args.md).write_text(text, encoding="utf-8")
        print(f"wrote {args.md}")
    if args.json:
        payload = {
            "fixture": str(fixture_path),
            "a0": str(a0_path),
            "a1": str(a1_path),
            "grain": fixture["grain"],
            "entries": entries,
            "aggregates": agg,
            "provenance": provenance,
            "worked_entry": worked["entry_index"],
        }
        Path(args.json).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.json}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Lint benchmarks/fixture/expansion.yaml (--lint) or compare its two "
            "recorded arms (--a0/--a1). Never runs retrieval and never reads an index."
        )
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE,
                        help=f"expansion fixture (default: {DEFAULT_FIXTURE})")
    parser.add_argument("--lint", action="store_true",
                        help="check gates 1-3 over the fixture text; no records needed")
    parser.add_argument("--a0", help="A0 record, schema_version 1.4 (the original arm)")
    parser.add_argument("--a1", help="A1 record, schema_version 1.4 (the alternate arm)")
    parser.add_argument("--md", help="write the markdown report here as well")
    parser.add_argument("--check", metavar="REPORT",
                        help="compare a report's per-entry table and aggregates with a fresh run")
    parser.add_argument("--json", help="write the machine-readable report here")
    args = parser.parse_args(argv)

    try:
        fixture = load_fixture(args.fixture)
        if args.lint:
            return EXIT_LINT if lint(fixture, args.fixture) else EXIT_OK
        if not args.a0 or not args.a1:
            print("error: pass --lint, or both --a0 and --a1 records", file=sys.stderr)
            return EXIT_PRECONDITION
        return compare(args, fixture, args.fixture)
    except Refusal as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_PRECONDITION
    except Defect as exc:
        print("defect table (no metric is computed):", file=sys.stderr)
        print(f"defect: {exc}", file=sys.stderr)
        return EXIT_DEFECT


if __name__ == "__main__":
    raise SystemExit(main())
