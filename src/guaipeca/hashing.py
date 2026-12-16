"""Content hashing shared by the index, converter and upload paths.

All three used to carry their own copy of the same SHA256-over-file loop, so
the digest was defined three times. One helper keeps them in step: change
detection in ``index.py``, the converter cache key and the upload manifest's
drift check must agree on what "the same file" means.
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_file(path: str | Path) -> str:
    """SHA256 hex digest of a file's content.

    Reads in 8192-byte blocks so a large document is never fully resident
    just to be hashed.
    """
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()
