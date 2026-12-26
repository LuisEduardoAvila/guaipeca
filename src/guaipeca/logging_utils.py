"""Dependency-free helpers shared by the logging paths."""

from __future__ import annotations


def _escape_control_bytes(text: str) -> str:
    """Render C0/DEL/C1 controls as ``\\xNN`` so log output stays inert."""
    return "".join(
        f"\\x{ord(char):02x}"
        if ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F
        else char
        for char in text
    )
