"""Tests for the answerable-rate harness and its recorded fixture artifact.

Most tests use fake searchers and tiny deterministic subprocess scripts and
touch neither a network nor a generation model. Exceptions, each marked in its
own test: the fixture E2E builds a real index with the session embedding model
(``all-MiniLM-L6-v2``) and drives canned commands, and the replay tests read
the checked-in report and cache. No test calls an answerer or a judge model.
"""

from __future__ import annotations

import copy
import json
import shlex
import shutil
import socket
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_answerable as ea
import eval_retrieval as er

from guaipeca.config import CorpusConfig, GuaipecaConfig
from guaipeca.search import Searcher

FIXTURE_DIR = ROOT / "benchmarks" / "fixture"
CORPUS_DIR = FIXTURE_DIR / "corpus"
ANSWERS = FIXTURE_DIR / "answers.yaml"
GOLDEN = FIXTURE_DIR / "golden.yaml"
CANNED_ANSWERER = ROOT / "tests" / "fixtures" / "canned_answerer.py"
CANNED_JUDGE = ROOT / "tests" / "fixtures" / "canned_judge.py"
ANSWERER_PROMPT = ROOT / "benchmarks" / "answerable" / "prompts" / "answerer.md"
JUDGE_PROMPT = ROOT / "benchmarks" / "answerable" / "prompts" / "judge.md"
CHECKED_IN_REPORT = ROOT / "benchmarks" / "answerable" / "report.json"

# Canonical Stage B expectations, pinned here rather than read from the report
# (finding J1). The report names its own answers/golden files and records their
# hashes, so a report rewired to a trimmed pool — or with a whole mode removed
# from both `modes` and `reports` — is internally consistent. Replay accepts
# these as arguments, and the checked-in replay passes them, so changing the
# pool or the executed mode set requires deliberately bumping this lock.
STAGE_B_MODES = ("dense", "bm25", "hybrid")
# Headline rates pin the recorded number itself, not only its mode set
# (finding J10). Each entry is (answerable_rate, context_sufficient_rate) over
# the 24 unambiguous gold answers; the all-25 rate stays in the report.
STAGE_B_HEADLINE = {
    "dense": (22 / 24, 23 / 24),
    "bm25": (22 / 24, 22 / 24),
    "hybrid": (23 / 24, 1.0),
}
STAGE_B_ANSWERS_SHA256 = (
    "b0aef1c74b984f375b0af8df9bb3dcc7fb5c9e9ef162edb6256dc0636af55c9e"
)
STAGE_B_GOLDEN_SHA256 = (
    "55bdb8156ea87ae4d49522276516d7738f66e1a15eff887f41bfdab059d4b5dc"
)

STAGE_ID = "provider:model@temp0"
PROMPT = "Test prompt."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeSearcher:
    def __init__(self, chunks: dict[str, object]):
        self.chunks = chunks

    def get_chunk(self, chunk_id: str):
        value = self.chunks[chunk_id]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, dict):
            return value
        return {"text": value}


def _results(*chunk_ids: str | None) -> list[dict]:
    return [{"chunk_id": chunk_id} for chunk_id in chunk_ids]


def _command(script: Path) -> str:
    return shlex.join([sys.executable, str(script)])


def _write_script(tmp_path: Path, body: str, name: str = "cmd.py") -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return _command(path)


def _answer_request() -> dict:
    return ea.build_answer_request(
        PROMPT, "Default port for the server", [{"ordinal": 1, "text": "8080"}]
    )


def _judge_request(key_points: list[str] | None = None) -> dict:
    gold = {
        "answer": "The default port is 8080.",
        "key_points": key_points or ["parameter is port", "default is 8080", "range"],
    }
    return ea.build_judge_request(
        PROMPT,
        "Default port for the server",
        gold,
        "The default port is 8080.",
        [{"ordinal": 1, "text": "The port default is 8080."}],
    )


def _answers_data() -> dict:
    return yaml.safe_load(ANSWERS.read_text(encoding="utf-8"))


def _build_payload(mode_results, **overrides) -> dict:
    """A payload builder with the test defaults; overrides win."""
    kwargs = {
        "answerer_id": STAGE_ID,
        "judge_id": "provider:judge@temp0",
        "answerer_prompt": "answerer prompt",
        "judge_prompt": "judge prompt",
        "answerer_prompt_path": str(ANSWERER_PROMPT),
        "judge_prompt_path": str(JUDGE_PROMPT),
        "answers_path": str(ANSWERS),
        "answers_sha256": "a" * 64,
        "golden_set": str(GOLDEN),
        "golden_set_sha256": "b" * 64,
        "config_path": str(FIXTURE_DIR / "config.yaml"),
        "model_name": "all-MiniLM-L6-v2",
        "dimensions": 384,
        "cutoffs": [5, 10],
        "budget": 8000,
        "budget_origin": "config",
        "answerable_top_k": 50,
        "cache_dir": str(ROOT / "benchmarks" / "answerable" / "cache"),
        "cmd_timeout": 300,
        "generated_at": "2026-12-13T00:00:00+00:00",
    }
    kwargs.update(overrides)
    return ea.build_answerable_payload(mode_results, **kwargs)


def _full_record(
    query: str, kind: str, *, answerable: bool = True, mode: str = "dense"
) -> dict:
    """One complete per-query record, as ``answerable_mode`` writes it."""
    return {
        "query": query,
        "mode": mode,
        "kind": kind,
        "gold_sha256": "0" * 64,
        "context_sha256": "0" * 64,
        "chunk_ids": ["chunk-1"],
        "delivered_chars": 2,
        "stop": {"ordinal": None, "reason": "end"},
        "missing_chunk": None,
        "answer": "an answer",
        "answerable": answerable,
        "covered": [0] if answerable else [],
        "contradictions": [] if answerable else ["a contradiction"],
        "context_sufficient": True,
        "reason": "because",
        "answer_key": "a" * 64,
        "judge_key": "b" * 64,
        "answer_request_sha256": "c" * 64,
        "judge_request_sha256": "d" * 64,
    }


def _write_answers(tmp_path: Path, data: dict, name: str = "answers.yaml") -> Path:
    path = tmp_path / name
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return path


def _evidence_targets(entry: dict) -> list[tuple[Path, int]]:
    targets = []
    for value in entry["evidence"]:
        file_part, _, number = value.rpartition(":")
        targets.append((CORPUS_DIR / file_part, int(number)))
    return targets


def _assert_evidence_resolves(entry: dict) -> None:
    import pymupdf

    for path, number in _evidence_targets(entry):
        assert path.is_file(), f"evidence file does not exist: {path}"
        if path.suffix.lower() == ".pdf":
            with pymupdf.open(str(path)) as document:
                assert 1 <= number <= document.page_count, (path, number)
                assert document[number - 1].get_text().strip(), (path, number)
        else:
            lines = path.read_text(encoding="utf-8").splitlines()
            assert 1 <= number <= len(lines), (path, number)
            assert lines[number - 1].strip(), (path, number)


# ---------------------------------------------------------------------------
# 1-5: delivery walk
# ---------------------------------------------------------------------------


def test_delivery_set_is_a_prefix_that_stops_at_the_first_over_budget():
    searcher = FakeSearcher({"a": "x" * 6, "b": "y" * 5, "c": "z" * 1})
    out = ea.deliver_context(searcher, _results("a", "b", "c"), 8)

    assert out["chunk_ids"] == ["a"]
    assert out["delivered_chars"] == 6
    assert out["stop"] == {"ordinal": 2, "reason": "budget"}
    assert out["missing_chunk"] is None
    assert [item["ordinal"] for item in out["context"]] == [1]
    # Negative control: "c" fits after "b", but a prefix never skips "b".
    assert "c" not in out["chunk_ids"]


def test_delivery_set_charges_full_chunk_text_not_summary():
    text = "L" * 20
    searcher = FakeSearcher({"a": {"text": text, "summary": "short"}})

    out = ea.deliver_context(searcher, _results("a"), 20)
    assert out["delivered_chars"] == len(text)
    assert out["context"][0]["text"] == text

    # Negative control: a budget that fits the summary but not the text
    # excludes the chunk; the summary is never charged.
    out_tight = ea.deliver_context(searcher, _results("a"), 5)
    assert out_tight["chunk_ids"] == []
    assert out_tight["stop"] == {"ordinal": 1, "reason": "budget"}


@pytest.mark.parametrize("value", ["", None], ids=["empty", "none"])
def test_delivery_set_stops_on_missing_or_empty_chunk(value):
    searcher = FakeSearcher({"a": value, "b": "fits"})
    out = ea.deliver_context(searcher, _results("a", "b"), 100)

    assert out["context"] == []
    assert out["chunk_ids"] == []
    assert out["delivered_chars"] == 0
    assert out["stop"] == {"ordinal": 1, "reason": "missing"}
    assert out["missing_chunk"] == "a"
    # Negative control: no skip to the later fitting chunk "b".
    assert "b" not in out["chunk_ids"]


def test_delivery_set_aborts_on_get_chunk_error():
    """A raising lookup is an infrastructure error, not missing evidence."""
    searcher = FakeSearcher(
        {"a": RuntimeError("chunk lookup failed"), "b": "fits"}
    )
    # Negative control: it must not be recorded as a missing-chunk stop.
    with pytest.raises(SystemExit, match="get_chunk.*chunk lookup failed"):
        ea.deliver_context(searcher, _results("a", "b"), 100)


def test_delivery_set_stops_on_result_without_chunk_id():
    searcher = FakeSearcher({"b": "fits"})
    out = ea.deliver_context(searcher, _results(None, "b"), 100)

    assert out["chunk_ids"] == []
    assert out["stop"] == {"ordinal": 1, "reason": "missing"}
    assert out["missing_chunk"] == "<no chunk_id>"
    # Negative control: an unidentified result is not charged 0 and skipped.
    assert "b" not in out["chunk_ids"]


def test_delivery_set_empty_when_first_chunk_exceeds_budget():
    searcher = FakeSearcher({"a": "x" * 5})
    out = ea.deliver_context(searcher, _results("a"), 2)

    assert out["context"] == []
    assert out["chunk_ids"] == []
    assert out["delivered_chars"] == 0
    assert out["stop"] == {"ordinal": 1, "reason": "budget"}
    # Negative control: no partial chunk and no fallback delivery.
    assert out["missing_chunk"] is None


def test_delivery_matches_result_char_sizes_semantics():
    searcher = FakeSearcher(
        {
            "a": "abcd",
            "b": "",
            "c": "ef",
            "d": "",
            "e": "gh",
        }
    )
    results = _results("a", "b", "c", "d", "e")

    sizes, _missing, has_text = er.result_char_sizes(searcher, results)
    out = ea.deliver_context(searcher, results, 1000)

    first_gap = next(
        (i for i, has in enumerate(has_text) if not has), len(results)
    )
    assert out["chunk_ids"] == ["a"]
    assert out["delivered_chars"] == sum(sizes[:first_gap])
    assert out["stop"] == {"ordinal": first_gap + 1, "reason": "missing"}
    # Every delivered result charged a positive full-text size.
    assert all(sizes[i] > 0 for i in range(len(out["chunk_ids"])))
    # Negative control: the later fitting chunk after the gap is not delivered.
    assert "e" not in out["chunk_ids"]


# ---------------------------------------------------------------------------
# 6-8: hashes and cache key
# ---------------------------------------------------------------------------


def test_context_sha256_is_order_and_ordinal_sensitive():
    context = [
        {"ordinal": 1, "text": "alpha"},
        {"ordinal": 2, "text": "beta"},
    ]
    digest = ea.context_sha256(context)

    assert len(digest) == 64
    assert digest == ea.context_sha256(
        [
            {"ordinal": 1, "text": "alpha"},
            {"ordinal": 2, "text": "beta"},
        ]
    )
    # Negative controls: reorder and renumber both change the hash.
    assert digest != ea.context_sha256(list(reversed(context)))
    assert digest != ea.context_sha256(
        [{"ordinal": 2, "text": "alpha"}, {"ordinal": 1, "text": "beta"}]
    )


def test_cache_key_covers_every_input():
    request = _answer_request()
    base = ea.cache_key("answer", STAGE_ID, request, PROMPT, "dense")

    variants = {
        "query": ea.cache_key(
            "answer",
            STAGE_ID,
            {**request, "query": "another query"},
            PROMPT,
            "dense",
        ),
        "context": ea.cache_key(
            "answer",
            STAGE_ID,
            {**request, "context": [{"ordinal": 1, "text": "different"}]},
            PROMPT,
            "dense",
        ),
        "id": ea.cache_key(
            "answer", "other:model@temp0", request, PROMPT, "dense"
        ),
        "prompt": ea.cache_key(
            "answer", STAGE_ID, request, PROMPT + " changed", "dense"
        ),
        "stage": ea.cache_key("judge", STAGE_ID, request, PROMPT, "dense"),
        "mode": ea.cache_key("answer", STAGE_ID, request, PROMPT, "hybrid"),
    }

    # Every input changes the key, and the key is deterministic.
    assert len({base, *variants.values()}) == 7
    assert base == ea.cache_key("answer", STAGE_ID, request, PROMPT, "dense")


def test_cache_key_matches_a_fixed_vector():
    prompt = "You answer one question."
    request = {
        "protocol": ea.PROTOCOL,
        "stage": "answer",
        "prompt": prompt,
        "query": "Default port for the server",
        "context": [{"ordinal": 1, "text": "The default port is 8080."}],
    }

    # A canonicalization change (key order, separators, whitespace) breaks this
    # literal, which is the point of the lock.
    assert (
        ea.cache_key("answer", STAGE_ID, request, prompt, "dense")
        == "b20e974fa934cc58cedb9d657ba78f9b7177e011e0a047ab5b0d71a72027c6a1"
    )
    assert (
        ea.request_sha256(request)
        == "dfde52341b136e462a14d892793606ba179ad3ff68055b94f4a94db7f1b95151"
    )


# ---------------------------------------------------------------------------
# 9-10: cache read/write and readonly semantics
# ---------------------------------------------------------------------------


def _sentinel_script(tmp_path: Path) -> tuple[str, Path]:
    sentinel = tmp_path / "ran.sentinel"
    body = (
        "import json\n"
        "import sys\n"
        "json.load(sys.stdin)\n"
        "with open(sys.argv[1], 'w', encoding='utf-8') as handle:\n"
        "    handle.write('ran')\n"
        "print(json.dumps({'answer': 'from-sentinel'}))\n"
    )
    return _write_script(tmp_path, body), sentinel


def test_readonly_cache_miss_is_an_error_and_runs_nothing(tmp_path):
    command, sentinel = _sentinel_script(tmp_path)
    cache_dir = tmp_path / "cache"
    request = _answer_request()

    with pytest.raises(SystemExit) as excinfo:
        ea.run_stage_cached(
            "answer",
            request,
            stage_id=STAGE_ID,
            prompt=PROMPT,
            cache_dir=cache_dir,
            command=command,
            readonly=True,
            query=request["query"],
            mode="dense",
        )

    message = str(excinfo.value)
    assert "cache miss" in message
    assert request["query"] in message
    assert "--judge-cache-readonly" in message
    # Negative controls: the sentinel command never ran and no entry was
    # written on a readonly miss.
    assert not sentinel.exists()
    assert not cache_dir.exists()


def test_cache_hit_does_not_run_the_command(tmp_path):
    command, sentinel = _sentinel_script(tmp_path)
    cache_dir = tmp_path / "cache"
    request = _answer_request()
    key = ea.write_cache_entry(
        cache_dir,
        stage="answer",
        stage_id=STAGE_ID,
        request=request,
        prompt=PROMPT,
        mode="dense",
        response={"answer": "cached answer"},
    )

    response, used_key, used_delivery = ea.run_stage_cached(
        "answer",
        request,
        stage_id=STAGE_ID,
        prompt=PROMPT,
        cache_dir=cache_dir,
        command=command,
        readonly=False,
        query=request["query"],
        mode="dense",
    )

    assert response == {"answer": "cached answer"}
    assert used_key == key
    assert used_delivery is None, "an answer entry records no delivery block"
    assert (cache_dir / "answer" / f"{key}.json").is_file()
    # Negative control: the hit path never executed the command.
    assert not sentinel.exists()


def test_pre_delivery_judge_entry_is_a_miss_not_a_hit(tmp_path):
    """A judge entry without a delivery block cannot back a replayable report.

    Accepting it as a hit let a re-record publish a report whose own replay
    rejects it. It is now a miss: readonly refuses, a re-record re-asks and
    rewrites the entry with the delivery block.
    """
    sentinel = tmp_path / "ran.sentinel"
    command = _write_script(
        tmp_path,
        "import json\n"
        "import sys\n"
        "json.load(sys.stdin)\n"
        "open(sys.argv[1], 'w', encoding='utf-8').write('ran')\n"
        "print(json.dumps({'answerable': True, 'covered': [0, 1, 2], "
        "'contradictions': [], 'context_sufficient': True, "
        "'reason': 'repaired'}))\n",
    ) + f" {shlex.quote(str(sentinel))}"

    request = _judge_request(["a", "b", "c"])
    cache_dir = tmp_path / "cache"
    key = ea.write_cache_entry(
        cache_dir,
        stage="judge",
        stage_id=STAGE_ID,
        request=request,
        prompt=PROMPT,
        mode="dense",
        response={
            "answerable": True,
            "covered": [0, 1, 2],
            "contradictions": [],
            "context_sufficient": True,
            "reason": "old",
        },
        delivery=None,
    )
    entry = cache_dir / "judge" / f"{key}.json"
    assert "delivery" not in json.loads(entry.read_text(encoding="utf-8"))

    delivery = {
        "context": [{"ordinal": 1, "text": "the port default is 8080"}],
        "chunk_ids": ["chunk-1"],
        "delivered_chars": len("the port default is 8080"),
        "stop": {"ordinal": None, "reason": "end"},
        "missing_chunk": None,
    }

    # Readonly must not silently return the stale entry.
    with pytest.raises(SystemExit, match="no delivery block"):
        ea.run_stage_cached(
            "judge",
            request,
            stage_id=STAGE_ID,
            prompt=PROMPT,
            cache_dir=cache_dir,
            command=command,
            readonly=True,
            query=request["query"],
            mode="dense",
            delivery=delivery,
        )
    assert not sentinel.exists(), "readonly must not run the command"

    # A re-record treats it as a miss, re-asks and stores the delivery block.
    response, used_key, used_delivery = ea.run_stage_cached(
        "judge",
        request,
        stage_id=STAGE_ID,
        prompt=PROMPT,
        cache_dir=cache_dir,
        command=command,
        readonly=False,
        query=request["query"],
        mode="dense",
        delivery=delivery,
    )
    assert used_key == key
    assert used_delivery == delivery
    assert response["reason"] == "repaired"
    assert sentinel.is_file()
    repaired = json.loads(entry.read_text(encoding="utf-8"))
    assert repaired["delivery"] == delivery
    assert repaired["response"]["reason"] == "repaired"


# ---------------------------------------------------------------------------
# 11-16: subprocess protocol and verdict validation
# ---------------------------------------------------------------------------


def test_stage_nonzero_exit_is_an_error(tmp_path):
    command = _write_script(
        tmp_path,
        "import sys\n"
        "sys.stderr.write('boom line\\n')\n"
        "sys.exit(3)\n",
    )

    with pytest.raises(SystemExit) as excinfo:
        ea.run_stage(
            "answer", _answer_request(), command, query=_answer_request()["query"],
            mode="dense",
        )

    message = str(excinfo.value)
    assert "exited 3" in message
    assert "answer" in message
    assert _answer_request()["query"] in message
    assert "boom line" in message
    # Negative control: the failure is not translated into a verdict.
    assert "answerable" not in message


def test_stage_invalid_json_is_an_error(tmp_path):
    command = _write_script(
        tmp_path, "print('not json at all')\n"
    )

    with pytest.raises(SystemExit) as excinfo:
        ea.run_stage("answer", _answer_request(), command)

    message = str(excinfo.value)
    assert "invalid JSON" in message
    assert "answer" in message
    # Negative control: a broken answerer never becomes answerable=false.
    assert "answerable" not in message


def test_stage_missing_field_is_an_error(tmp_path):
    answer_command = _write_script(tmp_path, "print('{}')\n", name="answer.py")
    judge_command = _write_script(
        tmp_path,
        "import json\n"
        "print(json.dumps({'answerable': True, 'contradictions': [], "
        "'context_sufficient': True, 'reason': 'x'}))\n",
        name="judge.py",
    )

    with pytest.raises(SystemExit, match="missing field 'answer'"):
        ea.run_stage("answer", _answer_request(), answer_command)

    # Negative control: both stages name the field they are missing.
    with pytest.raises(SystemExit, match="missing field 'covered'"):
        ea.run_stage("judge", _judge_request(), judge_command)


def test_judge_covered_index_out_of_range_is_an_error(tmp_path):
    command = _write_script(
        tmp_path,
        "import json\n"
        "print(json.dumps({'answerable': False, 'covered': [0, 99], "
        "'contradictions': [], 'context_sufficient': True, "
        "'reason': 'out of range'}))\n",
    )

    with pytest.raises(SystemExit) as excinfo:
        ea.run_stage("judge", _judge_request(["a", "b", "c"]), command)

    message = str(excinfo.value)
    assert "outside 0..2" in message
    assert "99" in message
    # Negative control: the out-of-range verdict is rejected, never scored.
    assert "answerable=false" not in message


@pytest.mark.parametrize(
    ("covered", "fragment"),
    [
        ([0, 0], "duplicate index 0"),
        ([True], "non-integer index"),
        ([-1], "outside 0..2"),
    ],
)
def test_judge_covered_duplicate_or_bool_is_an_error(covered, fragment):
    response = {
        "answerable": False,
        "covered": covered,
        "contradictions": [],
        "context_sufficient": True,
        "reason": "invalid index",
    }

    # Negative control: each malformed index list is rejected before the
    # answerable pass rule is even considered.
    with pytest.raises(ValueError, match=fragment):
        ea.validate_judge_response(response, ["a", "b", "c"])


@pytest.mark.parametrize(
    ("answerable", "covered", "fragment"),
    [
        (True, [0], "not covered"),
        (False, [0, 1, 2], "sets answerable=false"),
        (1, [0, 1, 2], "must be a boolean"),
    ],
    ids=["true-with-gap", "false-with-full-coverage", "non-bool"],
)
def test_judge_answerable_must_match_the_pass_rule(answerable, covered, fragment):
    response = {
        "answerable": answerable,
        "covered": covered,
        "contradictions": [],
        "context_sufficient": True,
        "reason": "inconsistent",
    }

    # Negative control: a verdict that disagrees with its own fields is a
    # malformed verdict, never a recorded false.
    with pytest.raises(ValueError, match=fragment):
        ea.validate_judge_response(response, ["a", "b", "c"])


def test_context_sufficient_does_not_change_the_pass():
    full = {
        "answerable": True,
        "covered": [0, 1, 2],
        "contradictions": [],
        "context_sufficient": True,
        "reason": "complete",
    }
    flipped = {**full, "context_sufficient": False}

    assert ea.validate_judge_response(full, ["a", "b", "c"])["answerable"] is True
    assert ea.validate_judge_response(flipped, ["a", "b", "c"])["answerable"] is True

    records_true = [
        {"kind": "table", "answerable": True, "context_sufficient": True}
    ]
    records_false = [
        {"kind": "table", "answerable": True, "context_sufficient": False}
    ]
    # Negative control: flipping the diagnostic flag changes only the
    # diagnostic rate, never the answerable rate.
    assert (
        ea.aggregate_answerable(records_true)["answerable_rate"]
        == ea.aggregate_answerable(records_false)["answerable_rate"]
        == 1.0
    )
    assert (
        ea.aggregate_answerable(records_false)["context_sufficient_rate"] == 0.0
    )


# ---------------------------------------------------------------------------
# 18: request isolation
# ---------------------------------------------------------------------------


def test_answerer_request_has_no_gold_paths_or_ids():
    context = [
        {
            "ordinal": 1,
            "text": "The default port is 8080.",
            "source_path": "secret.md",
            "chunk_id": "chunk-1",
            "filename": "secret.md",
        }
    ]
    request = ea.build_answer_request(PROMPT, "Default port", context)

    assert set(request) == {
        "protocol",
        "stage",
        "prompt",
        "query",
        "context",
    }
    assert set(request["context"][0]) == {"ordinal", "text"}
    assert "secret.md" not in json.dumps(request)

    response = ea.run_stage(
        "answer", request, _command(CANNED_ANSWERER), query=request["query"]
    )
    assert response["answer"] == "canned answer for: Default port"

    # Negative control: the canned answerer exits non-zero if a forbidden
    # gold/source/identifier key reaches the request.
    forbidden = {**request, "gold": {"answer": "x", "key_points": []}}
    with pytest.raises(SystemExit, match="exited 2"):
        ea.run_stage("answer", forbidden, _command(CANNED_ANSWERER))


# ---------------------------------------------------------------------------
# 19: answers.yaml shape and evidence
# ---------------------------------------------------------------------------


def test_answers_yaml_shape_and_evidence_resolve(tmp_path):
    answers = ea.load_answers(str(ANSWERS))
    queries = er.load_golden_set(str(GOLDEN))

    assert len(answers) == 25
    ea.check_answers_cover_golden(answers, queries, ANSWERS)
    for query, entry in answers.items():
        assert entry["query"] == query
        assert 1 <= len(entry["key_points"]) <= 5
        assert 1 <= len(entry["evidence"]) <= 5
        _assert_evidence_resolves(entry)

    # Exactly one gold answer is flagged ambiguous, and the flag is a note.
    ambiguous = ea.ambiguous_gold(answers)
    assert list(ambiguous) == ["Maximum request body size in bytes"]
    assert "1,048,576" in ambiguous["Maximum request body size in bytes"]
    for query, entry in answers.items():
        assert (entry["ambiguous"] is not None) == (query in ambiguous)

    # Negative control: an unknown entry key, a duplicate query, a missing
    # answer, an extra answer and a bad line/page are all rejected.
    data = _answers_data()

    unknown = copy.deepcopy(data)
    unknown["answers"][0]["notes"] = "not allowed"
    with pytest.raises(SystemExit, match="unexpected=\\['notes'\\]"):
        ea.load_answers(str(_write_answers(tmp_path, unknown, "unknown.yaml")))

    duplicate = copy.deepcopy(data)
    duplicate["answers"].append(copy.deepcopy(data["answers"][0]))
    with pytest.raises(SystemExit, match="duplicates an earlier answer"):
        ea.load_answers(str(_write_answers(tmp_path, duplicate, "duplicate.yaml")))

    missing = copy.deepcopy(data)
    missing["answers"].pop()
    missing_path = _write_answers(tmp_path, missing, "missing.yaml")
    missing_answers = ea.load_answers(str(missing_path))
    with pytest.raises(SystemExit, match="has no gold answer"):
        ea.check_answers_cover_golden(missing_answers, queries, missing_path)

    extra = copy.deepcopy(data)
    extra_entry = copy.deepcopy(data["answers"][0])
    extra_entry["query"] = "a query that is not golden"
    extra["answers"].append(extra_entry)
    extra_path = _write_answers(tmp_path, extra, "extra.yaml")
    extra_answers = ea.load_answers(str(extra_path))
    with pytest.raises(SystemExit, match="not in the golden set"):
        ea.check_answers_cover_golden(extra_answers, queries, extra_path)

    empty_points = copy.deepcopy(data)
    empty_points["answers"][0]["key_points"] = []
    with pytest.raises(SystemExit, match="must contain 1-5 entries"):
        ea.load_answers(str(_write_answers(tmp_path, empty_points, "empty.yaml")))

    zero = copy.deepcopy(data)
    zero["answers"][0]["evidence"] = ["api_reference.md:0"]
    with pytest.raises(SystemExit, match="line/page must be >= 1"):
        ea.load_answers(str(_write_answers(tmp_path, zero, "zero.yaml")))

    blank_note = copy.deepcopy(data)
    blank_note["answers"][0]["ambiguous"] = "   "
    with pytest.raises(SystemExit, match="answers\\[0\\]\\.ambiguous must not be empty"):
        ea.load_answers(str(_write_answers(tmp_path, blank_note, "blank.yaml")))

    beyond = copy.deepcopy(data)
    beyond["answers"][0]["evidence"] = ["api_reference.md:99999"]
    beyond_answers = ea.load_answers(
        str(_write_answers(tmp_path, beyond, "beyond.yaml"))
    )
    with pytest.raises(AssertionError):
        _assert_evidence_resolves(beyond_answers["EnablePelimNewLogic flag documentation"])


def test_tilde_inputs_load_through_the_canonicaliser(tmp_path, monkeypatch):
    """``~`` in --answers/--queries names the file that is read (finding J11)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "answers.yaml").write_text(
        ANSWERS.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "golden.yaml").write_text(
        GOLDEN.read_text(encoding="utf-8"), encoding="utf-8"
    )

    answers = ea.load_answers("~/answers.yaml")
    queries = er.load_golden_set("~/golden.yaml")

    assert len(answers) == 25
    assert len(queries) == 25
    # The recording path resolves the same spelling, so the report records a
    # path replay can find.
    assert ea.canonical_path("~/answers.yaml") == (
        tmp_path / "answers.yaml"
    ).resolve()


# ---------------------------------------------------------------------------
# 20: aggregation and payload
# ---------------------------------------------------------------------------


def test_tracked_report_refuses_machine_paths(tmp_path):
    """A report written into the repo may only record repository-relative paths."""
    inside_destination = str(
        ROOT / "benchmarks" / "answerable" / "report.json"
    )
    record = _full_record("q1", "a")

    # The normal payload is clean: every recorded path resolves inside the repo.
    clean = _build_payload({"dense": [record]})
    ea.require_public_report_paths(clean, destination=inside_destination)
    assert all(
        not Path(value).is_absolute()
        for _, value in ea.report_paths(clean)
    )

    # Negative controls: an absolute, home-relative or escaping path is refused
    # when the destination is tracked, and allowed for a scratch destination.
    for bad in (
        "/export/home/someone/answers.yaml",
        "~/answers.yaml",
        "../../outside/answers.yaml",
    ):
        payload = _build_payload({"dense": [copy.deepcopy(record)]}, answers_path=bad)
        with pytest.raises(SystemExit, match="not repository-relative"):
            ea.require_public_report_paths(
                payload, destination=inside_destination
            )
        ea.require_public_report_paths(
            payload, destination=str(tmp_path / "report.json")
        )


def test_tilde_destination_cannot_bypass_the_report_sanitiser(
    tmp_path, monkeypatch
):
    """A ~ destination is expanded exactly as the writer expands it (J1)."""
    home = tmp_path / "home"
    repo = home / "repo"
    (repo / "benchmarks" / "fixture").mkdir(parents=True)
    (repo / "benchmarks" / "answerable" / "prompts").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(ea, "_REPO_ROOT", repo.resolve())
    # Outside the repository: the old guard resolved `~` under this cwd and
    # concluded the destination was not public.
    monkeypatch.chdir(tmp_path)

    clean = _build_payload(
        {"dense": [_full_record("q1", "a")]},
        answers_path=str(repo / "benchmarks" / "fixture" / "answers.yaml"),
        golden_set=str(repo / "benchmarks" / "fixture" / "golden.yaml"),
        config_path=str(repo / "benchmarks" / "fixture" / "config.yaml"),
        answerer_prompt_path=str(
            repo / "benchmarks" / "answerable" / "prompts" / "answerer.md"
        ),
        judge_prompt_path=str(
            repo / "benchmarks" / "answerable" / "prompts" / "judge.md"
        ),
        cache_dir=str(repo / "benchmarks" / "answerable" / "cache"),
    )
    destination = "~/repo/benchmarks/answerable/report.json"

    # The sanitiser and the writer agree on what `~` names.
    assert ea.canonical_path(destination) == (
        repo / "benchmarks" / "answerable" / "report.json"
    ).resolve()
    ea.require_public_report_paths(clean, destination=destination)

    # With the same destination, an absolute machine path is refused. Before
    # the fix the guard skipped every check because the destination looked
    # outside the repo.
    machine = copy.deepcopy(clean)
    machine["answers"] = "/home/alice/answers.yaml"
    with pytest.raises(SystemExit, match="not repository-relative"):
        ea.require_public_report_paths(machine, destination=destination)


def test_cwd_relative_inputs_are_recorded_repo_relative(tmp_path, monkeypatch):
    """A report recorded from a non-root cwd must still replay (J2)."""
    monkeypatch.chdir(ROOT / "benchmarks")

    payload = _build_payload(
        {"dense": [_full_record("q1", "a")]},
        answers_path="fixture/answers.yaml",
        golden_set="fixture/golden.yaml",
        config_path="fixture/config.yaml",
        cache_dir="answerable/cache",
    )
    for key, expected in (
        ("answers", "benchmarks/fixture/answers.yaml"),
        ("golden_set", "benchmarks/fixture/golden.yaml"),
        ("config", "benchmarks/fixture/config.yaml"),
        ("cache_dir", "benchmarks/answerable/cache"),
    ):
        assert payload[key] == expected
        # Replay resolves report-relative paths against the repository root,
        # so the recorded value must name the file the recorder actually read.
        assert ea._resolve_report_path(payload[key]).resolve() == (
            ROOT / expected
        ).resolve()
    assert ea._resolve_report_path(payload["answers"]).is_file()

    # A `~`-spelled cache is expanded, never recorded literally.
    monkeypatch.setenv("HOME", str(tmp_path))
    home_payload = _build_payload(
        {"dense": [_full_record("q1", "a")]},
        answers_path="fixture/answers.yaml",
        golden_set="fixture/golden.yaml",
        config_path="fixture/config.yaml",
        cache_dir="~/scratch-cache",
    )
    assert home_payload["cache_dir"] == str(
        (tmp_path / "scratch-cache").resolve()
    )


def test_tracked_report_refuses_machine_identities(tmp_path):
    """The model and stage ids are free-form; a tracked report must not leak one."""
    inside_destination = str(
        ROOT / "benchmarks" / "answerable" / "report.json"
    )
    record = _full_record("q1", "a")

    # A clean payload still passes (the stage ids are the documented shape).
    clean = _build_payload({"dense": [record]})
    ea.require_public_report_paths(clean, destination=inside_destination)

    bad_cases = [
        ("model absolute path", {"model_name": "/home/alice/models/e5"}),
        ("model home path", {"model_name": "~/models/e5"}),
        ("model URL", {"model_name": "http://internal-host:11434/v1"}),
        ("answerer absolute path", {"answerer_id": "/home/alice/models/e5"}),
        ("answerer URL", {"answerer_id": "http://internal-host:11434/v1"}),
        ("answerer host:port", {"answerer_id": "internal-host:11434"}),
        ("judge home path", {"judge_id": "~/models/e5"}),
        ("judge URL", {"judge_id": "http://internal-host:11434/v1"}),
        ("judge host:port", {"judge_id": "internal-host:11434"}),
    ]
    for label, overrides in bad_cases:
        payload = _build_payload(
            {"dense": [copy.deepcopy(record)]}, **overrides
        )
        with pytest.raises(SystemExit):
            ea.require_public_report_paths(
                payload, destination=inside_destination
            )
        # A scratch destination outside the repo is not public and is allowed
        # to record whatever the run was given.
        ea.require_public_report_paths(
            payload, destination=str(tmp_path / f"{label}.json")
        )


def test_replay_accepts_a_bare_string_golden_entry(tmp_path):
    """Recording normalises a bare query string; replay must read it the same way."""
    goldens = tmp_path / "golden.yaml"
    goldens.write_text(
        "queries:\n  - 'just a bare query'\n  - query: 'a dict query'\n  "
        "  kind: table\n",
        encoding="utf-8",
    )
    kinds = ea._load_golden_kinds(goldens)
    assert kinds == {
        "just a bare query": "uncategorized",
        "a dict query": "table",
    }


def test_answerable_aggregation_per_mode_kind_and_macro(tmp_path):
    dense = [
        {"query": "q1", "kind": "a", "answerable": True, "context_sufficient": True},
        {"query": "q2", "kind": "a", "answerable": True, "context_sufficient": True},
        {"query": "q3", "kind": "a", "answerable": True, "context_sufficient": True},
        {"query": "q4", "kind": "b", "answerable": False, "context_sufficient": True},
    ]
    aggregate = ea.aggregate_answerable(dense)

    assert aggregate["n"] == 4
    assert aggregate["answerable_rate"] == 0.75
    assert aggregate["by_kind"]["a"] == {
        "n": 3,
        "answerable_rate": 1.0,
        "context_sufficient_rate": 1.0,
    }
    assert aggregate["by_kind"]["b"]["answerable_rate"] == 0.0
    assert aggregate["macro"]["n_kinds"] == 2
    assert aggregate["macro"]["answerable_rate"] == 0.5

    # Negative controls: pooled != macro on uneven kinds, one flipped true
    # lowers the pooled rate, and n == 0 raises instead of emitting a rate.
    assert aggregate["answerable_rate"] != aggregate["macro"]["answerable_rate"]
    lowered = [dict(record) for record in dense]
    lowered[0]["answerable"] = False
    assert ea.aggregate_answerable(lowered)["answerable_rate"] < 0.75
    with pytest.raises(ValueError, match="n == 0"):
        ea.aggregate_answerable([])

    bm25 = [
        {**record, "answerable": True, "context_sufficient": True}
        for record in dense
    ]
    payload = ea.build_answerable_payload(
        {"dense": dense, "bm25": bm25},
        answerable_top_k=50,
        answerer_id=STAGE_ID,
        judge_id="provider:judge@temp0",
        answerer_prompt="answerer prompt",
        judge_prompt="judge prompt",
        answerer_prompt_path=str(
            ROOT / "benchmarks" / "answerable" / "prompts" / "answerer.md"
        ),
        judge_prompt_path=str(
            ROOT / "benchmarks" / "answerable" / "prompts" / "judge.md"
        ),
        answers_path=str(ANSWERS),
        answers_sha256="a" * 64,
        golden_set=str(GOLDEN),
        golden_set_sha256="b" * 64,
        config_path=str(FIXTURE_DIR / "config.yaml"),
        model_name="all-MiniLM-L6-v2",
        dimensions=384,
        cutoffs=[5, 10],
        budget=8000,
        budget_origin="config",
        cache_dir=str(tmp_path / "cache"),
        cmd_timeout=300,
        generated_at="2026-12-13T00:00:00+00:00",
    )

    assert payload["schema"] == "answerable/1"
    assert [report["mode"] for report in payload["reports"]] == ["dense", "bm25"]
    assert payload["modes"] == ["dense", "bm25"]
    assert payload["reports"][0]["answerable_rate"] == 0.75
    assert payload["reports"][1]["answerable_rate"] == 1.0
    assert payload["budget"] == {"unit": "chars", "value": 8000, "origin": "config"}
    assert payload["delivery"]["rule"] == ea.DELIVERY_RULE
    assert (
        ea.display_path(ANSWERS) == "benchmarks/fixture/answers.yaml"
    )
    # A path outside the repository is left absolute.
    outside = tmp_path / "outside.json"
    assert ea.display_path(outside) == outside.as_posix()


# ---------------------------------------------------------------------------
# 21b: headline excludes a flagged gold answer, never a record
# ---------------------------------------------------------------------------


def test_headline_excludes_flagged_gold_and_locks_membership():
    """An ambiguous gold leaves the headline; its record stays, and so does n."""
    records = [
        _full_record("q1", "a", answerable=False),
        _full_record("q2", "a"),
        _full_record("q3", "b"),
    ]
    payload = _build_payload(
        {"dense": records, "bm25": copy.deepcopy(records)},
        ambiguous={"q1": "two readings"},
        queries_count=3,
    )

    assert payload["headline"]["n"] == 2
    assert payload["headline"]["excluded"] == [
        {"query": "q1", "kind": "a", "reason": "two readings"}
    ]
    for rep in payload["reports"]:
        # The flagged query is still recorded and still counted in n.
        assert rep["n"] == 3
        assert rep["answerable_rate"] == pytest.approx(2 / 3)
        assert rep["by_kind"]["a"]["n"] == 2
        # Only the headline drops it.
        assert rep["headline"]["n"] == 2
        assert rep["headline"]["answerable_rate"] == 1.0
        assert [item["query"] for item in rep["excluded"]] == ["q1"]
        assert rep["excluded"][0]["answerable"] is False
        assert rep["excluded"][0]["contradictions"] == ["a contradiction"]

    # Negative controls on the writer side: one mode cannot silently drop a
    # query, the count must match the records, and an ambiguous query must
    # actually be recorded.
    with pytest.raises(ValueError, match="does not cover the same queries"):
        _build_payload({"dense": records, "bm25": records[1:]})
    with pytest.raises(ValueError, match="does not match the 3 verdicts"):
        _build_payload({"dense": records}, queries_count=4)
    with pytest.raises(ValueError, match="ambiguous gold queries"):
        _build_payload({"dense": records}, ambiguous={"q9": "not recorded"})


# ---------------------------------------------------------------------------
# 22: real-index E2E with canned commands
# ---------------------------------------------------------------------------


def test_answerable_e2e_fixture_index(tmp_path, embedder):
    """Answer/judge 25 real contexts in three modes; the report round-trips."""
    cfg = GuaipecaConfig.from_yaml(str(FIXTURE_DIR / "config.yaml"))
    cfg.corpora = [
        CorpusConfig(
            name="benchmark-docs",
            path=str(CORPUS_DIR),
            extensions=[".md", ".txt", ".pdf"],
            weight=1.0,
        )
    ]
    cfg.indexing.data_dir = str(tmp_path / "data")

    searcher = Searcher(config=cfg, embedding_service=embedder)
    stats = searcher.index_corpus(corpus_name="benchmark-docs", force=True)
    assert "error" not in stats, stats.get("error")
    assert not stats.get("errors"), stats.get("errors")

    queries = er.load_golden_set(str(GOLDEN))
    answers = ea.load_answers(str(ANSWERS))
    ea.check_answers_cover_golden(answers, queries, ANSWERS)

    # The budget comes from the config (`search.max_chars`), recorded as such.
    budget = cfg.search.max_chars
    assert budget == 8000

    cache_dir = tmp_path / "cache"
    answerer_prompt = ANSWERER_PROMPT.read_text(encoding="utf-8")
    judge_prompt = JUDGE_PROMPT.read_text(encoding="utf-8")
    answerer_cmd = _command(CANNED_ANSWERER)
    judge_cmd = _command(CANNED_JUDGE)
    judge_id = "provider:judge@temp0"

    mode_results = {}
    for mode in ("dense", "bm25", "hybrid"):
        mode_results[mode] = er.answerable_mode(
            searcher,
            queries,
            mode=mode,
            toc_rerank=False,
            answerable_top_k=50,
            budget=budget,
            answers=answers,
            answerer_cmd=answerer_cmd,
            answerer_id=STAGE_ID,
            answerer_prompt=answerer_prompt,
            judge_cmd=judge_cmd,
            judge_id=judge_id,
            judge_prompt=judge_prompt,
            cache_dir=str(cache_dir),
            readonly=False,
            cmd_timeout=60,
            label=mode,
        )

    kinds = {q["query"]: q["kind"] for q in queries}
    assert set(kinds.values()) == {
        "exact_identifier",
        "table",
        "long_pdf",
        "lexical",
        "semantic",
    }

    for mode, records in mode_results.items():
        assert len(records) == len(queries) == 25
        aggregate = ea.aggregate_answerable(records)
        # The canned judge misses exactly one designated table query.
        assert aggregate["answerable_rate"] == pytest.approx(24 / 25)
        assert aggregate["by_kind"]["table"] == {
            "n": 5,
            "answerable_rate": pytest.approx(4 / 5),
            "context_sufficient_rate": 1.0,
        }
        for kind, metrics in aggregate["by_kind"].items():
            if kind == "table":
                continue
            assert metrics["answerable_rate"] == 1.0, (mode, kind)
        assert aggregate["macro"]["n_kinds"] == 5
        assert aggregate["macro"]["answerable_rate"] == pytest.approx(0.96)

        by_query = {record["query"]: record for record in records}
        for query in queries:
            record = by_query[query["query"]]
            # Recompute the ranked ids with the same dispatch and require the
            # delivered set to be a genuine prefix of them.
            result = er._answerable_search(searcher, query, mode, 50)
            assert not result.get("error")
            results = result.get("results", [])
            ranked_ids = [item.get("chunk_id") for item in results]
            delivered = len(record["chunk_ids"])
            assert record["chunk_ids"] == ranked_ids[:delivered], (
                mode,
                query["query"],
            )
            assert record["delivered_chars"] <= budget
            assert record["delivered_chars"] == sum(
                len(searcher.get_chunk(chunk_id)["text"])
                for chunk_id in record["chunk_ids"]
            )

            stop = record["stop"]
            if stop["reason"] == "end":
                assert stop["ordinal"] is None
                assert delivered == len(ranked_ids)
            elif stop["reason"] == "budget":
                assert stop["ordinal"] == delivered + 1
                next_text = searcher.get_chunk(ranked_ids[delivered])["text"]
                assert record["delivered_chars"] + len(next_text) > budget
            else:
                assert stop["reason"] == "missing"
                assert stop["ordinal"] == delivered + 1
                assert record["missing_chunk"] == ranked_ids[delivered]

            # #122 relationship: a budget hit means the first expected result
            # was inside the delivered prefix.
            sizes, _missing, has_text = er.result_char_sizes(searcher, results)
            _chars, _total, budget_hit = er.budget_walk(
                results, query["expect"], sizes, budget, has_text=has_text
            )
            if budget_hit:
                rank = er.first_hit_rank(results, query["expect"])
                assert rank is not None and rank <= delivered, (
                    mode,
                    query["query"],
                )

    payload = ea.build_answerable_payload(
        mode_results,
        answerable_top_k=50,
        answerer_id=STAGE_ID,
        judge_id=judge_id,
        answerer_prompt=answerer_prompt,
        judge_prompt=judge_prompt,
        answerer_prompt_path=str(ANSWERER_PROMPT),
        judge_prompt_path=str(JUDGE_PROMPT),
        answers_path=str(ANSWERS),
        answers_sha256=ea.sha256_text(ANSWERS.read_text(encoding="utf-8")),
        golden_set=str(GOLDEN),
        golden_set_sha256=ea.sha256_text(GOLDEN.read_text(encoding="utf-8")),
        config_path=str(FIXTURE_DIR / "config.yaml"),
        model_name=cfg.embedding.model,
        dimensions=cfg.embedding.dimensions,
        cutoffs=[5, 10],
        budget=budget,
        budget_origin="config",
        cache_dir=str(cache_dir),
        cmd_timeout=60,
        ambiguous=ea.ambiguous_gold(answers),
        generated_at="2026-12-13T00:00:00+00:00",
    )
    assert payload["schema"] == "answerable/1"
    assert [rep["mode"] for rep in payload["reports"]] == [
        "dense",
        "bm25",
        "hybrid",
    ]
    assert payload["modes"] == ["dense", "bm25", "hybrid"]
    assert payload["budget"] == {
        "unit": "chars",
        "value": 8000,
        "origin": "config",
    }
    # The full set still counts the one ambiguous gold answer, and still holds
    # the canned judge's designated miss; the headline drops only that gold,
    # so the miss remains visible there too.
    assert payload["headline"]["n"] == 24
    assert [item["query"] for item in payload["headline"]["excluded"]] == [
        "Maximum request body size in bytes"
    ]
    for rep in payload["reports"]:
        assert rep["n"] == 25
        assert rep["answerable_rate"] == pytest.approx(24 / 25)
        assert rep["by_kind"]["table"]["answerable_rate"] == pytest.approx(0.8)
        assert rep["headline"]["n"] == 24
        assert rep["headline"]["answerable_rate"] == pytest.approx(23 / 24)
        assert rep["headline"]["by_kind"]["table"] == {
            "n": 4,
            "answerable_rate": pytest.approx(3 / 4),
            "context_sufficient_rate": 1.0,
        }
        assert [item["query"] for item in rep["excluded"]] == [
            "Maximum request body size in bytes"
        ]
        # The excluded record is the raw recorded verdict, not a re-reading.
        by_query = {record["query"]: record for record in rep["per_query"]}
        excluded_record = rep["excluded"][0]
        for field in (
            "kind",
            "answerable",
            "covered",
            "contradictions",
            "context_sufficient",
            "reason",
        ):
            assert excluded_record[field] == by_query[excluded_record["query"]][field]

    report_path = tmp_path / "report.json"
    er._write_json(str(report_path), payload)

    replayed = ea.replay_answerable_report(str(report_path))
    assert replayed["queries"] == 25
    assert [rep["mode"] for rep in replayed["reports"]] == [
        rep["mode"] for rep in payload["reports"]
    ]
    for replayed_rep, recorded_rep in zip(replayed["reports"], payload["reports"]):
        assert replayed_rep["answerable_rate"] == recorded_rep["answerable_rate"]
        assert replayed_rep["context_sufficient_rate"] == (
            recorded_rep["context_sufficient_rate"]
        )
        assert replayed_rep["by_kind"] == recorded_rep["by_kind"]
        assert replayed_rep["macro"] == recorded_rep["macro"]
        assert replayed_rep["headline"] == recorded_rep["headline"]
        assert replayed_rep["excluded"] == recorded_rep["excluded"]


def test_cache_hit_records_the_stored_delivery_and_replays(tmp_path):
    """A changed walk depth over the same context must not fork the record (J2).

    The judge request hash covers the delivered ``{ordinal, text}`` context but
    not the walk metadata, so the second run hits the same judge cache entry
    while the fresh walk would stop differently. The record must adopt the
    delivery stored with the verdict, or replay rejects its own report.
    """
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "q"\n    kind: alpha\n', encoding="utf-8"
    )
    answers_path = tmp_path / "answers.yaml"
    answers_path.write_text(
        "schema: answerable-answers/1\n"
        "answers:\n"
        '  - query: "q"\n'
        '    answer: "A."\n'
        "    key_points: [one]\n"
        '    evidence: ["corpus/doc.md:1"]\n',
        encoding="utf-8",
    )
    answers = ea.load_answers(str(answers_path))
    queries = [{"query": "q", "kind": "alpha", "notes": "", "expect": []}]
    budget = 10

    class _WalkSearcher:
        class config:
            class search:
                toc_rerank = False

        def __init__(self, results):
            self.results = results

        def search(self, query, top_k, corpora, hybrid, return_mode="chunks"):
            return {"results": self.results}

        def get_chunk(self, chunk_id):
            return {"text": {"a": "x" * 10, "b": "y" * 10}[chunk_id]}

    cache_dir = tmp_path / "cache"
    answerer_prompt = ANSWERER_PROMPT.read_text(encoding="utf-8")
    judge_prompt = JUDGE_PROMPT.read_text(encoding="utf-8")
    common = {
        "mode": "dense",
        "toc_rerank": False,
        "answerable_top_k": 50,
        "budget": budget,
        "answers": answers,
        "answerer_cmd": _command(CANNED_ANSWERER),
        "answerer_id": STAGE_ID,
        "answerer_prompt": answerer_prompt,
        "judge_cmd": _command(CANNED_JUDGE),
        "judge_id": "provider:judge@temp0",
        "judge_prompt": judge_prompt,
        "cache_dir": str(cache_dir),
        "readonly": False,
        "cmd_timeout": 60,
        "label": "dense",
    }

    first = er.answerable_mode(
        _WalkSearcher([{"chunk_id": "a"}]), queries, **common
    )
    assert first[0]["stop"] == {"ordinal": None, "reason": "end"}

    # Same delivered context, one more ranked result that would exceed the
    # budget: the judge cache key is unchanged, the walk's stop is not.
    second = er.answerable_mode(
        _WalkSearcher([{"chunk_id": "a"}, {"chunk_id": "b"}]),
        queries,
        **common,
    )
    assert second[0]["chunk_ids"] == ["a"]
    assert second[0]["stop"] == first[0]["stop"]

    payload = ea.build_answerable_payload(
        {"dense": second},
        answerer_id=STAGE_ID,
        judge_id="provider:judge@temp0",
        answerer_prompt=answerer_prompt,
        judge_prompt=judge_prompt,
        answerer_prompt_path=str(ANSWERER_PROMPT),
        judge_prompt_path=str(JUDGE_PROMPT),
        answers_path=str(answers_path),
        answers_sha256=ea.sha256_text(
            answers_path.read_text(encoding="utf-8")
        ),
        golden_set=str(golden),
        golden_set_sha256=ea.sha256_text(golden.read_text(encoding="utf-8")),
        config_path=str(tmp_path / "cfg.yaml"),
        model_name="test-model",
        dimensions=1,
        cutoffs=[5],
        budget=budget,
        budget_origin="flag",
        answerable_top_k=50,
        cache_dir=str(cache_dir),
        cmd_timeout=60,
        queries_count=1,
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(payload), encoding="utf-8")

    replayed = ea.replay_answerable_report(str(report_path))
    assert replayed["queries"] == 1
    assert replayed["reports"][0]["answerable_rate"] == 1.0


# ---------------------------------------------------------------------------
# 23-25: replay of the checked-in Stage B artifact
# ---------------------------------------------------------------------------


def _checked_in_report() -> Path:
    """The Stage B artifact this PR ships; missing means the test must fail."""
    if not CHECKED_IN_REPORT.is_file():
        pytest.fail(
            "the answerable report this change ships is missing: "
            "benchmarks/answerable/report.json; replay coverage is part of "
            "the artifact, not an optional extra"
        )
    return CHECKED_IN_REPORT


def test_checked_in_answerable_report_replays(tmp_path):
    """Recompute the checked-in rates from the frozen cache; detect tampering."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    # The pins must describe the reviewed fixture files themselves, not the
    # report's rewired paths: a trimmed pool cannot satisfy them.
    assert ea.sha256_text(ANSWERS.read_text(encoding="utf-8")) == (
        STAGE_B_ANSWERS_SHA256
    ), "the reviewed answers file changed; bump the canonical lock deliberately"
    assert ea.sha256_text(GOLDEN.read_text(encoding="utf-8")) == (
        STAGE_B_GOLDEN_SHA256
    ), "the reviewed golden set changed; bump the canonical lock deliberately"

    replayed = ea.replay_answerable_report(
        str(report_path),
        expected_modes=STAGE_B_MODES,
        expected_answers_sha256=STAGE_B_ANSWERS_SHA256,
        expected_golden_sha256=STAGE_B_GOLDEN_SHA256,
    )

    assert replayed["queries"] == report["queries"]
    # The checked-in record locks the mode set, not only per-mode membership:
    # the three executed modes appear exactly once each and replay checks it.
    assert report["modes"] == list(STAGE_B_MODES)
    assert report["modes"] == [rep["mode"] for rep in report["reports"]]
    assert len(replayed["reports"]) == len(report["reports"])
    for got, want in zip(replayed["reports"], report["reports"]):
        assert got["mode"] == want["mode"]
        assert got["n"] == want["n"]
        assert got["answerable_rate"] == want["answerable_rate"]
        assert got["context_sufficient_rate"] == want["context_sufficient_rate"]
        assert got["by_kind"] == want["by_kind"]
        assert got["macro"] == want["macro"]
        assert got["headline"] == want["headline"]
        assert got["excluded"] == want["excluded"]
        # Pin the recorded headline rates, not only the mode set: a single
        # cache-and-report rewrite cannot move the published number.
        want_headline, want_context = STAGE_B_HEADLINE[want["mode"]]
        assert want["headline"]["answerable_rate"] == pytest.approx(
            want_headline
        )
        assert want["headline"]["context_sufficient_rate"] == pytest.approx(
            want_context
        )
        assert got["headline"]["answerable_rate"] == pytest.approx(
            want_headline
        )
        assert got["headline"]["context_sufficient_rate"] == pytest.approx(
            want_context
        )

    # Negative controls on private copies: a tampered rate and a tampered
    # cached verdict must both abort the replay.
    cache_source = ea._resolve_report_path(report["cache_dir"])
    cache_copy = tmp_path / "cache"
    shutil.copytree(cache_source, cache_copy)

    tampered = copy.deepcopy(report)
    tampered["cache_dir"] = str(cache_copy)
    first_rate = tampered["reports"][0]["answerable_rate"]
    tampered["reports"][0]["answerable_rate"] = (
        0.0 if first_rate != 0.0 else 1.0
    )
    tampered_path = tmp_path / "tampered-rate.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SystemExit, match="answerable_rate"):
        ea.replay_answerable_report(str(tampered_path))

    record = tampered["reports"][0]["per_query"][0]
    judge_path = ea.cache_entry_path(
        cache_copy, ea.STAGE_JUDGE, record["judge_key"]
    )
    entry = json.loads(judge_path.read_text(encoding="utf-8"))
    entry["response"]["reason"] = entry["response"]["reason"] + " tampered"
    judge_path.write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(SystemExit, match="does not match the cached verdict"):
        ea.replay_answerable_report(str(tampered_path))


def test_replay_rejects_tampered_delivery_metadata(tmp_path):
    """A delivery record no cache entry supports cannot replay (finding J3)."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    cache_source = ea._resolve_report_path(report["cache_dir"])

    def _copy(tmp_name: str):
        cache_copy = tmp_path / tmp_name
        shutil.copytree(cache_source, cache_copy)
        tampered = copy.deepcopy(report)
        tampered["cache_dir"] = str(cache_copy)
        return tampered, cache_copy

    # Shortened chunk list, fabricated 'end' stop and a zeroed context hash:
    # the shape the review used, all three at once.
    tampered, _cache = _copy("cache-shortened")
    record = tampered["reports"][0]["per_query"][0]
    record["chunk_ids"] = record["chunk_ids"][:3]
    record["stop"] = {"ordinal": None, "reason": "end"}
    record["context_sha256"] = "0" * 64
    path = tmp_path / "shortened.json"
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(
        SystemExit,
        match="does not match the delivered context stored with the judge",
    ):
        ea.replay_answerable_report(str(path))

    # A zeroed hash alone must fail even though every other delivery field
    # still matches the cache entry.
    tampered, _cache = _copy("cache-hash")
    tampered["reports"][0]["per_query"][0]["context_sha256"] = "0" * 64
    path = tmp_path / "zeroed-hash.json"
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SystemExit, match="recorded context_sha256"):
        ea.replay_answerable_report(str(path))

    # Removing the delivery block makes the delivery record unverifiable.
    tampered, cache_copy = _copy("cache-nodelivery")
    record = tampered["reports"][0]["per_query"][0]
    judge_path = ea.cache_entry_path(
        cache_copy, ea.STAGE_JUDGE, record["judge_key"]
    )
    entry = json.loads(judge_path.read_text(encoding="utf-8"))
    del entry["delivery"]
    judge_path.write_text(json.dumps(entry), encoding="utf-8")
    path = tmp_path / "no-delivery.json"
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SystemExit, match="carries no delivery record"):
        ea.replay_answerable_report(str(path))

    # A coherently shortened context (cache and report agree) still fails,
    # because the answer and judge requests rebuilt from it no longer hash to
    # the recorded keys: the entries would have to be fabricated wholesale.
    tampered, cache_copy = _copy("cache-coherent")
    record = tampered["reports"][0]["per_query"][0]
    judge_path = ea.cache_entry_path(
        cache_copy, ea.STAGE_JUDGE, record["judge_key"]
    )
    entry = json.loads(judge_path.read_text(encoding="utf-8"))
    delivery = entry["delivery"]
    delivery["context"] = delivery["context"][:2]
    delivery["chunk_ids"] = delivery["chunk_ids"][:2]
    delivery["delivered_chars"] = sum(
        len(item["text"]) for item in delivery["context"]
    )
    delivery["stop"] = {"ordinal": 3, "reason": "budget"}
    judge_path.write_text(json.dumps(entry), encoding="utf-8")
    record["chunk_ids"] = list(delivery["chunk_ids"])
    record["delivered_chars"] = delivery["delivered_chars"]
    record["stop"] = dict(delivery["stop"])
    record["context_sha256"] = ea.context_sha256(delivery["context"])
    path = tmp_path / "coherent-shorten.json"
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SystemExit, match="answer_key|answer_request_sha256"):
        ea.replay_answerable_report(str(path))


@pytest.mark.parametrize(
    "field,value,fragment",
    [
        ("answers", ["benchmarks/fixture/answers.yaml"], "answers.*string path"),
        ("golden_set", 7, "golden_set.*string path"),
        ("cache_dir", None, "cache_dir.*string path"),
        ("answerer", "not-an-object", "answerer block must be an object"),
        ("judge", [], "judge block must be an object"),
    ],
)
def test_replay_fails_named_on_malformed_report_field_types(
    tmp_path, field, value, fragment
):
    """A wrong report field type is one error line, not a traceback (J14)."""
    report = json.loads(CHECKED_IN_REPORT.read_text(encoding="utf-8"))
    report[field] = value
    path = tmp_path / f"malformed-{field}.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(SystemExit, match=fragment):
        ea.replay_answerable_report(str(path))


def test_replay_fails_named_on_a_non_string_prompt_field(tmp_path):
    report = json.loads(CHECKED_IN_REPORT.read_text(encoding="utf-8"))
    report["answerer"]["prompt"] = 3
    path = tmp_path / "malformed-prompt.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(SystemExit, match="answerer\\.prompt must be a non-empty"):
        ea.replay_answerable_report(str(path))


def test_normalize_delivery_enforces_the_walk_invariants():
    """Stop ordinal, missing_chunk and char totals are structural (finding J3)."""
    context = [
        {"ordinal": 1, "text": "aaa"},
        {"ordinal": 2, "text": "bb"},
    ]
    good = {
        "context": context,
        "chunk_ids": ["c1", "c2"],
        "delivered_chars": 5,
        "stop": {"ordinal": 3, "reason": "budget"},
        "missing_chunk": None,
    }
    assert ea.normalize_delivery(good, "test") == good

    cases = {
        "chunk id count": {**good, "chunk_ids": ["c1"]},
        "delivered_chars": {**good, "delivered_chars": 4},
        "end ordinal": {**good, "stop": {"ordinal": 3, "reason": "end"}},
        "budget ordinal": {**good, "stop": {"ordinal": 4, "reason": "budget"}},
        "missing name": {**good, "stop": {"ordinal": 3, "reason": "missing"}},
        "missing on budget": {**good, "missing_chunk": "c9"},
        "ordinals": {
            **good,
            "context": [
                {"ordinal": 2, "text": "aaa"},
                {"ordinal": 1, "text": "bb"},
            ],
        },
        "repeated id": {**good, "chunk_ids": ["c1", "c1"]},
        "unknown key": {**good, "extra": 1},
    }
    for name, bad in cases.items():
        with pytest.raises(ValueError):
            ea.normalize_delivery(bad, name)


def test_replay_rejects_a_dropped_or_duplicated_record(tmp_path):
    """Membership is locked: dropping a failing record cannot raise a rate."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    # The attack: delete the dense record with the most recorded failures,
    # then rebuild n/rates so only the membership lock can catch it.
    dropped = copy.deepcopy(report)
    dense_records = dropped["reports"][0]["per_query"]
    failing = [i for i, r in enumerate(dense_records) if not r["answerable"]]
    assert failing, "the recording must have a failing dense query"
    del dense_records[failing[0]]
    aggregate = ea.aggregate_answerable(dense_records)
    for field in (
        "n",
        "answerable_rate",
        "context_sufficient_rate",
        "by_kind",
        "macro",
    ):
        dropped["reports"][0][field] = aggregate[field]
    dropped_path = tmp_path / "dropped.json"
    dropped_path.write_text(json.dumps(dropped), encoding="utf-8")
    with pytest.raises(SystemExit, match="does not cover the golden set"):
        ea.replay_answerable_report(str(dropped_path))

    # Duplicating a passing record must fail the same way, not inflate n.
    duplicated = copy.deepcopy(report)
    doubled = duplicated["reports"][0]["per_query"]
    doubled.append(copy.deepcopy(doubled[0]))
    aggregate = ea.aggregate_answerable(doubled)
    for field in (
        "n",
        "answerable_rate",
        "context_sufficient_rate",
        "by_kind",
        "macro",
    ):
        duplicated["reports"][0][field] = aggregate[field]
    duplicated_path = tmp_path / "duplicated.json"
    duplicated_path.write_text(json.dumps(duplicated), encoding="utf-8")
    with pytest.raises(SystemExit, match="appears more than once"):
        ea.replay_answerable_report(str(duplicated_path))

    # Deleting the queries count must not fall back to the per-mode total.
    no_count = copy.deepcopy(report)
    del no_count["queries"]
    no_count_path = tmp_path / "no-count.json"
    no_count_path.write_text(json.dumps(no_count), encoding="utf-8")
    with pytest.raises(SystemExit, match="integer 'queries' count"):
        ea.replay_answerable_report(str(no_count_path))


def test_replay_rejects_a_dropped_renamed_or_duplicated_mode(tmp_path):
    """The mode set is locked: a whole mode cannot silently leave the record."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert len(report["modes"]) == len(report["reports"]) == 3

    # Dropping a whole mode (here dense) must not replay: the report entries
    # would no longer name every mode the report records as executed.
    dropped = copy.deepcopy(report)
    del dropped["reports"][0]
    dropped_path = tmp_path / "dropped-mode.json"
    dropped_path.write_text(json.dumps(dropped), encoding="utf-8")
    with pytest.raises(SystemExit, match="records the executed modes"):
        ea.replay_answerable_report(str(dropped_path))

    # Renaming a mode keeps the count but changes the set. Rename it inside
    # its records too, so the record/mode binding stays consistent and only
    # the executed-mode list disagrees.
    renamed = copy.deepcopy(report)
    renamed["reports"][0]["mode"] = "dense-renamed"
    for record in renamed["reports"][0]["per_query"]:
        record["mode"] = "dense-renamed"
    renamed_path = tmp_path / "renamed-mode.json"
    renamed_path.write_text(json.dumps(renamed), encoding="utf-8")
    # The renamed mode no longer matches its cache entries, so the entry's own
    # mode check fires first; either guard rejecting it is the point.
    with pytest.raises(SystemExit, match="mode|executed modes"):
        ea.replay_answerable_report(str(renamed_path))

    # Negative control for the binding itself: a record carried over from
    # another mode fails even when its own hashes and mode list are intact.
    swapped = copy.deepcopy(report)
    hybrid = next(rep for rep in swapped["reports"] if rep["mode"] == "hybrid")
    dense = next(rep for rep in swapped["reports"] if rep["mode"] == "dense")
    losing = next(
        record for record in dense["per_query"] if not record["answerable"]
    )
    winner = next(
        record
        for record in hybrid["per_query"]
        if record["query"] == losing["query"]
    )
    dense["per_query"][dense["per_query"].index(losing)] = copy.deepcopy(winner)
    swapped_path = tmp_path / "swapped-mode.json"
    swapped_path.write_text(json.dumps(swapped), encoding="utf-8")
    with pytest.raises(SystemExit, match="does not match the report mode"):
        ea.replay_answerable_report(str(swapped_path))

    # Duplicating a mode must fail even though every query is recorded once in
    # each copy: one mode cannot be counted twice.
    duplicated = copy.deepcopy(report)
    duplicated["reports"].append(copy.deepcopy(duplicated["reports"][0]))
    duplicated_path = tmp_path / "duplicated-mode.json"
    duplicated_path.write_text(json.dumps(duplicated), encoding="utf-8")
    with pytest.raises(SystemExit, match="more than once"):
        ea.replay_answerable_report(str(duplicated_path))

    # Deleting the mode list must not fall back to the report entries.
    no_modes = copy.deepcopy(report)
    del no_modes["modes"]
    no_modes_path = tmp_path / "no-modes.json"
    no_modes_path.write_text(json.dumps(no_modes), encoding="utf-8")
    with pytest.raises(SystemExit, match="executed modes as a non-empty"):
        ea.replay_answerable_report(str(no_modes_path))


def test_replay_rejects_a_mode_dropped_from_both_lists(tmp_path):
    """A canonical mode set catches a mode removed from `modes` and `reports`."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    # The bypass the review used: remove bm25 from both placeholders so replay's
    # own consistency check (modes == reports) still passes.
    dropped = copy.deepcopy(report)
    dropped["modes"] = [mode for mode in dropped["modes"] if mode != "bm25"]
    dropped["reports"] = [
        entry for entry in dropped["reports"] if entry["mode"] != "bm25"
    ]
    dropped_path = tmp_path / "dropped-both.json"
    dropped_path.write_text(json.dumps(dropped), encoding="utf-8")

    with pytest.raises(SystemExit, match="canonical mode set"):
        ea.replay_answerable_report(
            str(dropped_path),
            expected_modes=STAGE_B_MODES,
            expected_answers_sha256=STAGE_B_ANSWERS_SHA256,
            expected_golden_sha256=STAGE_B_GOLDEN_SHA256,
        )


def test_replay_rejects_a_pool_trimmed_to_one_query(tmp_path):
    """A canonical answers/golden hash catches a report rewired to a subset."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    golden_path = ea._resolve_report_path(report["golden_set"])
    answers_path = ea._resolve_report_path(report["answers"])
    golden = yaml.safe_load(golden_path.read_text(encoding="utf-8"))
    answers_doc = yaml.safe_load(answers_path.read_text(encoding="utf-8"))

    chosen = golden["queries"][0]["query"]
    assert chosen not in ea.ambiguous_gold(ea.load_answers(str(answers_path)))
    trimmed_golden = {
        "queries": [q for q in golden["queries"] if q["query"] == chosen]
    }
    trimmed_answers = {
        "schema": answers_doc["schema"],
        "answers": [a for a in answers_doc["answers"] if a["query"] == chosen],
    }
    golden_trim = tmp_path / "golden.yaml"
    golden_trim.write_text(
        yaml.safe_dump(trimmed_golden, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    answers_trim = tmp_path / "answers.yaml"
    answers_trim.write_text(
        yaml.safe_dump(trimmed_answers, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    # Rebuild a report that is internally consistent with the one-query pool:
    # the attack C2 used re-hashed the trimmed files and recomputed the rates,
    # so only a canonical hash can tell the pool shrank.
    trimmed = copy.deepcopy(report)
    trimmed["queries"] = 1
    trimmed["golden_set"] = str(golden_trim)
    trimmed["golden_set_sha256"] = ea.sha256_text(
        golden_trim.read_text(encoding="utf-8")
    )
    trimmed["answers"] = str(answers_trim)
    trimmed["answers_sha256"] = ea.sha256_text(
        answers_trim.read_text(encoding="utf-8")
    )
    headline_fields = (
        "n",
        "answerable_rate",
        "context_sufficient_rate",
        "by_kind",
        "macro",
    )
    for mode_report in trimmed["reports"]:
        records = [
            record
            for record in mode_report["per_query"]
            if record["query"] == chosen
        ]
        mode_report["per_query"] = records
        aggregate = ea.aggregate_answerable(records)
        for field in headline_fields:
            mode_report[field] = aggregate[field]
            mode_report["headline"][field] = aggregate[field]
        mode_report["excluded"] = []
    trimmed["headline"]["n"] = 1
    trimmed["headline"]["excluded"] = []
    trimmed_path = tmp_path / "trimmed.json"
    trimmed_path.write_text(json.dumps(trimmed), encoding="utf-8")

    with pytest.raises(SystemExit, match="canonical (answers|golden) hash"):
        ea.replay_answerable_report(
            str(trimmed_path),
            expected_modes=STAGE_B_MODES,
            expected_answers_sha256=STAGE_B_ANSWERS_SHA256,
            expected_golden_sha256=STAGE_B_GOLDEN_SHA256,
        )


def test_replay_derives_kind_from_the_notes_token(tmp_path):
    """A kind given as ``kind:<value>`` in notes replays like the record does."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    golden_path = ea._resolve_report_path(report["golden_set"])
    golden = yaml.safe_load(golden_path.read_text(encoding="utf-8"))

    # Move one query's kind from the explicit field to the documented notes
    # token. The recorded kind is unchanged, so only a replay that applies the
    # same precedence can recompute the report.
    chosen = golden["queries"][0]
    kind = chosen.pop("kind")
    notes = str(chosen.get("notes", "")).strip()
    chosen["notes"] = f"{notes}; kind:{kind}" if notes else f"kind:{kind}"

    golden_copy = tmp_path / "golden.yaml"
    golden_copy.write_text(
        yaml.safe_dump(golden, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    rewired = copy.deepcopy(report)
    rewired["golden_set"] = str(golden_copy)
    rewired["golden_set_sha256"] = ea.sha256_text(
        golden_copy.read_text(encoding="utf-8")
    )
    rewired_path = tmp_path / "notes-kind.json"
    rewired_path.write_text(json.dumps(rewired), encoding="utf-8")

    replayed = ea.replay_answerable_report(str(rewired_path))
    assert replayed["queries"] == report["queries"]


def test_replay_rejects_a_tampered_headline_or_exclusion(tmp_path):
    """The headline is recomputed, and exclusions must match the gold flags."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    inflated = copy.deepcopy(report)
    inflated["reports"][0]["headline"]["answerable_rate"] = 1.0
    inflated_path = tmp_path / "inflated.json"
    inflated_path.write_text(json.dumps(inflated), encoding="utf-8")
    with pytest.raises(SystemExit, match="recorded headline answerable_rate"):
        ea.replay_answerable_report(str(inflated_path))

    # Moving a query into the excluded list is refused: the flag lives in the
    # hashed answers file, not in the report.
    moved = copy.deepcopy(report)
    extra = copy.deepcopy(moved["reports"][0]["excluded"][0])
    extra["query"] = "Default port for the server"
    moved["reports"][0]["excluded"].append(extra)
    moved["headline"]["excluded"].append(
        {
            "query": "Default port for the server",
            "kind": extra["kind"],
            "reason": extra["reason"],
        }
    )
    moved_path = tmp_path / "moved.json"
    moved_path.write_text(json.dumps(moved), encoding="utf-8")
    with pytest.raises(SystemExit, match="answers file flags"):
        ea.replay_answerable_report(str(moved_path))


def test_replay_uses_no_network(monkeypatch):
    """Replay reads only local artifacts: any socket use fails the test."""
    report_path = _checked_in_report()

    def _no_network(*_args, **_kwargs):
        raise AssertionError("network access during answerable replay")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    replayed = ea.replay_answerable_report(str(report_path))
    assert replayed["queries"] > 0
    assert replayed["reports"]


def test_checked_in_prompt_and_answer_hashes_match_the_report():
    """Prompt, gold and answers edits without a re-record fail the lock."""
    report_path = _checked_in_report()
    report = json.loads(report_path.read_text(encoding="utf-8"))

    for stage_key, prompt_path in (
        ("answerer", ANSWERER_PROMPT),
        ("judge", JUDGE_PROMPT),
    ):
        prompt_text = prompt_path.read_text(encoding="utf-8")
        assert ea.sha256_text(prompt_text) == report[stage_key]["prompt_sha256"], (
            f"{stage_key} prompt changed without re-recording the report"
        )
        assert report[stage_key]["prompt"] == ea.display_path(prompt_path)

    answers_path = ea._resolve_report_path(report["answers"])
    assert ea.sha256_text(answers_path.read_text(encoding="utf-8")) == (
        report["answers_sha256"]
    )
    golden_path = ea._resolve_report_path(report["golden_set"])
    assert ea.sha256_text(golden_path.read_text(encoding="utf-8")) == (
        report["golden_set_sha256"]
    )

    answers = ea.load_answers(str(answers_path))
    for mode_report in report["reports"]:
        for record in mode_report["per_query"]:
            gold = answers[record["query"]]
            assert record["gold_sha256"] == ea.gold_sha256(gold), (
                record["query"],
                "gold answer changed without re-recording the report",
            )
