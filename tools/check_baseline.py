#!/usr/bin/env python3
"""G0 — the baseline identity gate for #287.

Run before an arm-3 report prints any number. Reads the committed payloads,
the fixture inputs and the corpus, compares each to the digest recorded in
``tests/test_scope_baseline_pins.py`` **and** each payload's
``reports[0].metrics`` to the published table, and

* exit 0 with ``G0: N artifacts match, 0 differences`` when nothing moved,
* exit 2, naming the file and the field, when anything did.

Exit 2, not 1: a broken baseline is "refuse to measure", a different outcome
from "the arm could not run". Nothing is written.

Usage:
    python3 tools/check_baseline.py [--root <tree>]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Kept as a literal, not imported from tests/, so the gate runs standalone and
# a test edit cannot silently relax the expectation the gate enforces.
PINNED_SHA256: dict[str, str] = {
    "benchmarks/scope-runs/unscoped.json":
        "1a1f247f31a143cd75e6f5965d6fa1bfc9584658ac808c8eaf3b40c2dbebb998",
    "benchmarks/scope-runs/oracle.json":
        "add430d905b19c52e3ea080b583bd4413074b46e59a6b943409e9e7690544b22",
    "benchmarks/scope-runs/wrong-ops.json":
        "e2f6f9ec903de1b637fe4101961741cbece5413f9e20600b4b3cb15c5c1f2176",
    "benchmarks/scope-runs/wrong-reference.json":
        "ee3ebe4f7b1e2e93b192f534e548cfdf2310da6709bff864e13a5da8c9253424",
    "benchmarks/scope-runs/wrong-usage.json":
        "e959c503c395bd44744b14fed353ae4975ccd7792595bafb1316f207fe6505bf",
    "benchmarks/scope-runs/degenerate.json":
        "e68302c383d265c6ac08c9614e445fccfe308911fb3fa120a564146f28025693",
    "benchmarks/scope-runs/sensitivity-2way.json":
        "64d4f00e49f6191d8ee03d30b9c002a569f19ee28075fe8d036b5fc31a797c26",
    "benchmarks/scope-runs/sensitivity-long-pdf-ops.json":
        "da275a781b2133fb93700f1daadd82926f0cbf1a4bb2494a87e5ccd37a4b1c0a",
    "benchmarks/scope-runs/sensitivity-changelog-usage.json":
        "d02b61bc755dea1837fd480da59cf0a7f6d1adbd83170a22b134656591235481",
    "benchmarks/scope-runs/dense-scoped-ops.json":
        "2535d79a354dbd3d753bb25d25d1284045b7a487b8832871b5e6ea611c72ab5c",
    "benchmarks/fixture/golden.yaml":
        "55bdb8156ea87ae4d49522276516d7738f66e1a15eff887f41bfdab059d4b5dc",
    "benchmarks/fixture/golden-domains.yaml":
        "b3c8069c6c504c754f945120a397c63db12865405d475850197c97a45e56cea9",
    "benchmarks/fixture/domains.yaml":
        "b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d",
    "benchmarks/fixture/domains.rationale.yaml":
        "436f0432003a7370c120271e3f235d2da7a094d4bcc8deea3ee954b11c621d17",
    "benchmarks/scope-runs/domains.override.yaml":
        "d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350",
    # The substrate the payloads were measured on (#287 review F8): an edit to
    # a corpus document moves retrieval without touching a payload, and the
    # eval config names the corpus, the model and the data dir.
    "benchmarks/fixture/config.yaml":
        "f6562b8ebbf189c582d2fab6b7b3f8e9657ff6bf2fafe4c89ed819f5289d96f7",
    "benchmarks/fixture/corpus/api_reference.md":
        "176044b5c247fb422ea65fcbc74bb3911cffdd52bb6dc0eeee234dd1734a388b",
    "benchmarks/fixture/corpus/changelog.md":
        "e648a7f43c9c2257bb3ef793961f7676b27c74976166a6db681e92ecc8ae5a7d",
    "benchmarks/fixture/corpus/config_guide.md":
        "68daf35c9e9e3089242521f3c1ae7f16358c68d005ff0c41c6a15783eb0f4fe5",
    "benchmarks/fixture/corpus/faq.md":
        "0042a4c82407e3e66ecd0d16ee8e428cc590cce3886a44f28ce006bda8a275bf",
    "benchmarks/fixture/corpus/long_pdf.pdf":
        "8cfa5c028fccaf400e5f48584d846e00b836e0289446f3cd9bcb36eca2f6d9ee",
    "benchmarks/fixture/corpus/overview.md":
        "6e6e74be11b6149b9817bd494d33760c6612eb4d296963025628193dc9a26908",
    "benchmarks/fixture/corpus/retention_policy.md":
        "1a708292cf6361544c59a9d83c24d1f397f5203b454c451d7e119774b9645388",
    "benchmarks/fixture/corpus/troubleshooting.md":
        "d983fcd73e14f1a8309d993215a7036e75e2b216d1ba2977ab29c3a91b793c90",
}

# The published table (domains-scope-report.md §0), every metric the payloads
# carry. The value layer used to compare hit@1 only; MRR@10, NDCG@10 and R@5
# move independently when the ranking moves, so all four are compared (#287
# review F7). The dense payload is a cross-check and only publishes hit@1.
PUBLISHED_METRICS: dict[str, dict[str, float]] = {
    "unscoped.json": {
        "hit@1": 0.560, "mrr@10": 0.750, "ndcg@10": 0.814, "recall@5": 1.000,
    },
    "oracle.json": {
        "hit@1": 0.920, "mrr@10": 0.960, "ndcg@10": 0.970, "recall@5": 1.000,
    },
    "wrong-ops.json": {
        "hit@1": 0.280, "mrr@10": 0.300, "ndcg@10": 0.305, "recall@5": 0.320,
    },
    "wrong-reference.json": {
        "hit@1": 0.160, "mrr@10": 0.160, "ndcg@10": 0.160, "recall@5": 0.160,
    },
    "wrong-usage.json": {
        "hit@1": 0.480, "mrr@10": 0.500, "ndcg@10": 0.505, "recall@5": 0.520,
    },
    "degenerate.json": {
        "hit@1": 0.560, "mrr@10": 0.750, "ndcg@10": 0.814, "recall@5": 1.000,
    },
    "sensitivity-2way.json": {
        "hit@1": 0.760, "mrr@10": 0.867, "ndcg@10": 0.901, "recall@5": 1.000,
    },
    "sensitivity-long-pdf-ops.json": {
        "hit@1": 0.840, "mrr@10": 0.920, "ndcg@10": 0.941, "recall@5": 1.000,
    },
    "sensitivity-changelog-usage.json": {
        "hit@1": 0.920, "mrr@10": 0.953, "ndcg@10": 0.965, "recall@5": 1.000,
    },
    "dense-scoped-ops.json": {"hit@1": 0.320},
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(root: Path) -> list[str]:
    """Return one line per difference; an empty list means the tree is intact."""
    differences: list[str] = []
    for relative, expected in sorted(PINNED_SHA256.items()):
        path = root / relative
        if not path.is_file():
            differences.append(f"{relative}: MISSING (pinned {expected})")
            continue
        actual = _sha256(path)
        if actual != expected:
            differences.append(
                f"{relative}: sha256 {actual} != pinned {expected}"
            )

    for name, expected_metrics in sorted(PUBLISHED_METRICS.items()):
        path = root / "benchmarks" / "scope-runs" / name
        if not path.is_file():
            differences.append(f"benchmarks/scope-runs/{name}: MISSING")
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            metrics = payload["reports"][0]["metrics"]
        except (json.JSONDecodeError, KeyError, IndexError) as exc:
            differences.append(
                f"benchmarks/scope-runs/{name}: cannot read reports[0].metrics "
                f"({type(exc).__name__})"
            )
            continue
        for metric, expected in sorted(expected_metrics.items()):
            actual = metrics.get(metric)
            if actual is None or abs(actual - expected) > 5e-4:
                differences.append(
                    f"benchmarks/scope-runs/{name}: {metric} {actual} != "
                    f"published {expected}"
                )
    return differences


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="G0: refuse the arm-3 report if the baseline moved (#287)."
    )
    ap.add_argument("--root", default=str(REPO_ROOT),
                    help="Tree to check (default: this repository)")
    args = ap.parse_args(argv)

    root = Path(args.root)
    differences = check(root)
    if differences:
        print(
            "G0: BASELINE MOVED — refusing to measure. "
            f"{len(differences)} difference(s):",
            file=sys.stderr,
        )
        for line in differences:
            print(f"  - {line}", file=sys.stderr)
        print("G0: no arm-3 number is printed.", file=sys.stderr)
        return 2

    print(
        f"G0: {len(PINNED_SHA256)} artifacts match, 0 differences"
    )
    for relative in sorted(PINNED_SHA256):
        print(f"  ok {relative} {PINNED_SHA256[relative]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
