#!/usr/bin/env python3
"""Sanitisation gate for the staged diff (AGENTS.md, issue #126).

Scans the lines a commit would ADD, per ``git diff --cached -U0``, and
reports any value that looks private: a real IPv4 address, a personal
``/home/<name>`` or ``/Users/<name>`` path, or a Tailscale ``*.ts.net``
name. Each candidate is checked against the allowlist individually, so a
real value on the same line as a placeholder is still reported.

Changed filenames are scanned too (via ``--name-only -z``); a private
value in a new or renamed filename is reported at line 0. The diff is
read with a fixed shape (``diff.noprefix=false``,
``diff.mnemonicPrefix=false``, ``diff.relative=false``, ``--no-textconv``),
so a repository-local ``diff.*`` setting cannot rename the paths the gate
sees, and ``diff.relative=true`` cannot hide staged files outside the
caller's current directory.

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
# boundaries reject a preceding digit or ``digit.`` (a longer dotted
# version), so ``1.2.3.4.5`` does not match its four-part prefix, while a
# quad preceded by ``x`` or ``...`` still does.
_IPV4_RE = re.compile(
    r"(?<!\d)(?<!\d\.)(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,3})?(?!\w|\.\d)"
)
# The slash must not follow a word character or a dot, so a URL such as
# https://example.com/home/x is not a path hit.
_HOME_RE = re.compile(r"(?<![\w.])(/(?:home|Users)/[A-Za-z0-9._-]+)")
# Any dotted name under the Tailscale domain, case-insensitive.
_TSNET_RE = re.compile(
    r"\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.ts\.net)\b", re.IGNORECASE
)
# New-file start line of a hunk header: @@ -a[,b] +c[,d] @@
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# The escape is a trailing comment, not a bare word: ``# sanitize-ignore``,
# ``// sanitize-ignore`` or ``<!-- sanitize-ignore ... -->``.
_IGNORE_RE = re.compile(r"(?:#|//|<!--)\s*sanitize-ignore\b[^\n]*$")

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
    # Container-internal account created by Dockerfile.usertest and passed as
    # HOME to the executable user-test scripts. It is never a real person's
    # login, so it cannot leak an identity. Allowlisted rather than rewritten
    # because the literal path has to match the image, or the tests stop
    # exercising the documented ~/.guaipeca layout.
    "tester",
}
# Tailscale template forms, verbatim (compared lower-cased).
_ALLOWED_TSNET = {
    "host.tailnet-name.ts.net",
    "tailnet-name.ts.net",
    "tailnet.ts.net",
    "name.tailnet.ts.net",
}


def _valid_ipv4(ip: str) -> bool:
    return all(0 <= int(octet) <= 255 for octet in ip.split("."))


def _allowed_ip(candidate: str, ip: str) -> bool:
    """Whether a matched dotted quad is an allowed literal.

    An exact allowlist literal is allowed, a ``/32`` of an allowed
    literal names the same single host, and all of loopback (127/8) is
    local. Nothing else — no network membership.
    """
    if candidate in _ALLOWED_IPS:
        return True
    if ip.startswith("127."):
        return True
    base, _, prefix = candidate.partition("/")
    return prefix == "32" and base in _ALLOWED_IPS


def _private_ipv4(ip: str) -> bool:
    """Whether a dotted quad sits in a private range the escape must not cover.

    10/8, 172.16/12, 192.168/16 and 100.64/10 are the ranges a home or lab
    machine actually occupies. Loopback (127/8) is already allowlisted, so it
    never reaches this check; the RFC 5737 documentation blocks are public
    and stay escapable like any version-like quad.
    """
    a, b, _, _ = (int(octet) for octet in ip.split("."))
    return (
        a == 10
        or (a == 172 and 16 <= b <= 31)
        or (a == 192 and b == 168)
        or (a == 100 and 64 <= b <= 127)
    )


def scan_line(line: str) -> list[str]:
    """Return the private values in one line of text, in line order.

    A trailing comment carrying the escape (``# sanitize-ignore``,
    ``// sanitize-ignore`` or ``<!-- sanitize-ignore ... -->``) suppresses
    a finding only for a non-private, version-like dotted quad: the gate
    cannot tell such a quad from a real address, and that is the escape's
    only use. It never suppresses a private-range IPv4 address (10/8,
    172.16/12, 192.168/16, 100.64/10), a ``/home/<name>`` or
    ``/Users/<name>`` path, or a ``*.ts.net`` name — those are reported
    regardless. The bare word anywhere else in the line is not an escape.
    """
    escaped = _IGNORE_RE.search(line) is not None
    hits: list[tuple[int, str]] = []
    for m in _IPV4_RE.finditer(line):
        ip = m.group(1)
        candidate = ip + (m.group(2) or "")
        if not _valid_ipv4(ip) or _allowed_ip(candidate, ip):
            continue
        if escaped and not _private_ipv4(ip):
            continue
        hits.append((m.start(), candidate))
    for m in _HOME_RE.finditer(line):
        name = m.group(1).rsplit("/", 1)[-1]
        if name not in _ALLOWED_HOME_NAMES:
            hits.append((m.start(), m.group(1)))
    for m in _TSNET_RE.finditer(line):
        if m.group(1).lower() not in _ALLOWED_TSNET:
            hits.append((m.start(), m.group(1)))
    return [candidate for _, candidate in sorted(hits)]


def scan_paths(names: str) -> list[tuple[str, int, str]]:
    """Scan NUL-separated changed filenames; report at line 0.

    ``names`` is the output of ``git diff --cached --name-only -z``;
    every name that carries a private value is reported as
    ``(path, 0, match)``.
    """
    findings: list[tuple[str, int, str]] = []
    for path in names.split("\0"):
        if not path:
            continue
        for candidate in scan_line(path):
            findings.append((path, 0, candidate))
    return findings


def scan_diff(diff_text: str) -> list[tuple[str, int, str]]:
    """Parse a unified diff and return ``(path, new_line, match)`` findings.

    The path comes from the block's ``+++ b/<path>`` line (the ``b/``
    prefix and the trailing tab git adds for paths with spaces are
    stripped; ``/dev/null`` means the file is deleted and carries no
    path) and is used only for content attribution. Filenames are
    scanned separately by :func:`scan_paths`. After a block's first
    ``@@`` header, every line is content: ``+`` lines are added text
    (exactly one leading ``+`` stripped), so a content line that renders
    as ``+++ ...`` inside a hunk is still scanned, and each new ``@@``
    header restarts the line count from its ``+c,d`` side.

    The text is split on ``\\n`` only: ``splitlines()`` would also break
    at CR, VT, FF, NEL and the Unicode line separators, silently dropping
    any added line that ends in one of them.
    """
    findings: list[tuple[str, int, str]] = []
    path = ""
    has_path = False
    in_hunk = False
    new_line = 0
    for raw in diff_text.split("\n"):
        raw = raw.removesuffix("\r")
        if raw.startswith("diff --git"):
            path, has_path, in_hunk, new_line = "", False, False, 0
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                target = raw[4:].removeprefix("b/").rstrip("\t")
                if target != "/dev/null":
                    path, has_path = target, True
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
        "-c",
        "diff.noprefix=false",
        "-c",
        "diff.mnemonicPrefix=false",
        "-c",
        "diff.relative=false",
        "diff",
        "--cached",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
    ]
    # Read git's output as bytes: a text-mode (universal-newline) decode
    # would turn a lone CR inside an added line into LF, dropping the line's
    # leading "+" from the parser's point of view. Decode with
    # surrogateescape so no byte sequence can raise or be mangled.
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True)
    except OSError as exc:
        print(f"check_sanitised: cannot run git: {exc}", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        detail = (
            proc.stderr.decode("utf-8", errors="replace").strip()
            or proc.stdout.decode("utf-8", errors="replace").strip()
        )
        print(f"check_sanitised: git could not read the index: {detail}", file=sys.stderr)
        return 2
    names_cmd = [
        "git",
        "-c",
        "core.quotePath=false",
        "-c",
        "diff.relative=false",
        "diff",
        "--cached",
        "--name-only",
        "-z",
        "--diff-filter=ACMRT",
    ]
    try:
        names_proc = subprocess.run(names_cmd, check=False, capture_output=True)
    except OSError as exc:
        print(f"check_sanitised: cannot run git: {exc}", file=sys.stderr)
        return 2
    if names_proc.returncode != 0:
        detail = (
            names_proc.stderr.decode("utf-8", errors="replace").strip()
            or names_proc.stdout.decode("utf-8", errors="replace").strip()
        )
        print(f"check_sanitised: git could not read the index: {detail}", file=sys.stderr)
        return 2
    diff_text = proc.stdout.decode("utf-8", errors="surrogateescape")
    names_text = names_proc.stdout.decode("utf-8", errors="surrogateescape")
    findings = scan_paths(names_text) + scan_diff(diff_text)
    for path, line_no, candidate in findings:
        print(f"{path}:{line_no}: {candidate}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
