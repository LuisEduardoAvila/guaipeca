"""Guard against verbatim corpus wording in ``semantic`` golden queries.

The rule is a negative floor, not a definition: a query passes if it shares no
2-gram (after lowercase, splitting on non-alphanumeric runs, and dropping
closed-class stopwords) with any corpus file. The guard is necessary, not
sufficient — a query can avoid every 2-gram and still be a literal lookup with
a synonym or a single rare token. The relabel test and the per-query review in
the golden set carry the part the guard cannot.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import pymupdf
import yaml

# The package and the tool live outside tests/; import them explicitly.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

from guaipeca.config import GuaipecaConfig
from guaipeca.index import CorpusIndex

FIXTURE_DIR = ROOT / "benchmarks" / "fixture"
GOLDEN = FIXTURE_DIR / "golden.yaml"
CORPUS_DIR = FIXTURE_DIR / "corpus"

# Closed-class English function words only. Never add a corpus noun or verb
# here to make a query pass: that silently weakens the guard.
_STOPWORDS = frozenset(
    """
    a an and are as at be been being but by can could did do does doing for from
    how i if in into is it its may me might must my no nor not of on or our ours
    should so than that the their them then there these they this those to too
    was we were what when where which who why will with would you your
    """.split()  # noqa: SIM905
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Distinctive fixture identifiers and product tokens no semantic query may use.
_FORBIDDEN_TOKENS = (
    "enablepelimnewlogic",
    "pelim",
    "e_restore_77",
    "faiss",
    "bm25",
    "bm25s",
    "rrf",
    "trie",
    "mcp",
    "guaipeca",
)


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS]


def _ngrams(tokens: list[str], n: int = 2) -> set[tuple[str, ...]]:
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _load_config() -> GuaipecaConfig:
    return GuaipecaConfig.from_yaml(str(FIXTURE_DIR / "config.yaml"))


def _scan_files(cfg: GuaipecaConfig) -> list[str]:
    # _scan_files only reads .corpus/.indexing; __new__ avoids __init__'s
    # index_dir mkdir side effect in a test.
    index = CorpusIndex.__new__(CorpusIndex)
    index.corpus = cfg.corpora[0]
    index.indexing = cfg.indexing
    return index._scan_files()


def _read_corpus(corpus_dir: Path | None = None) -> dict[str, str]:
    cfg = _load_config()
    # Use the indexer's own predicate (recursion, lowercase extensions,
    # exclude_dirs, max_file_size) instead of reimplementing file selection.
    cfg.corpora[0].path = str(corpus_dir if corpus_dir is not None else CORPUS_DIR)
    paths = _scan_files(cfg)
    assert paths, "fixture corpus has no indexable files"

    root = Path(cfg.corpora[0].path).resolve()
    corpus: dict[str, str] = {}
    for raw in paths:
        path = Path(raw)
        name = path.resolve().relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix in {".md", ".txt"}:
            corpus[name] = path.read_text(encoding="utf-8", errors="replace")
        elif suffix == ".pdf":
            with pymupdf.open(path) as doc:
                corpus[name] = "\n".join(page.get_text() for page in doc)
        else:
            raise AssertionError(f"unhandled indexed suffix: {name}")

    assert "long_pdf.pdf" in corpus, "fixture corpus is missing long_pdf.pdf"
    assert corpus["long_pdf.pdf"].strip(), "PDF extraction returned empty text"
    return corpus


def _violations(
    queries: list[dict], corpus: dict[str, str]
) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for q in queries:
        if q["kind"] != "semantic":
            continue
        qgrams = _ngrams(_tokens(q["query"]))
        for name, text in corpus.items():
            for gram in sorted(qgrams & _ngrams(_tokens(text))):
                out.append((q["query"], name, " ".join(gram)))
    return out


def test_tokeniser_contract():
    """The tokenisation rule is pinned; a silent change becomes visible."""
    assert _tokens("Command-line OPERATIONS, and YAML!") == [
        "command",
        "line",
        "operations",
        "yaml",
    ]


def test_semantic_queries_share_no_corpus_bigram():
    """No semantic query shares a 2-token run with any corpus file."""
    corpus = _read_corpus()
    # The guard must not pass vacuously if PDF extraction silently returns "".
    assert corpus["long_pdf.pdf"].strip()

    violations = _violations(er.load_golden_set(str(GOLDEN)), corpus)
    assert violations == [], "\n".join(
        f"{query!r} shares {gram!r} with {name}" for query, name, gram in violations
    )


def test_guard_ignores_non_corpus_files(tmp_path):
    """Stray artefacts follow the indexer predicate: ignored, not fatal."""
    corpus_dir = tmp_path / "corpus"
    shutil.copytree(CORPUS_DIR, corpus_dir)
    (corpus_dir / ".DS_Store").write_bytes(b"\x00not a corpus file")
    (corpus_dir / "sub").mkdir()
    (corpus_dir / "sub" / ".DS_Store").write_bytes(b"\x00not a corpus file")

    corpus = _read_corpus(corpus_dir)
    assert ".DS_Store" not in corpus
    assert "sub/.DS_Store" not in corpus
    assert "long_pdf.pdf" in corpus
    assert _violations(er.load_golden_set(str(GOLDEN)), corpus) == []


def test_guard_rejects_relabelled_lexical_query(tmp_path):
    """Negative control: a known verbatim query is caught in the PDF."""
    data = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    changed = False
    for q in data["queries"]:
        if q["query"] == "command line operations and YAML syntax":
            q["kind"] = "semantic"
            changed = True
    assert changed, "negative-control query no longer exists in the golden set"

    temp_golden = tmp_path / "golden.yaml"
    temp_golden.write_text(yaml.safe_dump(data), encoding="utf-8")

    violations = _violations(er.load_golden_set(str(temp_golden)), _read_corpus())
    assert violations
    assert any(name == "long_pdf.pdf" for _, name, _ in violations)


def test_former_semantic_queries_are_lexical():
    """The relabel is preserved even where the 2-gram guard would pass."""
    by_query = {q["query"]: q for q in er.load_golden_set(str(GOLDEN))}
    for text in (
        "how do I convert documents to markdown and chunk them",
        "why should I rebuild the index from scratch",
    ):
        assert by_query[text]["kind"] == "lexical"


def test_semantic_queries_avoid_fixture_identifiers():
    """Semantic query text carries no distinctive identifier or product token."""
    for q in er.load_golden_set(str(GOLDEN)):
        if q["kind"] != "semantic":
            continue
        lowered = q["query"].lower()
        for token in _FORBIDDEN_TOKENS:
            assert token not in lowered, f"{q['query']!r} contains {token!r}"
