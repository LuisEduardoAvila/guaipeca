#!/usr/bin/env python3
"""Sanitisation gate for the staged diff (AGENTS.md, issue #126).

Scans the lines a commit would ADD, per ``git diff --cached -U0``, and
reports any value that looks private: a real IPv4 address, a personal
``/home/<name>`` or ``/Users/<name>`` path, or a Tailscale ``*.ts.net``
name. Each candidate is checked against the allowlist individually, so a
real value on the same line as a placeholder is still reported.

The gate is ADVISORY: no pre-commit hook runs it and CI does not run it.
Run it before committing; fix the document rather than the check.

Exit codes: 0 clean, 1 findings (one ``path:line: match`` per line on
stdout), 2 git could not read the index.
"""

from __future__ import annotations

import re
import subprocess
import sys

# Dotted quad with an optional /prefix; octets are validated 0-255. The
# boundaries reject a fifth numeric component (a longer dotted version),
# while still matching a filename suffix after the address.
_IPV4_RE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,3})?(?!\w|\.\d)"
)
# The slash must not follow a word character or a dot, so a URL such as
# https://example.com/home/x is not a path hit.
_HOME_RE = re.compile(r"(?<![\w.])(/(?:home|Users)/[A-Za-z0-9._-]+)")
# Any dotted name under the Tailscale domain.
_TSNET_RE = re.compile(r"\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.ts\.net)\b")
# New-file start line of a hunk header: @@ -a[,b] +c[,d] @@
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# Exact literal strings that are not private. Compared per match, never
# per line: no network membership, so 0.0.0.0/0 does not allow every
# IPv4 address.
_ALLOWED_IPS = {
    "0.0.0.0",
    "0.0.0.0/0",
    "255.255.255.255",
    "127.0.0.1",
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "192.168.x",
    "192.168.x.y",
    "100.x.y.z",
}
# Allowed <name> for /home/<name> and /Users/<name>.
_ALLOWED_HOME_NAMES = {
    "example",
    "Shared",
    "you",
    "secret",
    "a",
    "user",
    "username",
    "name",
}
# Tailscale template forms, verbatim.
_ALLOWED_TSNET = {
    "host.tailnet-name.ts.net",
    "tailnet-name.ts.net",
    "tailnet.ts.net",
    "name.tailnet.ts.net",
}


def _valid_ipv4(ip: str) -> bool:
    return all(0 <= int(octet) <= 255 for octet in ip.split("."))


def scan_line(line: str) -> list[str]:
    """Return the private values in one line of text, in line order.

    A line containing ``sanitize-ignore`` is skipped: the escape for a
    deliberate version number or an intentional example, never for a real
    value.
    """
    if "sanitize-ignore" in line:
        return []
    hits: list[tuple[int, str]] = []
    for m in _IPV4_RE.finditer(line):
        candidate = m.group(1) + (m.group(2) or "")
        if _valid_ipv4(m.group(1)) and candidate not in _ALLOWED_IPS:
            hits.append((m.start(), candidate))
    for m in _HOME_RE.finditer(line):
        name = m.group(1).rsplit("/", 1)[-1]
        if name not in _ALLOWED_HOME_NAMES:
            hits.append((m.start(), m.group(1)))
    for m in _TSNET_RE.finditer(line):
        if m.group(1) not in _ALLOWED_TSNET:
            hits.append((m.start(), m.group(1)))
    return [candidate for _, candidate in sorted(hits)]


def scan_diff(diff_text: str) -> list[tuple[str, int, str]]:
    """Parse a unified diff and return ``(path, new_line, match)`` findings.

    The path comes from the block's ``+++ b/<path>`` line (the ``b/``
    prefix and the trailing tab git adds for paths with spaces are
    stripped; ``/dev/null`` means the file is deleted and carries no
    path). After a block's first ``@@`` header, every line is content:
    ``+`` lines are added text (exactly one leading ``+`` stripped), so a
    content line that renders as ``+++ ...`` inside a hunk is still
    scanned, and each new ``@@`` header restarts the line count from its
    ``+c,d`` side.
    """
    findings: list[tuple[str, int, str]] = []
    path = ""
    has_path = False
    in_hunk = False
    new_line = 0
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git"):
            path, has_path, in_hunk, new_line = "", False, False, 0
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                target = raw[4:].removeprefix("b/").rstrip("\t")
                if target != "/dev/null":
                    path, has_path = target, True
                    # The old pipeline also saw the +++ path, so a private
                    # value in a new filename must still be reported.
                    for candidate in scan_line(target):
                        findings.append((target, 0, candidate))
            elif raw.startswith("@@"):
                m = _HUNK_RE.match(raw)
                if m:
                    in_hunk = True
                    new_line = int(m.group(1))
            continue
        if raw.startswith("@@"):
            m = _HUNK_RE.match(raw)
            if m:
                new_line = int(m.group(1))
            continue
        if raw.startswith("+"):
            for candidate in scan_line(raw[1:]):
                if has_path:
                    findings.append((path, new_line, candidate))
            new_line += 1
        elif raw.startswith(" "):
            new_line += 1
    return findings


def main() -> int:
    cmd = [
        "git",
        "-c",
        "core.quotePath=false",
        "diff",
        "--cached",
        "-U0",
        "--no-color",
        "--no-ext-diff",
    ]
    try:
        proc = subprocess.run(
            cmd, check=False, capture_output=True, text=True, errors="replace"
        )
    except OSError as exc:
        print(f"check_sanitised: cannot run git: {exc}", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        print(f"check_sanitised: git could not read the index: {detail}", file=sys.stderr)
        return 2
    findings = scan_diff(proc.stdout)
    for path, line_no, candidate in findings:
        print(f"{path}:{line_no}: {candidate}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
