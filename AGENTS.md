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
cannot read the index. Bare hostnames and
IPv6 literals are NOT detected and need manual review — the rule above still
forbids them. A version that looks like a dotted quad is flagged and may carry
a trailing `# sanitize-ignore` comment on its line (`// sanitize-ignore` and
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
