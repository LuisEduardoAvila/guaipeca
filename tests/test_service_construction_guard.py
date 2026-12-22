"""No ``src/guaipeca`` file outside the factory may construct a service.

guaipeca#212's regression gate. The migration in ``services.py`` is only worth
anything if a sixth hand-written construction site cannot appear later: the
field lists agreed by inspection for as long as nobody checked them, and a
comment was the whole maintenance plan.

The scan is a plain substring grep over the package's own ``*.py`` files — the
criterion says "greps each line", and every construction in ``src/`` is a
single-line call. A construction *split* across lines is still caught, because
the ``Name(`` token sits on the opening line. What does evade the match, measured
against this scanner: an aliased import (``from … import Converter as _C``, then
``_C(…)``), ``getattr(module, "Converter")(…)``, and a local alias
(``cls = Converter; cls(…)``). ``tests/`` is deliberately out of scope: it holds
116 matching lines across 33 files, mostly the doubles these very tests need, so
scanning it would forbid the test strategy and prove nothing.

``tests/`` is also outside AC-7's lint criterion, which names ``ruff check src``
only; the issue lists the test-only lint baseline as out of scope. The
``import guaipeca.services as services`` alias below is therefore one ``PLR0402``
finding on that baseline, not a regression this change is measured against.
"""

from __future__ import annotations

from pathlib import Path

import guaipeca
import guaipeca.services as services

CONSTRUCTION_TOKENS = ("EmbeddingService(", "Converter(", "Searcher(")


def _construction_sites(root: Path) -> dict[Path, list[str]]:
    """Map each file under *root* that constructs a service to its matching lines."""
    sites: dict[Path, list[str]] = {}
    for path in sorted(root.rglob("*.py")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        matches = [
            line.strip()
            for line in lines
            if any(token in line for token in CONSTRUCTION_TOKENS)
        ]
        if matches:
            sites[path.resolve()] = matches
    return sites


def test_scanner_reports_a_construction_outside_the_factory(tmp_path):
    """Negative control: the scanner does not silently match nothing.

    A temp tree is used, so no tracked file has to be edited to prove the guard
    fires.
    """
    (tmp_path / "innocent.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "rogue.py").write_text(
        "from somewhere import Converter\n\nconverter = Converter()\n",
        encoding="utf-8",
    )

    sites = _construction_sites(tmp_path)

    assert set(sites) == {(tmp_path / "rogue.py").resolve()}
    assert sites[(tmp_path / "rogue.py").resolve()] == ["converter = Converter()"]


def test_factory_module_is_the_only_file_that_constructs_services():
    """AC-6: the factory is the only file in the package that constructs them.

    The exemption is the factory module by *resolved path*, not by name: a
    sibling added later as ``services_helpers.py`` is not exempt.
    """
    package_root = Path(guaipeca.__file__).resolve().parent
    factory = Path(services.__file__).resolve()

    sites = _construction_sites(package_root)

    assert set(sites) == {factory}, (
        "only the factory may construct EmbeddingService, Converter or Searcher; "
        f"found: { {str(path): lines for path, lines in sites.items()} }"
    )
