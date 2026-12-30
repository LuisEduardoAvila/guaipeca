"""The arm-3 selector (#287 T5): determinism, the refusals, the fixture pins.

A selector that *could* be handed the answer has not been shown not to use it.
The refusals below are the mechanism, not a comment: an input carrying
``expect:``, a ``domains:`` key, or a member description exits 1 and produces
no selection.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SELECTOR = REPO_ROOT / "tools" / "select_scope.py"
FIXTURE = REPO_ROOT / "benchmarks" / "fixture"
GOLDEN = FIXTURE / "golden.yaml"
RATIONALE = FIXTURE / "domains.rationale.yaml"

sys.path.insert(0, str(REPO_ROOT / "tools"))
import select_scope


def run_selector(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SELECTOR), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        check=False,
    )


def query_only_rows() -> list[dict]:
    """The selector's legitimate input: one query string per row, nothing else."""
    golden = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))["queries"]
    return [{"query": row["query"]} for row in golden]


def write_rows(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "rows.yaml"
    path.write_text(yaml.safe_dump({"queries": rows}), encoding="utf-8")
    return path


# ---- the refusals --------------------------------------------------------


def test_refuses_an_input_that_carries_expect(tmp_path):
    """The selector's input is the query text only; ``expect:`` is refused."""
    rows = query_only_rows()
    rows[0]["expect"] = ["api_reference.md"]
    path = write_rows(tmp_path, rows)

    proc = run_selector("--queries", str(path))

    assert proc.returncode == 1, proc.stdout
    assert "refuses" in proc.stderr
    assert "'expect'" in proc.stderr
    assert "row 1" in proc.stderr
    # No selection is produced.
    assert proc.stdout.strip() == ""


def test_refuses_a_domains_key(tmp_path):
    """A scope handed in is an oracle scope; the selector picks one itself."""
    rows = query_only_rows()
    rows[3]["domains"] = ["dom:reference@1"]
    path = write_rows(tmp_path, rows)

    proc = run_selector("--queries", str(path))

    assert proc.returncode == 1, proc.stdout
    assert "'domains'" in proc.stderr
    assert "row 4" in proc.stderr
    assert proc.stdout.strip() == ""


def test_refuses_a_member_description_in_the_row(tmp_path):
    rows = query_only_rows()
    rows[2]["description"] = "Reference for the public functions and error codes"
    path = write_rows(tmp_path, rows)

    proc = run_selector("--queries", str(path))

    assert proc.returncode == 1, proc.stdout
    assert "member description" in proc.stderr
    assert proc.stdout.strip() == ""


def test_refuses_the_golden_file_because_it_carries_expect():
    """The shipped golden set is refused as an input — by design.

    This is the sharpest form of the guarantee: the selector cannot read the
    fixture the arms are scored against, because that fixture carries the
    answer.
    """
    proc = run_selector("--queries", str(GOLDEN))

    assert proc.returncode == 1, proc.stdout
    assert "'expect'" in proc.stderr
    assert proc.stdout.strip() == ""


def test_refuses_a_rationale_that_carries_a_member_description(tmp_path):
    data = yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))
    data["documents"]["api_reference.md"]["member_description"] = (
        "Reference for the public functions, flags and error codes."
    )
    rationale_path = tmp_path / "rationale.yaml"
    rationale_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    path = write_rows(tmp_path, query_only_rows())

    proc = run_selector(
        "--queries", str(path), "--rationale", str(rationale_path)
    )

    assert proc.returncode == 1, proc.stdout
    assert "member description" in proc.stderr
    assert proc.stdout.strip() == ""


def test_refuses_a_rationale_without_cue_or_reason(tmp_path):
    data = yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))
    del data["documents"]["faq.md"]["cue"]
    rationale_path = tmp_path / "rationale.yaml"
    rationale_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    path = write_rows(tmp_path, query_only_rows())

    proc = run_selector(
        "--queries", str(path), "--rationale", str(rationale_path)
    )

    assert proc.returncode == 1, proc.stdout
    assert "'cue'" in proc.stderr


# ---- determinism ---------------------------------------------------------


def test_selection_is_byte_identical_across_runs(tmp_path):
    path = write_rows(tmp_path, query_only_rows())
    first = run_selector("--queries", str(path))
    second = run_selector("--queries", str(path))

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout


def test_selector_digest_is_stable_across_hash_seeds(tmp_path):
    """Determinism across processes, not just within one."""
    import os

    path = write_rows(tmp_path, query_only_rows())
    outputs = []
    for seed in ("0", "1", "12345"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        proc = subprocess.run(
            [sys.executable, str(SELECTOR), "--queries", str(path)],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        outputs.append(proc.stdout)
    assert len(set(outputs)) == 1


# ---- the record shape ----------------------------------------------------


def test_record_carries_the_plan_shape(tmp_path):
    path = write_rows(tmp_path, query_only_rows())
    proc = run_selector("--queries", str(path))
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)

    assert payload["rows"] == 25
    assert payload["weighting"] == select_scope.COMMITTED_WEIGHTING == "A"
    assert (payload["cue_weight"], payload["reason_weight"]) == (3, 1)
    for record in payload["selections"]:
        expected = {
            "query_sha256", "chosen_member", "chosen_document", "score",
            "margin", "abstain", "abstain_reason", "weighting",
            "rationale_sha256", "taxonomy_sha256", "candidates", "query",
            "query_idx",
        }
        assert set(record) == expected


def test_abstentions_are_the_measured_rows(tmp_path):
    """Variant A abstains on six rows; none of them is a *pick*."""
    path = write_rows(tmp_path, query_only_rows())
    payload = json.loads(run_selector("--queries", str(path)).stdout)
    abstaining = [
        record["query_idx"]
        for record in payload["selections"]
        if record["abstain"]
    ]
    assert abstaining == [3, 12, 15, 16, 22, 24]
    assert payload["abstentions"] == 6
    for record in payload["selections"]:
        if record["abstain"]:
            assert record["chosen_member"] is None
            assert record["chosen_document"] is None


def test_the_weighting_is_one_of_the_four_the_plan_measured():
    assert select_scope.WEIGHTINGS == {
        "A": (3, 1),
        "B": (3, 0),
        "C": (0, 1),
        "D": (1, 1),
    }
    assert select_scope.COMMITTED_WEIGHTING == "A"


# ---- variant C: the labels-only falsifier (review F3) --------------------


def test_labels_only_is_the_plan_variant_c(tmp_path):
    """The taxonomy labels alone pick almost nothing: 1/25, not 7/25.

    The first report called the ``reason``-only weighting "C (labels alone)";
    it was reason-only. This is the plan's C: the member ``label`` string is
    the only text the selector sees.
    """
    path = write_rows(tmp_path, query_only_rows())
    proc = run_selector("--queries", str(path), "--selector", "labels")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)

    assert payload["selector"] == "tools/select_scope.py --selector labels"
    assert payload["weighting"] == "labels"
    assert payload["rows"] == 25
    assert payload["abstentions"] == 23
    picks = {
        record["query_idx"]: record["chosen_member"]
        for record in payload["selections"]
        if not record["abstain"]
    }
    assert picks == {6: "dom:ops@1", 16: "dom:ops@1"}

    # Joined to the answers after selection: row 6 is right, row 16 is wrong.
    golden = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))["queries"]
    rationale = yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))
    correct = [
        index
        for index, member in picks.items()
        if member
        == rationale["documents"][golden[index - 1]["expect"][0]]["domains"][0]
    ]
    assert correct == [6]


def test_labels_only_reads_no_reason_or_cue_text(tmp_path):
    """Changing every cue/reason string leaves the labels-only picks intact."""
    data = yaml.safe_load(RATIONALE.read_text(encoding="utf-8"))
    for entry in data["documents"].values():
        entry["cue"] = "zzz cue text that matches nothing"
        entry["reason"] = "zzz reason text that matches nothing"
    rationale_path = tmp_path / "rationale.yaml"
    rationale_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    path = write_rows(tmp_path, query_only_rows())

    baseline = json.loads(
        run_selector("--queries", str(path), "--selector", "labels").stdout
    )
    altered = json.loads(
        run_selector(
            "--queries", str(path),
            "--selector", "labels",
            "--rationale", str(rationale_path),
        ).stdout
    )

    assert altered["selections"] == baseline["selections"]


def test_labels_only_never_reads_a_member_description(tmp_path):
    """The label is a name; the description is prose that names documents."""
    import copy

    data = yaml.safe_load(
        (FIXTURE / "domains.yaml").read_text(encoding="utf-8")
    )
    labels = select_scope.load_taxonomy_labels(FIXTURE / "domains.yaml")
    assert labels == {
        "dom:usage@1": "Usage and administration",
        "dom:reference@1": "API and release reference",
        "dom:ops@1": "Server operations and policy",
    }
    assert "dom:unknown@1" not in labels

    altered = copy.deepcopy(data)
    for entry in altered["domains"]:
        entry["description"] = "zzz prose naming every document"
    altered_path = tmp_path / "domains.yaml"
    altered_path.write_text(yaml.safe_dump(altered), encoding="utf-8")
    assert select_scope.load_taxonomy_labels(altered_path) == labels


def test_selector_reads_no_ground_truth_source():
    """The module imports no loader of the golden set or the taxonomy prose.

    A static check, because the refusal tests above only prove what the *CLI*
    does; this proves the module has no other way in.
    """
    text = SELECTOR.read_text(encoding="utf-8")
    for forbidden in (
        "golden-domains",
        "golden.yaml",
        '["expect"]',
        "[\"expect\"]",
        "load_golden_set",
    ):
        # `golden.yaml` may appear in a docstring path reference only; a read
        # of it would be `GOLDEN_PATH` or open(...).
        assert forbidden not in text, forbidden


# ---- tokenisation -------------------------------------------------------


def test_error_codes_and_trailing_underscore_identifiers_survive():
    """``E_RESTORE_77`` is one token; 2-char ``BM25`` is not dropped."""
    assert "e_restore_77" in select_scope.tokenize("E_RESTORE_77 error code")
    assert "bm25" in select_scope.tokenize("disable BM25")


def test_stopwords_do_not_count():
    assert select_scope.tokenize("What is the") == []
