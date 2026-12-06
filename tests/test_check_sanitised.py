"""Tests for the sanitisation gate (tools/check_sanitised.py, issue #126).

The fixtures below are synthetic — TEST-NET addresses, a generic
placeholder name, an invented tailnet. The public (version-like) quads
carry a trailing ``# sanitize-ignore``, the escape the gate itself
documents for them; the path and tailnet fixtures are built from parts,
because the escape never suppresses those and a complete literal would
make this file fail its own gate when staged. Allowed literals are
written as-is; they are what the allowlist is for.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

# The tool lives outside the package; import it explicitly.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_sanitised as cs

# Synthetic fixtures. The public (version-like) quads may carry the trailing
# comment the gate itself documents, because a non-private quad is exactly
# what the escape covers; the path and tailnet fixtures are built from parts
# instead, because the escape never suppresses those and a complete literal
# would make this file fail its own gate.
REAL_IP = "192.0.2.7"  # sanitize-ignore: TEST-NET-1 fixture
OTHER_IP = "198.51.100.9"  # sanitize-ignore: TEST-NET-2 fixture
REAL_HOME = "/home/" + "alice"  # parts: the escape never covers /home/<name>
REAL_TSNET = ("nas" + "-01") + "." + ("example" + "-net") + ".ts.net"  # parts: never covers *.ts.net
VERSION_QUAD = "1.2.3" + ".4"


def _findings(line: str) -> list[str]:
    return cs.scan_line(line)


# --------------------------------------------------------------------------
# 1. allowlisted literals never report
# --------------------------------------------------------------------------

def test_allowlisted_ips_and_placeholders_are_clean():
    line = "0.0.0.0 0.0.0.0/0 255.255.255.255 127.0.0.0/8 10.0.0.0/8 192.168.x 100.x.y.z"
    assert _findings(line) == []


def test_allowlisted_tailnet_forms_are_clean():
    assert _findings("see tailnet.ts.net for docs") == []
    assert _findings("the template host.tailnet-name.ts.net stays") == []
    assert _findings("e.g. name.tailnet.ts.net") == []


# --------------------------------------------------------------------------
# 2. one finding per real match, never per line
# --------------------------------------------------------------------------

def test_real_ip_reports_one_finding():
    assert _findings("connect to " + REAL_IP + " now") == [REAL_IP]


def test_real_ip_beside_allowed_values_still_reports():
    line = "route " + REAL_IP + " next to 100.x.y.z, 127.0.0.1 and example.com"
    assert _findings(line) == [REAL_IP]


def test_two_real_ips_on_one_line_report_each():
    line = "from " + REAL_IP + " to " + OTHER_IP
    assert _findings(line) == [REAL_IP, OTHER_IP]


# --------------------------------------------------------------------------
# 3. allowlist is per match: a wildcard form beside a real IP does not
#    suppress the real IP
# --------------------------------------------------------------------------

def test_wildcard_beside_real_ip_reports_only_the_real_ip():
    assert _findings("0.0.0.0/0 and " + REAL_IP) == [REAL_IP]


# --------------------------------------------------------------------------
# 4. /home/<name> and /Users/<name>
# --------------------------------------------------------------------------

def test_real_home_path_reports():
    assert _findings("config at " + REAL_HOME + "/corpus/secret.md") == [REAL_HOME]


def test_allowed_home_paths_are_clean():
    for path in [
        "/home/example/x",
        "/home/you/x",
        "/home/secret/x",
        "/home/a/b/c.md",
        "/Users/Shared/x",
    ]:
        assert _findings("keep " + path) == [], path


def test_url_containing_home_segment_is_not_a_path_hit():
    assert _findings("fetch https://example.com/home/x/page") == []


def test_real_users_path_reports():
    real_users = "/Users/" + ("bo" + "b")
    assert _findings("read " + real_users + "/x") == [real_users]


def test_real_tailnet_name_reports():
    assert _findings("reach " + REAL_TSNET) == [REAL_TSNET]


def test_tailnet_match_is_case_insensitive():
    assert _findings("reach " + REAL_TSNET.upper()) == [REAL_TSNET.upper()]


def test_longer_dotted_string_is_not_a_quad():
    # A five-part dotted version is not an IPv4 address; the boundary check
    # must not report its four-part prefix.
    assert _findings("build " + VERSION_QUAD + ".5") == []


def test_quad_preceded_by_word_or_dots_reports():
    assert _findings("x" + REAL_IP) == [REAL_IP]
    assert _findings("..." + REAL_IP) == [REAL_IP]


def test_bare_hostname_line_is_not_detected():
    # Documented limitation: only *.ts.net names are candidates, so a bare
    # hostname passes the gate and needs manual review.
    assert _findings("connect to machine over the tailnet") == []


# --------------------------------------------------------------------------
# 5. version-like dotted quads are flagged; sanitize-ignore is the escape
# --------------------------------------------------------------------------

def test_version_like_quad_reports():
    assert _findings("version " + VERSION_QUAD + " of the tool") == [VERSION_QUAD]


def test_sanitize_ignore_comment_skips_the_line():
    plain = "version " + VERSION_QUAD + " of the tool"
    assert _findings(plain) == [VERSION_QUAD]
    assert _findings(plain + "  # sanitize-ignore") == []


def test_bare_inline_sanitize_ignore_is_not_an_escape():
    # The escape is a trailing comment; the bare word anywhere else does
    # not suppress the finding.
    line = "server " + REAL_IP + " sanitize-ignore"
    assert _findings(line) == [REAL_IP]
    assert _findings(line + "  # sanitize-ignore") == []


# --------------------------------------------------------------------------
# 5b. the escape's exact scope: only a non-private, version-like dotted quad
# --------------------------------------------------------------------------

def test_private_range_ipv4_with_escape_still_reports():
    # A private-range address sits on a real home or lab machine, so the
    # escape must never cover it even when it is present.
    for ip in ["192.168." + "42.7", "10." + "0.0.5", "100.127." + "56.18"]:
        line = "server " + ip + "  # sanitize-ignore"
        assert _findings(line) == [ip], ip


def test_home_path_with_escape_still_reports():
    line = "config at " + REAL_HOME + "/x  # sanitize-ignore"
    assert _findings(line) == [REAL_HOME]


def test_tailnet_name_with_escape_still_reports():
    line = "reach " + REAL_TSNET + "  # sanitize-ignore"
    assert _findings(line) == [REAL_TSNET]


def test_version_quad_with_escape_is_clean():
    # A version-like quad is the escape's only legitimate use: the gate
    # cannot tell it from a real address, so the escape suppresses it.
    plain = "version " + VERSION_QUAD + " of the tool"
    assert _findings(plain) == [VERSION_QUAD]
    assert _findings(plain + "  # sanitize-ignore") == []


# --------------------------------------------------------------------------
# 6. loopback and /32 of an allowed literal
# --------------------------------------------------------------------------

def test_loopback_and_host_forms_of_allowed_literals_are_clean():
    assert _findings("local 127.0.0.2 and 127.0.0.1/32 and 255.255.255.255/32") == []


def test_host_of_a_real_ip_is_not_allowed():
    assert _findings("host " + REAL_IP + "/32") == [REAL_IP + "/32"]


# --------------------------------------------------------------------------
# 7. diff parser: headers, line numbers, paths
# --------------------------------------------------------------------------

def test_fake_header_inside_hunk_is_content():
    diff = (
        "diff --git a/docs/x.md b/docs/x.md\n"
        "--- a/docs/x.md\n"
        "+++ b/docs/x.md\n"
        "@@ -1 +1,2 @@\n"
        "-old one\n"
        "+line one has " + REAL_IP + "\n"
        # An added line whose text starts with "++ " renders as "+++ ..."
        # here, the exact shape a prefix-only parser mistakes for a header.
        "+++ b/fake-header " + REAL_IP + "\n"
        "@@ -2 +3 @@\n"
        "-old two\n"
        "+line two has " + REAL_IP + "\n"
    )
    findings = cs.scan_diff(diff)
    assert findings == [
        ("docs/x.md", 1, REAL_IP),
        ("docs/x.md", 2, REAL_IP),
        ("docs/x.md", 3, REAL_IP),
    ]


def test_added_line_ending_in_an_exotic_line_ending_is_scanned():
    # splitlines() breaks at these characters, dropping the tail fragment
    # from both the scan and the line count; the parser splits on "\n" only.
    for sep in ["\u2028", "\x0c", "\x85", "\r"]:
        diff = (
            "diff --git a/docs/x.md b/docs/x.md\n"
            "--- a/docs/x.md\n"
            "+++ b/docs/x.md\n"
            "@@ -1 +1 @@\n"
            "+note" + sep + "server " + REAL_IP + "\n"
        )
        assert cs.scan_diff(diff) == [("docs/x.md", 1, REAL_IP)], repr(sep)


def test_new_file_block_reports_under_its_path():
    diff = (
        "diff --git a/docs/new.md b/docs/new.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/docs/new.md\n"
        "@@ -0,0 +1,2 @@\n"
        "+first " + REAL_IP + "\n"
        "+second clean\n"
    )
    assert cs.scan_diff(diff) == [("docs/new.md", 1, REAL_IP)]


def test_scan_paths_reports_changed_filenames_at_line_zero():
    names = "docs/ok.md\0" + "docs/" + REAL_IP + ".md\0"
    assert cs.scan_paths(names) == [("docs/" + REAL_IP + ".md", 0, REAL_IP)]


def test_path_with_space_strips_the_git_tab():
    diff = (
        "diff --git a/docs/my notes.md b/docs/my notes.md\n"
        "--- a/docs/my notes.md\n"
        "+++ b/docs/my notes.md\t\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+now " + REAL_HOME + "/x\n"
    )
    assert cs.scan_diff(diff) == [("docs/my notes.md", 1, REAL_HOME)]


def test_deletion_only_diff_has_no_findings():
    diff = (
        "diff --git a/docs/gone.md b/docs/gone.md\n"
        "deleted file mode 100644\n"
        "--- a/docs/gone.md\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-" + REAL_IP + "\n"
        "-" + REAL_HOME + "/x\n"
    )
    assert cs.scan_diff(diff) == []


def test_clean_diff_reports_nothing():
    diff = (
        "diff --git a/docs/ok.md b/docs/ok.md\n"
        "--- a/docs/ok.md\n"
        "+++ b/docs/ok.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+now on 127.0.0.1 and 100.x.y.z\n"
    )
    assert cs.scan_diff(diff) == []


# --------------------------------------------------------------------------
# 8. CLI end-to-end in a temporary repository
# --------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


def _run_gate(cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_sanitised.py")],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    return tmp_path


def test_cli_reports_staged_real_value(repo: Path):
    (repo / "docs").mkdir()
    (repo / "docs" / "x.md").write_text("server is " + REAL_IP + "\n")
    _git(repo, "add", "docs/x.md")
    proc = _run_gate(repo)
    assert proc.returncode == 1
    assert proc.stdout == "docs/x.md:1: " + REAL_IP + "\n"


def test_cli_clean_repo_exits_zero(repo: Path):
    (repo / "docs").mkdir()
    (repo / "docs" / "x.md").write_text("server is 127.0.0.1\n")
    _git(repo, "add", "docs/x.md")
    proc = _run_gate(repo)
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_cli_ignores_unstaged_values(repo: Path):
    (repo / "docs").mkdir()
    clean = (repo / "docs" / "x.md")
    clean.write_text("clean first\n")
    _git(repo, "add", "docs/x.md")
    clean.write_text("clean first\nnow " + REAL_IP + "\n")
    proc = _run_gate(repo)
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_cli_reports_a_renamed_path_with_a_private_name(repo: Path):
    (repo / "docs").mkdir()
    (repo / "docs" / "plain.md").write_text("nothing private here\n")
    _git(repo, "add", "docs/plain.md")
    _git(repo, "mv", "docs/plain.md", "docs/" + REAL_IP + ".md")
    proc = _run_gate(repo)
    assert proc.returncode == 1
    assert proc.stdout == "docs/" + REAL_IP + ".md:0: " + REAL_IP + "\n"


def test_cli_diff_shape_is_pinned_against_repo_config(
    repo: Path, monkeypatch, capsys
):
    # The hostile repo config alone cannot prove the pin: the parser
    # tolerates an unprefixed "+++ " line, so the same findings print with
    # or without the -c flags. Spy on subprocess.run to assert the flags
    # are on the command line; remove one from the tool and this fails.
    _git(repo, "config", "diff.noprefix", "true")
    _git(repo, "config", "diff.mnemonicPrefix", "true")
    (repo / "docs").mkdir()
    (repo / "docs" / "x.md").write_text("server is " + REAL_IP + "\n")
    _git(repo, "add", "docs/x.md")
    argvs: list[list[str]] = []
    real_run = subprocess.run

    def spy(cmd, *args, **kwargs):
        argvs.append(list(cmd))
        kwargs = dict(kwargs, cwd=repo)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(cs.subprocess, "run", spy)
    rc = cs.main()
    out = capsys.readouterr().out
    assert rc == 1
    assert out == "docs/x.md:1: " + REAL_IP + "\n"
    diff_cmd = next(a for a in argvs if "diff" in a and "--name-only" not in a)
    names_cmd = next(a for a in argvs if "--name-only" in a)
    assert "core.quotePath=false" in diff_cmd
    assert "diff.noprefix=false" in diff_cmd
    assert "diff.mnemonicPrefix=false" in diff_cmd
    assert "core.quotePath=false" in names_cmd


def test_cli_reads_cr_line_endings_end_to_end(repo: Path):
    # Git prints the added line with the raw CR byte still in it; a
    # universal-newline text decode would turn that CR into LF, drop the
    # added line's leading "+" and lose the finding. The gate reads git's
    # output as bytes, so the CR survives to the scanner.
    (repo / "docs").mkdir()
    ip = "192.168." + "42.7"
    (repo / "docs" / "cr.md").write_bytes(b"clean\rserver " + ip.encode() + b"\n")
    _git(repo, "add", "docs/cr.md")
    proc = _run_gate(repo)
    assert proc.returncode == 1
    assert proc.stdout == "docs/cr.md:1: " + ip + "\n"


def test_cli_reads_cr_only_file_end_to_end(repo: Path):
    # A file whose lines are separated by CR only, with no LF at all: the
    # whole added line is one physical line containing a raw CR, followed
    # by the "\ No newline at end of file" marker.
    (repo / "docs").mkdir()
    ip = "192.168." + "42.7"
    (repo / "docs" / "cr2.md").write_bytes(b"clean\rserver " + ip.encode())
    _git(repo, "add", "docs/cr2.md")
    proc = _run_gate(repo)
    assert proc.returncode == 1
    assert proc.stdout == "docs/cr2.md:1: " + ip + "\n"


def test_cli_from_subdirectory_with_diff_relative_reports_outside_file(
    repo: Path,
):
    # diff.relative=true restricts git's patch to the current directory, so
    # a run from a subdirectory would silently skip staged files outside it
    # (fail-open, PR #145 finding). The gate pins diff.relative=false, so
    # the caller's cwd cannot hide a finding.
    _git(repo, "config", "diff.relative", "true")
    (repo / "sub").mkdir()
    (repo / "root.md").write_text("server is " + REAL_IP + "\n")
    (repo / "sub" / "a.md").write_text("clean\n")
    _git(repo, "add", "root.md", "sub/a.md")
    proc = _run_gate(repo / "sub")
    assert proc.returncode == 1
    assert proc.stdout == "root.md:1: " + REAL_IP + "\n"


def test_cli_from_subdirectory_with_diff_relative_clean_exits_zero(
    repo: Path,
):
    _git(repo, "config", "diff.relative", "true")
    (repo / "sub").mkdir()
    (repo / "root.md").write_text("server is 127.0.0.1\n")
    (repo / "sub" / "a.md").write_text("clean\n")
    _git(repo, "add", "root.md", "sub/a.md")
    proc = _run_gate(repo / "sub")
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_cli_outside_a_repository_exits_two(tmp_path: Path):
    (tmp_path / "loose.md").write_text("nothing to stage\n")
    proc = _run_gate(tmp_path)
    assert proc.returncode == 2
    assert "check_sanitised" in proc.stderr
