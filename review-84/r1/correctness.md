{
  "role": "correctness_reviewer",
  "findings": [
    {
      "id": "CR1",
      "category": "input_output",
      "issue": "The MCP uploads_adopt handler treats any truthy `apply` value as apply, and the MCP SDK does not validate arguments against inputSchema (mcp_server.py:477-479), so a client sending {\"apply\": \"false\"} (or 1, or \"no\") writes the manifest even though the caller asked for a dry run.",
      "expected": "Only the boolean true applies; a non-boolean apply must be rejected (or strictly parsed) and leave the manifest untouched, matching the tool's documented 'dry run by default' contract.",
      "actual": "Probe: GuaipecaMCPServer._handle_tool_call({'name': 'uploads_adopt', 'arguments': {'corpus': 'uploads', 'source': 'all', 'apply': 'false'}}) returned a successful result and wrote corpus/uploaded.json with the adopted entry.",
      "location": "src/guaipeca/mcp_server.py:798-804 (handler), src/guaipeca/uploads.py:897 (`if apply and candidates`); the schema promises type boolean at src/guaipeca/mcp_server.py:465-470",
      "severity": "P1",
      "suggestion": "Validate the argument the way top_k/corpora are validated: reject anything that is not a bool before calling adopt_uploads (and optionally enforce isinstance(apply, bool) in the shared core so every caller is protected). Add a handler test that apply='false' does not write."
    },
    {
      "id": "CR2",
      "category": "intent",
      "issue": "uploads-adopt --from-index adopts nothing for a corpus configured with a relative path, which is a supported config form (CorpusConfig.path only expands ~, and guaipeca.service.template sets a WorkingDirectory so relative paths are usable). The indexer records keys exactly as os.path.join(root, filename) from corpus.path, so they are relative in that deployment, and adopt_uploads skips every key as skipped_non_absolute.",
      "expected": "Entries the indexer recorded for this corpus should be adoptable when corpus.path is relative, or the command should fail with an actionable message, because --from-index is the 'honest' primary source the issue relies on.",
      "actual": "Probe with corpus.path='docs' and file_hashes.json key 'docs/a.md': result was would_adopt=[], adopted=[], skipped_non_absolute=['docs/a.md'], and no manifest was written; the deadlock the issue describes remains (only --all works). The behavior is codified by tests/test_uploads_adopt.py:242-253.",
      "location": "src/guaipeca/uploads.py:820-826; key construction src/guaipeca/index.py:836-866; test tests/test_uploads_adopt.py:242-253",
      "severity": "P2",
      "suggestion": "Resolve/compare relative keys against the configured corpus path (for flat entries the key is textually corpus.path/name, independent of CWD, or normalize corpus.path to absolute at config load). If refusal is kept, make the reported message tell the operator to make corpus.path absolute and reindex; 'Index key is not absolute' is not actionable."
    },
    {
      "id": "CR3",
      "category": "logic",
      "issue": "For --from-index the extension allowlist is checked against the resolved target (resolved.suffix) instead of the corpus entry name (key_path.name). When the last component is a symlink this disagrees with save_upload, delete_upload and _iter_manageable_documents, which all validate the addressed basename.",
      "expected": "The extension check uses the basename the API will address, so every adopted file is one the API can actually delete/overwrite (the whole point of adoption).",
      "actual": "Probe: corpus/note.csv -> a.md (entry .csv disallowed, target .md allowed) was adopted as note.csv; delete_upload then refused with \"Extension '.csv' not allowed\", so the deadlock is not fixed and an unusable manifest entry was created. Reverse case: link.md -> target.bin is put in skipped_extension and stays an orphan although its entry extension .md is allowed; --all adopts the same file.",
      "location": "src/guaipeca/uploads.py:838-845",
      "severity": "P2",
      "suggestion": "Check key_path.suffix.lower() (or Path(name).suffix) against config.upload.allowed_extensions and keep `resolved` only for containment/is_file/hash. Add a symlinked-entry test for both directions."
    },
    {
      "id": "CR4",
      "category": "documentation",
      "issue": "Documentation is not fully aligned with the new behavior. The uploads.py module docstring still enumerates only the pre-adoption operations, and still says the manifest tracks every file the server uploads and that the API 'can never clobber or remove documents that predate it' - adoption explicitly grants that authority. _load_index_hashes says a corrupt index makes 'adoption refuse', but --all proceeds (only --from-index refuses). README.md:407 says nested files are 'reported and skipped', but --all silently ignores nested files (only --from-index reports skipped_nested). docs/ARCHITECTURE.md:241 still says 'Ten tools are exposed'.",
      "expected": "Documentation enumerations and invariants describe adoption as a source of manifest entries and match what --all actually does.",
      "actual": "Stale or inaccurate statements at src/guaipeca/uploads.py:4-13 and 722-728, README.md:407, and docs/ARCHITECTURE.md:241.",
      "location": "src/guaipeca/uploads.py:4-13, 722-728; README.md:407; docs/ARCHITECTURE.md:241",
      "severity": "P2",
      "suggestion": "Update the module docstring to list uploads-adopt and to say the manifest tracks server-managed files (uploaded or adopted); qualify the corrupt-index sentence for --all; state that --all is flat-only and does not enumerate nested files; update the ARCHITECTURE tool table/count."
    },
    {
      "id": "CR5",
      "category": "tests",
      "issue": "The new MCP adapter and the --all dry-run path are untested. tests/test_uploads_adopt.py exercises the shared core only; nothing calls _handle_tool_call('uploads_adopt') or checks the CLI --from-index/--all mapping, which is why CR1 passes the suite. There is also no test that --all without apply writes nothing, and no symlinked-entry test covering CR3.",
      "expected": "Tests cover the adapters and both sources' dry-run/no-write behavior, including malformed argument types.",
      "actual": "Coverage is core-only for the new tool. The required acceptance tests (index dry run, delete/upload-over after adoption, --all unindexed, drift, outside path) are present and pass.",
      "location": "tests/test_uploads_adopt.py; tests/test_cli_mcp_parity.py:61-72",
      "severity": "P2",
      "suggestion": "Add: a core test that --all apply=False leaves no manifest/lock; an MCP handler test that apply='false' is rejected and source is forwarded; a CLI parse test that --all maps to source='all' and the source group is required; a symlinked-entry extension test."
    }
  ],
  "verified": [
    {
      "feature": "Dry run reports but writes nothing; apply writes only manifest bookkeeping (uploaded.json plus the empty lock file) and never document content; uploads-status then reports zero orphans",
      "location": "src/guaipeca/uploads.py:887-951; tests/test_uploads_adopt.py:69-98; reproduced end-to-end with the CLI (dry run left the corpus untouched, --apply wrote a.md, uploads-status returned orphan_files: [])"
    },
    {
      "feature": "A drifted file (index hash != disk hash) is reported in skipped_drifted and not adopted",
      "location": "src/guaipeca/uploads.py:849-858; tests/test_uploads_adopt.py:147-158"
    },
    {
      "feature": "Existing manifest entries are never overwritten; reported as skipped_existing",
      "location": "src/guaipeca/uploads.py:887-892, 900-904; tests/test_uploads_adopt.py:160-175"
    },
    {
      "feature": "Skip rules match manifest_status: dotfiles, .guaipeca*, *.tmp, uploaded.json, and disallowed extensions",
      "location": "src/guaipeca/uploads.py:120-131, 218-241; tests/test_uploads_adopt.py:177-211"
    },
    {
      "feature": "Containment: nested/outside index keys and escaping symlinks are refused; --all and the orphan scan share one predicate, so status and adoption agree on addressable files",
      "location": "src/guaipeca/uploads.py:200-241, 832-837, 906-908; tests/test_uploads_adopt.py:213-240, 280-293; probe"
    },
    {
      "feature": "Hash premise holds: Searcher._file_hash and uploads._sha256_file are the same chunked sha256 over source bytes, and file_hashes.json lives at config.data_dir/corpora/<corpus>/file_hashes.json",
      "location": "src/guaipeca/index.py:201-207, 160-164; src/guaipeca/uploads.py:191-197, 730; src/guaipeca/config.py:574-576"
    },
    {
      "feature": "After --from-index --apply an adopted file can be deleted and uploaded over without upload.replace",
      "location": "src/guaipeca/uploads.py:364-387, 522-555; tests/test_uploads_adopt.py:100-131"
    },
    {
      "feature": "Adoption changes no content and does not reindex (matches the resolved open question); an adopted-but-unindexed file is reported under unindexed",
      "location": "src/guaipeca/uploads.py:860-885; tests/test_uploads_adopt.py:133-145"
    },
    {
      "feature": "CLI/MCP parity: uploads_adopt is in MCP_TOOL_TO_CLI, the CLI subparser is registered with a required mutually-exclusive source group, and the MCP tool schema/golden fixture/count tests are updated; argparse rejects no-source and both-source with exit 2",
      "location": "src/guaipeca/cli.py:107-110, 949-980; src/guaipeca/mcp_server.py:439-471, 798-804; tests/fixtures/tools_list_golden.json"
    },
    {
      "feature": "Full suite passes with this worktree's src first on sys.path: 806 passed, 5 skipped (matches the supplied run). Note: the available venv's editable install points at /tmp/opencode/guaipeca-59; without PYTHONPATH its stdio e2e test sees the old 12-tool registry, an environment artifact rather than a defect in this diff.",
      "location": "command: PYTHONPATH=/tmp/opencode/guaipeca-84b/src /tmp/opencode/gp59-rebase-venv/bin/python -m pytest -q -p no:cacheprovider"
    }
  ],
  "coverage": {
    "requirements_verified": "9/9 acceptance criteria checked; 2 have edge-case gaps (relative corpus path: CR2; symlinked entry extension: CR3)",
    "tests_adequate": false,
    "documentation_aligned": false
  },
  "summary": "The core adoption logic satisfies the deadlock, drift, skip, and status criteria, but the MCP adapter can be made to write from a truthy non-boolean apply, and two edge cases (relative corpus paths and symlinked entry names) leave --from-index partially broken; adapter tests and docs lag the behavior.",
  "confidence": "high"
}
