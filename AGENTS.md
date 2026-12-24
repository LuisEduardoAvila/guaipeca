# AGENTS.md

Instructions for AI agents working in this repository.

## Sanitize private information before committing documents or architecture notes

`docs/` is **tracked and public**. Design notes and architecture documents in this
repository are written during real deployments, so drafts naturally contain the
author's own infrastructure. None of that may reach a commit.

**Remove or generalize, in any tracked file (not only `docs/`):**

- Real IP addresses of home/lab machines (LAN `192.168.x`, tailnet `100.x`, public).
  Write `100.x.y.z`, `192.168.x`, or a named placeholder instead.
- Real hostnames, machine names, and tailnet DNS names. Use
  `host.tailnet-name.ts.net` and `host`/`second machine` rather than the actual
  identifiers.
- Peer counts, ACL snippets naming real devices, and topology sentences such as
  "machine A and machine B are already communicating over Tailscale".
- Personal filesystem paths (`/home/<name>/...`), usernames, and service file paths.
- Tokens, keys, session identifiers, and anything copied out of a credential store.

**Keep, they are not private:** RFC1918 and CGNAT ranges discussed as classes
(`192.168.0.0/16`, `100.64.0.0/10`), loopback (`127.0.0.1`), example ports, and
generic placeholders.

**Why this is a rule and not a preference:** the previous `.gitignore` entry for
`docs/` existed to stop exactly this leak. It is now removed because `docs/` is
meant to be public, so the sanitisation step is the control that replaced it.
Sanitise before staging, not after review — a commit is already public once pushed.

**Check before committing:**

```bash
python3 tools/check_sanitised.py
```

It reads added lines only from `git diff --cached`, so a sanitising commit
does not fail on the lines it removes. **Stage the change first:**
`git commit -a` or `git commit <path>` can publish content the gate never
saw. Each match is checked against the allowlist
individually, so a real value on the same line as a placeholder is
still reported, and it skips the wildcard, broadcast and default-route forms
(`0.0.0.0`, `255.255.255.255`, `0.0.0.0/0`), the class ranges listed under
"Keep", loopback (`127.0.0.0/8`), and the placeholders. Changed filenames are
scanned too and reported at line 0. It prints one `path:line: match` per
finding and exits 0 when clean, 1 when it found something, and 2 when git
cannot read the index. Bare hostnames, IPv6 literals, and quads followed
immediately by a word character or underscore (`192.0.2.7_host`,
`198.51.100.9_gw`, `203.0.113.5x`, a filename such as `192.0.2.7_backup.md`)
are NOT detected and need manual review — the rule above still forbids them.
A version that looks like a dotted quad is flagged and may carry a trailing
`# sanitize-ignore` comment on its line (`// sanitize-ignore` and
`<!-- sanitize-ignore ... -->` work too); the bare word is not an escape.
The escape suppresses only that non-private, version-like quad — never a
private-range IPv4 (10/8, 172.16/12, 192.168/16, 100.64/10), a `/home/<name>`
or `/Users/<name>` path, or a `*.ts.net` name, which are reported regardless.
The gate is advisory: no pre-commit hook runs it and CI
does not run it. If it reports a match, fix the document rather than the check.

## Scope

- Work only inside the repository. Do not add agent state directories
  (`.openclaw/`, `.claude/`, `.codex/`) to the tree; they are ignored.
- Commit locally and let the operator push unless the task explicitly says otherwise.
- Do not modify `docs/` policy, `.gitignore` visibility rules, or this file as part of
  a feature task; raise it instead.

## User-test procedures live in `docs/user-tests/` and `tests/user/`

The procedure specs are under [`docs/user-tests/`](docs/user-tests/README.md)
(P1–P7). Their executable form is [`tests/user/`](tests/user/), run through
`tests/user/run.sh` against the disposable build in `Dockerfile.usertest`:

```bash
./tests/user/run.sh P1     # fresh install -> index -> search
./tests/user/run.sh P3     # serve over HTTP, real MCP handshake + auth
./tests/user/run.sh P8     # upload -> search -> delete over MCP HTTP
./tests/user/run.sh P9     # `guaipeca ui` refuses a public bind with no token
```

Read the procedure before changing a script: the Markdown is the contract, the
script implements it. If an assertion cannot be met, that is a finding — add it
to [`docs/user-tests/FINDINGS.md`](docs/user-tests/FINDINGS.md) and file an
issue; do not weaken the assertion to get green.

**A defect found by these procedures is fixed through the close-issue workflow,
not inline.** Analysis stops at the issue and the reproduction; patching `src/`
during a test-authoring or coverage task is out of scope even when the fix looks
obvious. The same applies to `tests/`-level regression tests: the fix PR adds
them, not the analysis session.
