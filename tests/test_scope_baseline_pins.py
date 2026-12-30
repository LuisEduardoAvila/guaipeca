"""The baseline guard for #287 (T1 digest pins, T2 the G0 gate).

Arm 3 must not be able to move the shipped baseline, and that has to be a
refusal, not a promise. Two layers:

* **T1** pins the twenty-four committed artifacts by ``sha256`` — the ten
  payloads, the fixture inputs and the corpus — and asserts the published
  metric table (``test_eval_scope.PUBLISHED_METRICS``) still holds. A change
  to any of them fails the suite.
* **T2** is ``G0``: a gate that reads the same twenty-four files and compares them
  to the same expectations, **exits 2** naming the file and field, and prints
  no number. A test that only ever passes is a gate nobody has seen close, so
  ``test_g0_fires_on_a_flipped_hit_at_1`` drives it red on purpose and
  ``test_g0_passes_on_the_committed_tree`` drives it green.

G0 is the check the arm-3 report runs *before* it prints a result: if a pin is
broken the run stops with exit 2 and no arm-3 payload is written.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCOPE_RUNS = REPO_ROOT / "benchmarks" / "scope-runs"
FIXTURE = REPO_ROOT / "benchmarks" / "fixture"
G0_SCRIPT = REPO_ROOT / "tools" / "check_baseline.py"

# Recorded at 0aca487ea74ac2adb93bd99fa3ea0ce2955149b1 (#286's branch), before
# any arm-3 file existed. If one of these moves, the baseline moved.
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
    # The fixture inputs the run reads: questions, oracle partition, taxonomy.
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
    # The substrate the payloads were measured on (review F8): a corpus edit
    # moves retrieval without touching a payload.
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

# The published table (domains-scope-report.md §0), every metric. G0 also
# compares the payload's own metrics against it, so flipping a metric fails the
# gate even when the file's digest table was regenerated to match. All four
# metrics are checked (#287 review F7); the dense cross-check publishes hit@1.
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

ROWS_SHA256 = "17da8c337e775831c561e932f37092fbdda8fad891b6857b58e79086f567f89d"
ARM3_SELECTION_A_SHA256 = (
    "a9ff297471b1846e6f11a01bc1c379fefb853e3461c7ea1be28fddc6d95e45b1"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_g0(root: Path = REPO_ROOT) -> tuple[int, str]:
    """Run the G0 gate against ``root``; return (exit code, output)."""
    proc = subprocess.run(
        [sys.executable, str(G0_SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


# ---- T1: the pins ---------------------------------------------------------


@pytest.mark.parametrize("relative", sorted(PINNED_SHA256))
def test_committed_artifact_digest_is_pinned(relative):
    path = REPO_ROOT / relative
    assert path.is_file(), f"pinned artifact is missing: {relative}"
    assert _sha256(path) == PINNED_SHA256[relative], (
        f"{relative} changed; the baseline moved and arm 3 may not be measured"
    )


def test_the_286_report_digests_are_the_pinned_ones():
    """The four digests #286 published equal the ones pinned here."""
    report = (FIXTURE / "domains-scope-report.md").read_text(encoding="utf-8")
    for relative in (
        "benchmarks/fixture/domains.yaml",
        "benchmarks/fixture/domains.rationale.yaml",
        "benchmarks/fixture/golden-domains.yaml",
        "benchmarks/scope-runs/domains.override.yaml",
    ):
        digest = PINNED_SHA256[relative]
        assert digest in report, f"{relative}'s digest is not in the #286 report"
        assert _sha256(REPO_ROOT / relative) == digest


def test_rows_digest_is_unchanged():
    """The oracle's payload carries the unscoped arm's question digest."""
    payload = json.loads((SCOPE_RUNS / "oracle.json").read_text(encoding="utf-8"))
    rows = payload["provenance"]["golden_set"]["rows_sha256"]
    assert rows == ROWS_SHA256


def test_arm3_rows_digest_is_unchanged():
    """Arm 3's payload carries the same questions as every other arm (F11)."""
    payload = json.loads((SCOPE_RUNS / "arm3-A.json").read_text(encoding="utf-8"))
    rows = payload["provenance"]["golden_set"]["rows_sha256"]
    assert rows == ROWS_SHA256


def test_arm3_selection_record_is_pinned():
    """The scope plan is one committed decision, not an editable table (F4)."""
    path = SCOPE_RUNS / "arm3-selection-A.json"
    assert _sha256(path) == ARM3_SELECTION_A_SHA256


# ---- T2: the gate, green on the committed tree ---------------------------


def test_g0_passes_on_the_committed_tree():
    code, output = run_g0()
    assert code == 0, output
    assert "G0: 24 artifacts match, 0 differences" in output


def test_g0_names_every_pinned_artifact():
    code, output = run_g0()
    assert code == 0, output
    for relative in PINNED_SHA256:
        assert Path(relative).name in output


# ---- T2: the gate, red on a flipped metric (the negative control) --------


def test_g0_fires_on_a_flipped_hit_at_1(tmp_path):
    """Oracle hit@1 0.920 -> 0.919 must be refused with exit 2.

    This is the negative control the plan requires: without it, G0 is a gate
    nobody has seen close.
    """
    import shutil

    (tmp_path / "benchmarks" / "scope-runs").mkdir(parents=True)
    (tmp_path / "benchmarks" / "fixture").mkdir(parents=True)
    for relative in PINNED_SHA256:
        source = REPO_ROOT / relative
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    oracle_path = tmp_path / "benchmarks" / "scope-runs" / "oracle.json"
    original = json.loads(oracle_path.read_text(encoding="utf-8"))
    assert original["reports"][0]["metrics"]["hit@1"] == pytest.approx(0.92)
    original["reports"][0]["metrics"]["hit@1"] = 0.919
    oracle_path.write_text(json.dumps(original, indent=2), encoding="utf-8")

    code, output = run_g0(tmp_path)
    assert code == 2, output
    assert "oracle.json" in output
    assert "hit@1" in output
    # A refused gate prints no pass line.
    assert "0 differences" not in output


def test_g0_fires_on_a_flipped_mrr(tmp_path):
    """The value layer checks all four metrics, not only hit@1 (review F7)."""
    import shutil

    for relative in PINNED_SHA256:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, target)

    oracle_path = tmp_path / "benchmarks" / "scope-runs" / "oracle.json"
    original = json.loads(oracle_path.read_text(encoding="utf-8"))
    original["reports"][0]["metrics"]["mrr@10"] = 0.959
    oracle_path.write_text(json.dumps(original, indent=2), encoding="utf-8")

    code, output = run_g0(tmp_path)
    assert code == 2, output
    assert "mrr@10" in output
    assert "0 differences" not in output


def test_g0_fires_on_a_flipped_dense_hit_at_1(tmp_path):
    import shutil

    for relative in PINNED_SHA256:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, target)

    dense_path = tmp_path / "benchmarks" / "scope-runs" / "dense-scoped-ops.json"
    original = json.loads(dense_path.read_text(encoding="utf-8"))
    original["reports"][0]["metrics"]["hit@1"] = 0.319
    dense_path.write_text(json.dumps(original, indent=2), encoding="utf-8")

    code, output = run_g0(tmp_path)
    assert code == 2, output
    assert "dense-scoped-ops.json" in output
    assert "hit@1" in output


def test_g0_fires_on_a_digest_only_change(tmp_path):
    """A byte change that leaves every field equal still fails the gate.

    The metric comparison is the second layer; the digest is the first. Here
    the payload is only reformatted, so the fields still match and the digest
    does not: G0 must still refuse.
    """
    import shutil

    for relative in PINNED_SHA256:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, target)

    payload = tmp_path / "benchmarks" / "scope-runs" / "wrong-ops.json"
    original = json.loads(payload.read_text(encoding="utf-8"))
    payload.write_text(json.dumps(original) + "\n", encoding="utf-8")

    code, output = run_g0(tmp_path)
    assert code == 2, output
    assert "wrong-ops.json" in output


def test_g0_refuses_a_missing_artifact(tmp_path):
    import shutil

    for relative in PINNED_SHA256:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, target)
    (tmp_path / "benchmarks" / "scope-runs" / "degenerate.json").unlink()

    code, output = run_g0(tmp_path)
    assert code == 2, output
    assert "degenerate.json" in output


def test_the_shipped_payload_table_still_holds():
    """Belt and braces: the table G0 compares against is the published one."""
    from tests.test_eval_scope import PUBLISHED_METRICS as SHIPPED

    metrics = ("hit@1", "mrr@10", "ndcg@10", "recall@5")
    for name, expected in PUBLISHED_METRICS.items():
        if name == "dense-scoped-ops.json":
            continue
        for position, metric in enumerate(metrics):
            assert SHIPPED[name][position] == pytest.approx(expected[metric]), (
                name, metric
            )


def test_json_cannot_replace_a_pinned_payload():
    """The write path refuses a pinned payload, not just G0 before a run (F7)."""
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import eval_retrieval as er

    protected = er._statically_protected_paths()
    assert (SCOPE_RUNS / "oracle.json").resolve() in protected
    with pytest.raises(SystemExit, match="pinned baseline payload"):
        er.check_output_paths(
            queries=None,
            config=str(FIXTURE / "config.yaml"),
            json_out=str(SCOPE_RUNS / "oracle.json"),
            answerable_json=None,
            answers=None,
            cache_dir=None,
        )


def test_rationale_columns_are_readable():
    """The selector's two columns exist and are strings (T5 depends on this)."""
    data = yaml.safe_load(
        (FIXTURE / "domains.rationale.yaml").read_text(encoding="utf-8")
    )
    for name, entry in data["documents"].items():
        assert isinstance(entry["cue"], str), name
        assert isinstance(entry["reason"], str), name
