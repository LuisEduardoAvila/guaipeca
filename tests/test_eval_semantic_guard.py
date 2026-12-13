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

import yaml

# The package and the tool live outside tests/; import them explicitly.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_helpers
import eval_retrieval as er

from guaipeca.converter import Converter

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


def _read_corpus(corpus_dir: Path | None = None) -> dict[str, str]:
    """Corpus text exactly as the indexer produces it.

    Every file goes through ``Converter.convert``, the code path the indexer
    embeds: Markdown/text pass through, and the fixture PDF goes through the
    heading detector and falls back to markitdown/pdfminer. Reading the source
    with another extractor would guard a proxy corpus, and the token streams
    would match only by accident.
    """
    # Use the indexer's own predicate (recursion, lowercase extensions,
    # exclude_dirs, max_file_size) instead of reimplementing file selection.
    paths = eval_helpers.scan_corpus_files(corpus_dir)
    assert paths, "fixture corpus has no indexable files"

    root = Path(corpus_dir if corpus_dir is not None else CORPUS_DIR).resolve()
    converter = Converter()
    corpus: dict[str, str] = {}
    for path in paths:
        name = path.resolve().relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix not in {".md", ".txt", ".pdf"}:
            raise AssertionError(f"unhandled indexed suffix: {name}")
        corpus[name] = converter.convert(str(path))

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

    queries = er.load_golden_set(str(GOLDEN))
    # The guard must not pass vacuously if the kind is renamed/mistyped or a
    # query tokenises to fewer than two words.
    semantic = [q for q in queries if q["kind"] == "semantic"]
    assert len(semantic) >= 5, (
        f"golden set has {len(semantic)} semantic queries; the guard needs at "
        "least five to check anything"
    )
    for q in semantic:
        assert _ngrams(_tokens(q["query"])), (
            f"semantic query {q['query']!r} yields no 2-gram; the guard would "
            "skip it"
        )

    violations = _violations(queries, corpus)
    assert violations == [], "\n".join(
        f"{query!r} shares {gram!r} with {name}" for query, name, gram in violations
    )


def test_guard_reads_corpus_through_the_converter(monkeypatch):
    """The guard reads the text the indexer embeds, not a raw PDF extraction.

    The index embeds ``Converter().convert`` output, so the guard must call it
    too. Spy on the converter: if the guard ever goes back to reading the PDF
    with ``pymupdf`` directly, this fails even when the two texts happen to be
    identical. A raw read is wrong by construction because that text is never
    embedded.
    """
    seen: list[str] = []

    def fake_convert(self, file_path):
        seen.append(str(file_path))
        return "sentinel conversion output"

    monkeypatch.setattr(Converter, "convert", fake_convert)
    corpus = _read_corpus()
    assert seen, "_read_corpus did not call Converter.convert"
    assert "long_pdf.pdf" in corpus
    assert all(text == "sentinel conversion output" for text in corpus.values())


def test_converted_pdf_has_a_token_stream():
    """The converted PDF is non-empty and tokenises, so the guard cannot pass
    vacuously against an empty or unreadable conversion."""
    text = Converter().convert(str(CORPUS_DIR / "long_pdf.pdf"))
    assert text.strip()
    assert _ngrams(_tokens(text)), "converted PDF yields no token 2-grams"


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
