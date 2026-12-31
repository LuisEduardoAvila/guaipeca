"""Project a fixture's per-page rationale into the index's domain override.

The rationale (`benchmarks/fixture-devdocs/domains.rationale.yaml`) is keyed by
`doc_id` because that is stable across every checkout; the override the index
reads is keyed by **path as walked**, because `guaipeca.domains` compares it
verbatim to the scan and nothing normalises. This tool is the map between the
two, and the only place the key form is derived (guaipeca#292).

    PYTHONPATH=src .venv/bin/python tools/project_domains.py --check
    PYTHONPATH=src .venv/bin/python tools/project_domains.py --write <path>

Run it from the repository root, like the benchmark runs: the override key is
the configured corpus path joined with the file, so a different working
directory yields a different (also valid) key form.

`--check` is the CI-shaped call: it checks the rationale's `partition_sha256`
pin, maps every rationale entry to exactly one scanned page, refuses a document
set that differs in either direction, and requires the derived override to pass
`check_override_keys(..., require_complete=True)` against the real scan.
`--write` writes the projected override to a path given on the command line —
and refuses a path inside any git work tree, so a keyed-to-this-machine file
cannot be committed by accident.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = REPO_ROOT / "benchmarks" / "fixture-devdocs"


def _inside_work_tree(path: Path) -> bool:
    """True when *path* sits inside a git work tree (this checkout or another)."""
    try:
        resolved = path.resolve()
    except OSError:
        return True
    return any((parent / ".git").exists() for parent in resolved.parents) or (
        resolved / ".git"
    ).exists()


def _page_doc_ids(corpus_dir: Path) -> dict[Path, str]:
    """Map each scanned page to the `doc_id` its heading carries.

    The corpus generator writes `## <doc_id>` as the page's first line; the
    heading is the only link between a stable id and a walked path.
    """
    ids: dict[Path, str] = {}
    for path in sorted(corpus_dir.rglob("*.md")):
        first = path.read_text(encoding="utf-8").split("\n", 1)[0]
        if not first.startswith("## "):
            raise SystemExit(f"{path}: first line is not a '## <doc_id>' heading")
        ids[path] = first[3:].strip()
    return ids


def partition_sha256(documents: dict) -> str:
    """Digest of the projected assignment: sorted ``doc_id: member`` lines.

    ``taxonomy_sha256`` pins the taxonomy's bytes; this pins the 340-page
    partition that projects onto it. A member flip changes the digest, so
    ``project`` can refuse a rationale whose assignment drifted from the pin.
    """
    lines = [
        f"{doc_id}: {entry['member']}" for doc_id, entry in sorted(documents.items())
    ]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def project(
    rationale_path: Path,
    config_path: Path,
) -> tuple[dict, dict]:
    """Return `(override_document, report)` or raise `SystemExit` naming the fault."""
    sys.path.insert(0, str(REPO_ROOT / "src"))

    from guaipeca.config import GuaipecaConfig
    from guaipeca.domains import (
        check_override_keys,
        load_overrides,
        load_taxonomy,
        taxonomy_path_for,
    )

    config = GuaipecaConfig.from_yaml(str(config_path))
    if len(config.corpora) != 1:
        raise SystemExit(
            f"{config_path}: expected one corpus, found {len(config.corpora)}"
        )
    corpus = config.corpora[0]
    corpus_dir = Path(corpus.path)
    if not corpus_dir.is_dir():
        raise SystemExit(
            f"{config_path}: corpus path {corpus.path!r} does not exist from "
            "this working directory (run from the repository root)"
        )

    taxonomy_path = taxonomy_path_for(config.config_path)
    if taxonomy_path is None or not taxonomy_path.exists():
        raise SystemExit(f"no taxonomy beside {config_path} (expected {taxonomy_path})")
    taxonomy = load_taxonomy(taxonomy_path)

    rationale = yaml.safe_load(rationale_path.read_text(encoding="utf-8"))
    documents = rationale.get("documents") or {}
    if not documents:
        raise SystemExit(f"{rationale_path}: no documents")

    by_doc_id = _page_doc_ids(corpus_dir)
    path_by_doc_id = {doc_id: path for path, doc_id in by_doc_id.items()}

    missing = sorted(set(documents) - set(path_by_doc_id))
    if missing:
        raise SystemExit(
            f"{len(missing)} rationale entr(y/ies) name no page in the corpus: "
            + ", ".join(missing[:3])
        )
    extra = sorted(set(path_by_doc_id) - set(documents))
    if extra:
        raise SystemExit(
            f"{len(extra)} page(s) carry no rationale entry: "
            + ", ".join(str(path_by_doc_id[doc_id]) for doc_id in extra[:3])
        )

    pinned_partition = rationale.get("partition_sha256")
    if not pinned_partition:
        raise SystemExit(f"{rationale_path}: no partition_sha256 pin")
    actual_partition = partition_sha256(documents)
    if pinned_partition != actual_partition:
        raise SystemExit(
            "the partition does not match its pin: a page's member changed "
            f"without updating partition_sha256\n  assignment: {actual_partition}"
            f"\n  pinned:     {pinned_partition}"
        )

    projected: dict[str, dict] = {}
    for doc_id, entry in documents.items():
        member = entry.get("member")
        if member == taxonomy.unknown_id:
            raise SystemExit(
                f"{doc_id}: {member} is the reserved report, not a stored classification"
            )
        if member not in taxonomy.ids:
            raise SystemExit(f"{doc_id}: {member!r} is not a member of {taxonomy_path}")
        key = str(Path(corpus.path) / path_by_doc_id[doc_id].relative_to(corpus_dir))
        projected[key] = {"domains": [member]}

    # Guard the projection with the index's own rule, completeness included: a
    # projection that emits one key per live page has no excuse to miss one.
    override_text = yaml.safe_dump(
        {"taxonomy_version": taxonomy.version, "documents": projected},
        sort_keys=True,
    )
    scratch = REPO_ROOT / ".project_domains.tmp.yaml"
    try:
        scratch.write_text(override_text, encoding="utf-8")
        overrides = load_overrides(scratch, taxonomy)
        scanned = [
            str(Path(corpus.path) / path.relative_to(corpus_dir))
            for path in by_doc_id
        ]
        mismatch = check_override_keys(
            overrides, corpus.path, scanned, require_complete=True
        )
    finally:
        scratch.unlink(missing_ok=True)
    if mismatch is not None:
        raise SystemExit(f"projected override is refused by check_override_keys: {mismatch}")

    counts: dict[str, int] = {}
    for entry in documents.values():
        counts[entry["member"]] = counts.get(entry["member"], 0) + 1

    return (
        {"taxonomy_version": taxonomy.version, "documents": projected},
        {
            "documents": len(projected),
            "pages": len(by_doc_id),
            "counts": dict(sorted(counts.items())),
            "corpus_root": corpus.path,
            "partition_sha256": actual_partition,
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rationale", type=Path, default=DEFAULT_DIR / "domains.rationale.yaml")
    parser.add_argument("--config", type=Path, default=None,
                        help="config to project against (default: a scratch dir "
                             "holding the taxonomy, so the committed config is "
                             "never the one a taxonomy sits beside)")
    parser.add_argument("--taxonomy", type=Path, default=None,
                        help="taxonomy to project against; default: generated by "
                             "tools/generate_domains_taxonomy.py into the scratch "
                             "dir (the taxonomy is not committed)")
    parser.add_argument("--check", action="store_true", help="validate only, print the report")
    parser.add_argument("--write", type=Path, default=None, help="write the override here")
    args = parser.parse_args(argv)

    if not args.check and args.write is None:
        parser.error("pass --check, --write <path>, or both")

    scratch_config = None
    config_path = args.config
    if config_path is None:
        import tempfile

        from generate_domains_taxonomy import taxonomy_bytes

        scratch = Path(tempfile.mkdtemp(prefix="project-domains-"))
        text = (DEFAULT_DIR / "config.yaml").read_text(encoding="utf-8")
        scratch_config = scratch / "config.yaml"
        scratch_config.write_text(text, encoding="utf-8")
        taxonomy_text = (
            args.taxonomy.read_text(encoding="utf-8")
            if args.taxonomy is not None
            else taxonomy_bytes().decode("utf-8")
        )
        (scratch / "domains.yaml").write_text(taxonomy_text, encoding="utf-8")
        config_path = scratch_config

    override, report = project(args.rationale, config_path)
    print(f"documents: {report['documents']}  pages: {report['pages']}")
    for member, count in report["counts"].items():
        print(f"  {member}: {count}")
    print(f"keys are relative to the walked root {report['corpus_root']!r}")
    print(f"partition matches its pin: {report['partition_sha256']}")

    if args.write is not None:
        target = args.write
        if _inside_work_tree(target):
            raise SystemExit(
                f"refusing to write {target}: the override's keys are this run's "
                "paths, so it is not commit-able; write it under the run folder's "
                "scratch directory instead"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "# Projected by tools/project_domains.py from "
            f"{args.rationale.name}; keys are the walked paths of this machine.\n"
            + yaml.safe_dump(override, sort_keys=True, allow_unicode=True),
            encoding="utf-8",
        )
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
