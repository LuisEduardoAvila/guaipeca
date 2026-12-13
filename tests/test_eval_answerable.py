"""Unit tests for the answerable-rate harness (part of #123, Stage A).

These tests use fake searchers and tiny deterministic subprocess scripts. They
never load a model, build an index or touch the network.
"""

from __future__ import annotations

import copy
import json
import shlex
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_answerable as ea
import eval_retrieval as er

FIXTURE_DIR = ROOT / "benchmarks" / "fixture"
CORPUS_DIR = FIXTURE_DIR / "corpus"
ANSWERS = FIXTURE_DIR / "answers.yaml"
GOLDEN = FIXTURE_DIR / "golden.yaml"
CANNED_ANSWERER = ROOT / "tests" / "fixtures" / "canned_answerer.py"
CANNED_JUDGE = ROOT / "tests" / "fixtures" / "canned_judge.py"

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


@pytest.mark.parametrize(
    "value", ["", None, RuntimeError("chunk lookup failed")], ids=["empty", "none", "raises"]
)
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
            "d": RuntimeError("chunk lookup failed"),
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
    base = ea.cache_key("answer", STAGE_ID, request, PROMPT)

    variants = {
        "query": ea.cache_key(
            "answer", STAGE_ID, {**request, "query": "another query"}, PROMPT
        ),
        "context": ea.cache_key(
            "answer",
            STAGE_ID,
            {**request, "context": [{"ordinal": 1, "text": "different"}]},
            PROMPT,
        ),
        "id": ea.cache_key("answer", "other:model@temp0", request, PROMPT),
        "prompt": ea.cache_key("answer", STAGE_ID, request, PROMPT + " changed"),
        "stage": ea.cache_key("judge", STAGE_ID, request, PROMPT),
    }

    # Every input changes the key, and the key is deterministic.
    assert len({base, *variants.values()}) == 6
    assert base == ea.cache_key("answer", STAGE_ID, request, PROMPT)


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
        ea.cache_key("answer", STAGE_ID, request, prompt)
        == "f0ac56529947222f7170515990987dd698621fff295a6eca9cd5ed5cf93d6bdb"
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
        response={"answer": "cached answer"},
    )

    response, used_key = ea.run_stage_cached(
        "answer",
        request,
        stage_id=STAGE_ID,
        prompt=PROMPT,
        cache_dir=cache_dir,
        command=command,
        readonly=False,
        query=request["query"],
    )

    assert response == {"answer": "cached answer"}
    assert used_key == key
    assert (cache_dir / "answer" / f"{key}.json").is_file()
    # Negative control: the hit path never executed the command.
    assert not sentinel.exists()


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
        assert 3 <= len(entry["key_points"]) <= 5
        assert 1 <= len(entry["evidence"]) <= 5
        _assert_evidence_resolves(entry)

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

    zero = copy.deepcopy(data)
    zero["answers"][0]["evidence"] = ["api_reference.md:0"]
    with pytest.raises(SystemExit, match="line/page must be >= 1"):
        ea.load_answers(str(_write_answers(tmp_path, zero, "zero.yaml")))

    beyond = copy.deepcopy(data)
    beyond["answers"][0]["evidence"] = ["api_reference.md:99999"]
    beyond_answers = ea.load_answers(
        str(_write_answers(tmp_path, beyond, "beyond.yaml"))
    )
    with pytest.raises(AssertionError):
        _assert_evidence_resolves(beyond_answers["EnablePelimNewLogic flag documentation"])


# ---------------------------------------------------------------------------
# 20: aggregation and payload
# ---------------------------------------------------------------------------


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
