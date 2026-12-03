"""Tests for the sanitisation gate (tools/check_sanitised.py, issue #126).

Real-looking values are built at runtime (e.g. ".".join([...]) and
"/home/" + name) so this test file does not trip the gate when staged.
Allowed literals are written as-is; they are what the allowlist is for.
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

# Real-looking values, assembled at runtime so this file stays gate-clean.
REAL_IP = ".".join(["192", "168", "42", "7"])  # noqa: FLY002
VERSION_QUAD = ".".join(["1", "2", "3", "4"])  # noqa: FLY002
REAL_HOME = "/home/" + ("lu" + "is")
REAL_TSNET = ("gan" + "dalf") + "." + ("my" + "-net") + ".ts.net"


def _findings(line: str) -> list[str]:
    return cs.scan_line(line)


# --------------------------------------------------------------------------
# 1. allowlisted literals never report
# --------------------------------------------------------------------------

def test_allowlisted_ips_and_placeholders_are_clean():
    line = "0.0.0.0 0.0.0.0/0 255.255.255.255 127.0.0.0/8 10.0.0.0/8 192.168.x 100.x.y.z"
    assert _findings(line) == []


def test_allowlisted_home_and_users_names_are_clean():
    assert _findings("bind to 127.0.0.1, store in /home/example/x") == []
    assert _findings("copy to /Users/Shared/x") == []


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
    other = ".".join(["100", "64", "11", "9"])  # noqa: FLY002
    line = "from " + REAL_IP + " to " + other
    assert _findings(line) == [REAL_IP, other]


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


def test_longer_dotted_string_is_not_a_quad():
    # A five-part dotted version is not an IPv4 address; the boundary check
    # must not report its four-part prefix.
    assert _findings("build " + VERSION_QUAD + ".5") == []


def test_bare_hostname_line_is_not_detected():
    # Documented limitation: only *.ts.net names are candidates, so a bare
    # hostname passes the gate and needs manual review.
    assert _findings("connect to gandalf over the tailnet") == []


# --------------------------------------------------------------------------
# 5. version-like dotted quads are flagged; sanitize-ignore is the escape
# --------------------------------------------------------------------------

def test_version_like_quad_reports():
    assert _findings("version " + VERSION_QUAD + " of the tool") == [VERSION_QUAD]


def test_sanitize_ignore_skips_the_line():
    plain = "version " + VERSION_QUAD + " of the tool"
    assert _findings(plain) == [VERSION_QUAD]
    assert _findings(plain + "  # sanitize-ignore") == []


# --------------------------------------------------------------------------
# 6. diff parser: headers, line numbers, paths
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
        "@@ -2 +2 @@\n"
        "-old two\n"
        "+line two has " + REAL_IP + "\n"
    )
    findings = cs.scan_diff(diff)
    assert findings == [
        ("docs/x.md", 1, REAL_IP),
        ("docs/x.md", 2, REAL_IP),
        ("docs/x.md", 2, REAL_IP),
    ]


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


def test_private_value_in_a_new_path_reports():
    diff = (
        "diff --git a/docs/" + REAL_IP + ".md b/docs/" + REAL_IP + ".md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/docs/" + REAL_IP + ".md\n"
        "@@ -0,0 +1 @@\n"
        "+clean content\n"
    )
    assert cs.scan_diff(diff) == [("docs/" + REAL_IP + ".md", 0, REAL_IP)]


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
# 7. CLI end-to-end in a temporary repository
# --------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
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
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_sanitised.py")],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert proc.stdout == "docs/x.md:1: " + REAL_IP + "\n"


def test_cli_clean_repo_exits_zero(repo: Path):
    (repo / "docs").mkdir()
    (repo / "docs" / "x.md").write_text("server is 127.0.0.1\n")
    _git(repo, "add", "docs/x.md")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_sanitised.py")],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_cli_ignores_unstaged_values(repo: Path):
    (repo / "docs").mkdir()
    clean = (repo / "docs" / "x.md")
    clean.write_text("clean first\n")
    _git(repo, "add", "docs/x.md")
    clean.write_text("clean first\nnow " + REAL_IP + "\n")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_sanitised.py")],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
