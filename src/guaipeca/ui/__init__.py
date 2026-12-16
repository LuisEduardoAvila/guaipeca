"""Read-only browser UI for Guaipeca.

The package is imported only from ``cmd_ui`` (and tests). Importing
:mod:`guaipeca.cli` must not pull in Starlette, Jinja2 or this package; see
``tests/test_lazy_imports.py``.
"""

__all__: list[str] = []
