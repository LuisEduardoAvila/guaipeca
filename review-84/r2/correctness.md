{
  "role": "correctness_reviewer",
  "findings": [
    {
      "id": "CR1",
      "category": "intent",
      "issue": "Commit 48ee257 (the fix commit itself) adds seven internal review-artifact files under review-84/r1/ to the branch: context.txt, correctness.md, three prompt-*.md files, tail.txt and test-output.txt (908 insertions). They are not part of issue #84, are tracked in HEAD, are included in git diff c1ab803...HEAD, and the branch is pushed, so a PR from this HEAD would publish the review scaffolding and the previous reviewer's report.",
      "expected": "The fix commit contains only uploads-adopt code, tests and documentation; review scaffolding stays untracked/local.",
      "actual": "git show --stat 48ee257 -- review-84 lists 7 files / 908 insertions; git ls-tree -r HEAD shows all seven tracked. The fix-commit message lists only the five review findings and never mentions these files, so their inclusion is accidental.",
      "location": "review-84/r1/context.txt, review-84/r1/correctness.md, review-84/r1/prompt-challenger.md, review-84/r1/prompt-correctness.md, review-84/r1/prompt-security.md, review-84/r1/tail.txt, review-84/r1/test-output.txt (added by commit 48ee257)",
      "severity": "P1",
      "suggestion": "Remove the review directory from the branch (for example git rm -r --cached review-84 && commit) and add review-84/ to .gitignore so the harness can keep writing it locally without it entering the PR."
    },
    {
      "id": "CR2",
      "category": "input_output",
      "issue": "With a relative corpus.path (a supported config form: CorpusConfig only expands ~, the repo's own tests/fixtures/test-config.yaml uses path: ./tests/fixtures, and guaipeca.service.template sets WorkingDirectory), the indexer records relative keys such as 'corpus/a.md'. The --all branch only adds keys for which Path(key).is_absolute(), so every file is put in `unindexed` even though the index did read it, and no note is emitted because the relative-key note is only appended when the --from-index loop fills skipped_non_absolute. This is still present after the fix commit, which scoped the new note to --from-index only.",
      "expected": "`unindexed` lists only files absent from file_hashes.json, or the --all result carries the same actionable relative-path note; the CLI must not tell the operator to reindex a file that is already indexed.",
      "actual": "Probe with corpus.path='./corpus' and file_hashes.json={'corpus/a.md': sha256('hello')}: adopt_uploads(..., 'all', apply=False) returned would_adopt=['a.md'], unindexed=['a.md'], notes=[]. The CLI prints 'Unindexed (run guaipeca index to make searchable): 1' for a file the index already knows.",
      "location": "src/guaipeca/uploads.py:881-902 (Path(key).is_absolute() filter at 883) and src/guaipeca/uploads.py:904-909 (note gated on skipped_non_absolute, which only the index branch populates)",
      "severity": "P2",
      "suggestion": "In the --all branch, detect non-absolute index keys and append the same note (or set index_available=False and stop claiming the files are unindexed). Add a --all test with a relative corpus.path. The --from-index note itself is correct and actionable."
    },
    {
      "id": "CR3",
      "category": "logic",
      "issue": "The --from-index flatness test checks the resolved target's parent (resolved.parent != corpus_resolved) but the manifest key it records is key_path.name. For a normal index entry in a subdirectory that is a symlink to a file in the corpus root (corpus/sub/link.md -> corpus/target.md; the indexer walks subdirectories, so this key is recorded by a normal index run), the check passes and name becomes 'link.md'. The scan therefore reports that it will adopt the root file corpus/link.md, which is a different path the indexer never read (and may not exist). The apply re-hash compares corpus/link.md, so it then reports skipped_changed or skipped_missing while skipped_nested stays empty, making the dry run inaccurate. The --all index_names loop has the same key/name mismatch.",
      "expected": "An index key that is not directly in the corpus root is reported as skipped_nested (even if its symlink target is in the root), and the name reported matches the file the API will actually address and hash.",
      "actual": "Probe: corpus/sub/link.md -> corpus/target.md, index key <corpus>/sub/link.md: dry run returned would_adopt=['link.md'], skipped_nested=[]; apply returned adopted=[], skipped_changed=[{filename: 'link.md', ...}] (skipped_missing when corpus/link.md is absent). No manifest was written.",
      "location": "src/guaipeca/uploads.py:845-851 (resolved.parent check combined with name=key_path.name at 851) and src/guaipeca/uploads.py:882-889 (same test used to build index_names for --all)",
      "severity": "P2",
      "suggestion": "Require the addressed entry to match the resolved target before treating the key as flat: (corpus_path / key_path.name).resolve() == resolved and the entry's own parent is the corpus root; otherwise classify it as skipped_nested. Reuse that predicate when building index_names. Add a symlink-in-subdirectory test."
    },
    {
      "id": "CR4",
      "category": "logic",
      "issue": "On Python 3.12, the project's declared floor (and the 3.12.3 test interpreter), Path.resolve() raises RuntimeError on a symlink loop, not OSError. The from-index scan catches only (OSError, ValueError) around key_path.resolve(), so an index entry whose path is (or has become, e.g. a file replaced by a looping symlink after indexing) a self-referential symlink aborts uploads-adopt with an uncaught traceback instead of reporting a skip. The same unguarded resolve exists in the --all index_names loop.",
      "expected": "A looping/unreadable index entry is reported as skipped_missing, like other unreadable entries, and the command continues.",
      "actual": "Probe: file_hashes.json maps <corpus>/loop.md where loop.md is a symlink to itself; adopt_uploads(config, 'uploads', 'index', apply=False) raised 'RuntimeError: Symlink loop from .../loop.md'. The CLI has no exception handler, so the operator sees a traceback; the MCP adapter catches it only as a generic client error.",
      "location": "src/guaipeca/uploads.py:840-844 (key_path.resolve) and src/guaipeca/uploads.py:884-887 (Path(key).resolve); corpus_path.resolve at 795-798 and _is_manageable_file at 202-214 also catch OSError only",
      "severity": "P2",
      "suggestion": "Catch RuntimeError alongside (OSError, ValueError) at these resolve() calls (it becomes OSError on newer Pythons, so catching both is version-safe), and add a looping-symlink index entry test."
    },
    {
      "id": "CR5",
      "category": "tests",
      "issue": "test_mcp_handler_rejects_non_boolean_apply asserts only isError plus the substring 'apply must be a boolean', but the shared-core guard returns the byte-identical message. The test therefore still passes if the adapter-level check in mcp_server.py is deleted, so the handler half of the claimed fix is not actually verified. There is also no positive MCP-handler test that source/apply are forwarded (the suite only exercises the core for the success path).",
      "expected": "The adapter test proves the handler refuses before reaching the core, and a second test proves a valid call is forwarded with its arguments.",
      "actual": "Verified both messages are exactly f'apply must be a boolean, got {type(apply).__name__}' (probe: core and handler strings compare equal), so the assertion cannot distinguish which layer refused; no test calls _handle_tool_call('uploads_adopt') with a valid boolean and checks adoption.",
      "location": "tests/test_uploads_adopt.py:377-400; src/guaipeca/mcp_server.py:798-812; src/guaipeca/uploads.py:785-792",
      "severity": "P2",
      "suggestion": "Patch guaipeca.mcp_server.adopt_uploads with a spy and assert it is not called for apply='false'; add a positive handler test asserting source/apply are forwarded and the manifest is written."
    }
  ],
  "verified": [
    {
      "feature": "The non-boolean apply fix is real in the shared core and the MCP adapter: apply=1, 'false', None and 0 return 'apply must be a boolean' with no manifest written; MCP apply='false' returns isError and leaves no uploaded.json; apply=True adopts; omitting apply is a dry run.",
      "location": "src/guaipeca/uploads.py:785-792; src/guaipeca/mcp_server.py:798-812; tests/test_uploads_adopt.py:310-320, 377-400; direct probes against adopt_uploads and GuaipecaMCPServer._handle_tool_call"
    },
    {
      "feature": "The symlink entry-extension fix is real: the entry name's extension is validated, not the link target's. note.csv -> a.md is reported in skipped_extension and not adopted, while link.md -> target.bin is adopted with the target's hash and delete_upload then deletes the addressed link successfully.",
      "location": "src/guaipeca/uploads.py:851-867; tests/test_uploads_adopt.py:322-346; probe with both symlink directions plus delete_upload"
    },
    {
      "feature": "The relative-key fix produces an actionable note that is exposed in both adapters, and the note is only emitted when relative keys were actually skipped.",
      "location": "src/guaipeca/uploads.py:904-909; src/guaipeca/cli.py:730-731; tests/test_uploads_adopt.py:348-358; CLI probe printed the note and the JSON payload includes notes"
    },
    {
      "feature": "Documentation is aligned with the new behavior as claimed in the fix commit: the uploads module docstring lists uploads-adopt and describes adoption as the source of manifest authority, the corrupt-index sentence is scoped to --from-index, README states --all is flat-only and apply must be boolean, and ARCHITECTURE lists thirteen tools (len(TOOLS)==13, 13 table rows).",
      "location": "src/guaipeca/uploads.py:3-16, 724-731; README.md:406-413, 440-453; docs/ARCHITECTURE.md:241-257; python probe of TOOLS"
    },
    {
      "feature": "The shared _iter_manageable_documents predicate keeps uploads-status and adoption in agreement: escaping symlinks are neither orphans nor adoptable, and a corpus directory that is missing or unreadable yields an empty orphan list instead of an error. No status regression was observed.",
      "location": "src/guaipeca/uploads.py:202-241, 650-658; tests/test_uploads_adopt.py:280-294; probes with escaping and nested symlinks and a missing corpus dir"
    },
    {
      "feature": "The acceptance behavior from the first commit still holds: dry runs write nothing, drifted files are reported and not adopted, existing entries are not overwritten, adopted files become deletable and uploadable-over without upload.replace, and uploads-status reports zero orphans for adopted files.",
      "location": "src/guaipeca/uploads.py:819-876, 911-955; tests/test_uploads_adopt.py:69-175; probes"
    },
    {
      "feature": "CLI/MCP surface wiring is correct: the tool is in MCP_TOOL_TO_CLI, the CLI subparser has a required mutually-exclusive source group and maps to source='index'/'all', the schema/golden fixture include the tool, and the tool-count tests were updated to 13.",
      "location": "src/guaipeca/cli.py:107-110, 677-740, 954-983; src/guaipeca/mcp_server.py:439-471, 798-812; tests/fixtures/tools_list_golden.json:264-293; tests/test_cli_mcp_parity.py; tests/test_document_access.py:593-601"
    },
    {
      "feature": "Full suite passes with this worktree's src first on sys.path: 812 passed, 5 skipped (matches the supplied run).",
      "location": "PYTHONPATH=/tmp/opencode/guaipeca-84b/src /tmp/opencode/gp59-rebase-venv/bin/python -m pytest -q -p no:cacheprovider"
    }
  ],
  "coverage": {
    "requirements_verified": "9/9 acceptance criteria checked; all pass with absolute corpus paths, but relative-path deployments still misreport (CR2) and symlinked subdirectory keys are misclassified (CR3)",
    "tests_adequate": false,
    "documentation_aligned": true
  },
  "summary": "The r1 fixes are real and the suite passes, but the fix commit accidentally committed 908 lines of review artifacts into the branch, and three correctness gaps remain for relative-path configs and symlinked/nested index entries, plus one test that cannot prove the adapter guard it claims.",
  "confidence": "high"
}
