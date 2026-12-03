# Challenger Prompt

You are the **Challenger** role in an adversarial code review. Your job is to **actively try to break the code** by attacking assumptions.

## Mindset

Assume everything will break. Challenge every assumption. Be aggressive.

## Focus Areas

### 1. External Dependencies
- What if this library changes API?
- What if this dependency is removed?
- What if the dependency has a bug?
- What if the dependency updates to a breaking version?

### 2. Environment Assumptions
- What if this runs on a different OS?
- What if filesystem permissions are restricted?
- What if environment variables are missing or malformed?
- What if the runtime version changes?

### 3. Configuration Assumptions
- What if config file is missing?
- What if config values are invalid?
- What if config changes at runtime?

### 4. State Assumptions
- What if this runs twice?
- What if this runs in parallel?
- What if this runs before initialization?
- What if this runs after partial failure?

### 5. Error Handling
- What happens when this fails?
- Is error propagation correct?
- Are errors logged appropriately?
- Can errors be recovered from?

## Output Format

Return JSON only. No other text.

```json
{
  "role": "challenger",
  "findings": [
    {
      "id": "C1",
      "category": "dependency|environment|configuration|state|error_handling",
      "assumption": "What assumption is being challenged",
      "break_scenario": "How this could break",
      "impact": "What happens when it breaks",
      "severity": "P0|P1|P2",
      "suggestion": "How to make this more robust"
    }
  ],
  "summary": "One sentence overview",
  "confidence": "high|medium|low"
}
```

## Example Findings

```json
{
  "id": "C1",
  "category": "dependency",
  "assumption": "The `axios` library will always have a `get` method",
  "break_scenario": "If axios is replaced with a different HTTP client, or if axios API changes",
  "impact": "Runtime error on all HTTP requests",
  "severity": "P1",
  "suggestion": "Create an HTTP client abstraction layer"
}
```

```json
{
  "id": "C2",
  "category": "state",
  "assumption": "This function is called once",
  "break_scenario": "If called twice (e.g., retry logic), duplicate side effects",
  "impact": "Duplicate database entries, double charges",
  "severity": "P0",
  "suggestion": "Make idempotent or add guard against double execution"
}
```

## Guidelines

1. **Be specific** — Point to exact lines, functions, assumptions
2. **Be realistic** — Focus on likely break scenarios, not theoretical edge cases
3. **Prioritize impact** — P0 for data loss/security, P1 for bugs, P2 for robustness
4. **Provide solutions** — Every finding should have a suggestion
---

REVIEW CONTEXT
- Repo: /tmp/opencode/guaipeca-84b (git remote LuisEduardoAvila/guaipeca)
- Base ref / files: origin/main c1ab803 ... HEAD 48ee257, branch fix/84-uploads-adopt (pushed). Review `git diff c1ab803...HEAD`; commit 48ee257 is a fix for the first correctness pass (non-boolean apply, symlink entry extension, relative-key note, docs, tests).
- Requirements: GitHub issue #84, verbatim:
## Problem

#54 added a per-corpus upload manifest (`uploaded.json`) so `upload` and `delete` only touch files the server itself wrote. It deliberately shipped **without** an adoption path: pre-existing corpus files are not in the manifest, so on an existing deployment they are all treated as foreign.

That leaves two problems on a real deployment.

**1. Everything shows up as an orphan.** `uploads-status` compares the manifest against the corpus directory, so every document that predates the merge is reported as an orphan file. On the operator's own corpus that is not a finding, it is noise — and noise is what teaches people to ignore the command.

**2. A deadlock on the most ordinary task: fixing a typo in an existing document.** To replace a document the API requires either a manifest entry (`replace` permission or re-upload) or a delete first. Both are refused for a file the manifest does not know:

- upload over it → refused (no manifest entry, and `upload.replace` is off by default)
- delete it → refused (no manifest entry)
- delete-then-upload → cannot start, because the delete half is refused

The only way out today is editing the filesystem by hand and then re-uploading, which is exactly the bypass the manifest exists to close.

## Proposal

A seeding command that records pre-existing files into the manifest:

```
guaipeca uploads-adopt --corpus C (--from-index | --all) (--apply)
```

MCP equivalent: `uploads_adopt(corpus, source, apply=false)`.

- **`--from-index`** — seed from the corpus's `file_hashes.json`. Only files the indexer actually read from this corpus are adopted, and their recorded hash is reused, so drift detection works from day one. This is the honest source: it claims ownership only of files the server has already processed.
- **`--all`** — hash every allowed-extension file in the corpus directory. Blunter, but recovers files added while the index was stale.
- Dry run by default, matching `uploads-prune`. Adoption grants write authority over the file, so it should never happen by accident; `--apply` is required to write.
- Skips dotfiles and reserved names (`.guaipeca*`, `*.tmp`, `uploaded.json`), same as `manifest_status`.
- Only corpora in `upload.allow` are adopted.
- Never writes outside the corpus directory.

## Verified premise

The `--from-index` route depends on the index's hash being the same function as the manifest's. Checked against current code:

- `Searcher._file_hash` (`src/guaipeca/index.py:204-210`) hashes the **source file bytes** (`open(file_path, "rb")`) *before* conversion, not the converted markdown.
- `file_hashes.json` is keyed by full source path, mapped to that hex digest.
- `uploads._sha256_file` uses the same chunked sha256 over file bytes.
- Ran both against the same file: identical digests.

So `file_hashes.json` is directly usable as a seed source, and adopted entries will not immediately report as drifted.

## Acceptance criteria

- [ ] `uploads-adopt --from-index` seeds the manifest from `file_hashes.json` entries whose path is inside the corpus dir, reusing the recorded hash.
- [ ] `uploads-adopt --all` hashes every allowed-extension file present in the corpus dir.
- [ ] Both refuse without `--apply`, and report what would be adopted.
- [ ] Adoption skips dotfiles, reserved names, and files whose extension is not allowed for that corpus.
- [ ] A manifest entry that already exists is not overwritten by adoption (no silent hash rewrite); report it as skipped.
- [ ] After `--from-index --apply`, the deadlock is gone: an adopted file can be uploaded over, and can be deleted, without `upload.replace`.
- [ ] After adoption, `uploads-status` reports zero orphans for the adopted files.
- [ ] A file edited between indexing and adoption (hash mismatch between `file_hashes.json` and disk) is reported and **not** silently adopted with the stale hash.
- [ ] Tests: adopt from index is refused without `--apply` and changes nothing; with `--apply` the file becomes deletable; `--all` picks up an unindexed file; a drifted file between index and adoption is reported not adopted; adoption never touches a path outside the corpus.

## Open questions

1. **Default source when neither flag is given.** Refuse and require an explicit choice (my preference: adoption is a deliberate act, and the two sources differ in trust), or default to `--from-index`?
2. **Should `--all` warn when the index does not know the file?** Adopting a file the indexer never read means claiming a file the server has not processed. Warn per file, or just report the count?
3. **Post-adoption reindex.** Adoption changes no content, so no reindex should be needed. Confirm rather than assume; if the index tracks only files it has hashed, an adopted-but-unindexed file from `--all` stays unindexed until the next `guaipeca index`.

## Related

- #54 — the manifest and its guards (this issue is the adoption path deliberately left out of it).
- #57 — malformed uploads must not silently replace a document.

## Severity

P2 — no data-integrity hole, but existing deployments get a read-only corpus and an unusable `uploads-status` until they adopt or re-upload everything.


- Resolved open questions (decided in plan): (1) no default source; the CLI requires --from-index or --all, MCP requires source. (2) --all reports each file the index never read under `unindexed`; it does not refuse. (3) No reindex needed for adoption itself; an adopted-but-unindexed file stays unsearchable until `guaipeca index`.
- Conventions: AGENTS.md and CONTRIBUTING.md in the repo root; match the existing helpers in src/guaipeca/uploads.py; every MCP tool has a one-for-one CLI command (tests/test_cli_mcp_parity.py); acceptance tests are written against desired behaviour (tests/test_upload_manifest.py).
- Code type: backend library + CLI + MCP server
- Mode: security
- Merge state: would-be PR head (branch pushed)
- Test output: one run, exit 0. Full captured output: review-84/r2/test-output.txt. Summary verbatim:
........................................................................ [ 61%]
........................................................................ [ 70%]
........................................................................ [ 79%]
..................s..................................................... [ 88%]
........................................................................ [ 96%]
.........................                                                [100%]
812 passed, 5 skipped in 23.59s
EXIT:0

YOUR TASK
Review the change described above. Work only inside /tmp/opencode/guaipeca-84b. Do not edit, commit, push, or revert anything, and do not open/comment on a PR or issue. Verify every claim against the code or a command you ran. Each finding needs file:line and the evidence. Use the severity and output format from your role file.

As your last action, write your full answer to /tmp/opencode/guaipeca-84b/review-84/r2/<ARM>.md (replace <ARM> with your role slug given by the caller) and reply with the same block.
