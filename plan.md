# Plan — Issue #186: malformed YAML prints a traceback instead of an error

**Phase:** plan
**Worktree:** `/tmp/wt-186-premises` (branch `premises/issue-186`)
**Base commit:** `c86e222ddf9b00477da5b288fca1b2781d5bae45`
**Inputs:** `premises.md` (verified facts, treated as GIVEN), decision set from the coordinator.

`git rev-parse HEAD` at start and end of this phase: `c86e222…bae45` (unchanged; this phase wrote only `plan.md`).
`git status --porcelain`: worktree `?? plan.md`, `?? premises.md`; shared checkout `/home/vpsusr/.openclaw/workspace/repos/guaipeca` = `?? .close-issue/issue-183/` only. **No source file touched in either checkout.**

---

## 0. Verdict on the plan itself

**`planned`** — but the change is smaller than the task brief implies and the test surface is larger.

One guard, four lines of except-clauses, in one function. The work is not the fix; the work is the matrix that proves the fix landed on all 14 entry points and broke none of the 14 happy paths. The plan is shaped accordingly: **one small code task, four test tasks, one docs task.**

I checked each coordinator decision against the code. All three hold. One of them has a consequence the coordinator did not name, and I flag it in §1.4 as a required extra, not a re-litigation.

---

## 1. Component / interface note

### 1.1 Where the guard goes — exactly one place

`src/guaipeca/cli.py:208`, inside `def _load_config(explicit: str | None = None) -> GuaipecaConfig`.

The function's first two statements stay as they are:

```python
def _load_config(explicit: str | None = None) -> GuaipecaConfig:
    """Load config and print warnings."""
    path = _find_config(explicit)
    config = GuaipecaConfig.from_yaml(path)
```

The guard wraps **`GuaipecaConfig.from_yaml(path)` only**. Not `_find_config`, not the warning block below it.

Rationale, measured:
- `_find_config` already self-handles its two failures (`cli.py:190-197` explicit-path-not-found, `cli.py:203` no-config-found) by printing `Error: …` and `sys.exit(1)`. Wrapping it adds nothing and changes nothing.
- The warning/`_is_sample_config` block *must* stay outside the guard. `cmd_index` reads `config._sample_placeholders` and `config._is_sample_config` off the returned object and escalates to **exit 2** (`cli.py:331-341`). If that block moved inside a `try`, a failure there would be misreported as "could not load config". Verified in the probe below: sample config still exits 2 under a guarded `_load_config`.

### 1.2 Exception set it catches — two clauses, copied verbatim from `serve`

```python
    try:
        config = GuaipecaConfig.from_yaml(path)
    except ValueError as exc:
        # A type violation: the message is validate's own Error: line.
        print(f"Error: {exc}", file=sys.stderr)
        print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
        sys.exit(1)
    except (KeyError, yaml.YAMLError, TypeError, AttributeError) as exc:
        # A structurally broken file raises something other than ValueError.
        print(
            f"Error: could not load config: {config_cli.decode_detail(exc)}",
            file=sys.stderr,
        )
        print(_CONFIG_VALIDATE_HINT, file=sys.stderr)
        sys.exit(1)
```

This is `cli.py:563-579` (serve) and `cli.py:624-636` (ui) **character for character, minus the `args.config` vs `explicit` distinction**. Both clauses are required and must stay separate:
- `ValueError` is `from_yaml`'s *own* contract for type violations (`config.py:556`) and for `Empty config file` (`config.py:454`) and `Cannot read config file` (`config.py:54`). It renders as `Error: <message>`, no `could not load config:` prefix.
- `YAMLError` is **not** a subclass of `ValueError` (confirmed in premises by MRO). Folding it into the first clause silently fails to catch YAML. This is the single most likely way to "fix" this bug and not fix it.

`_CONFIG_VALIDATE_HINT` already exists at `cli.py:557` — reuse it, do not add a second copy of the string.

### 1.3 Can serve/ui's handler be shared? **Yes — and it must be, not merely can be.**

**Recommended:** share by *deletion*, not by extraction.

After the guard moves into `_load_config`, `cmd_serve`'s `try/except` (`cli.py:562-580`) and `cmd_ui`'s (`cli.py:623-637`) become **unreachable**. Evidence:

- Both wrap exactly one statement: `config = _load_config(args.config)`.
- After the change, `_load_config` never returns without either a valid config or a process exit. It cannot raise `ValueError`, `KeyError`, `YAMLError`, `TypeError` or `AttributeError` to its caller any more — those are precisely the five it now consumes.
- Therefore both callers' handlers can never fire.

Keeping them is *harmless* (dead code, correct if ever reached again) but leaves three copies of the same four lines and invites the next person to copy the wrong one. I recommend deleting both `try/except` blocks and reducing each to:

```python
def cmd_serve(args):
    """Start MCP server."""
    config = _load_config(args.config)
```

`_CONFIG_VALIDATE_HINT` remains used by `_load_config`, so it does not become dead. `yaml` remains imported in `cli.py` for the guard itself.

**Rejected: extracting a `_load_config_or_exit()` wrapper.** That is the same guard under a new name with two call sites instead of one — it does not remove the duplication, it relocates it, and it creates a second entry point that the next command could call *instead of* `_load_config`, silently reintroducing the bug for that command. One guarded function is strictly better than one guarded function plus one guarded wrapper.

**Caveat for the owner (flagged, not re-litigated):** deleting `serve`/`ui`'s blocks changes those two files' contents, which the decision said not to edit ("do NOT edit serve/ui"). I read that instruction as *"do not change serve/ui's output or its handling of the split shape"* — which deletion honours exactly, since output is identical. If the coordinator meant *"do not touch the serve/ui lines at all"*, then keep the blocks as inert dead code; **nothing else in this plan changes**. This is a one-line scope question, and §1.1–1.2 is unaffected either way. I have made deletion a **separate task (T2) that can be dropped without affecting T1, T3, T4, T5, T6.**

### 1.4 Consequence the coordinator did not name: six tests patch `_load_config` wholesale

This is not a decision to re-open — it is a defect this change would introduce into the existing suite if unaddressed. Measured by grep:

| File | Line | Patch |
|---|---|---|
| `tests/test_cli_json_output.py` | 150 | `lambda *a, **k: object()` — `cmd_search` |
| `tests/test_cli_json_output.py` | 202 | `lambda *a, **k: GuaipecaConfig()` — `cmd_status` |
| `tests/test_cli_search_output.py` | 23 | `lambda *a, **k: object()` — `cmd_search` |
| `tests/test_cors_cluster.py` | 94 | `lambda _p: config` — `cmd_serve` |
| `tests/test_host_validation.py` | 603 | `lambda _p: config` — `cmd_serve` |
| `tests/test_index_partial_failure.py` | 54 | `lambda _p: …from_yaml(str(cfg))` — `cmd_index` |
| `tests/test_status_output_parity.py` | 47 | `lambda path: GuaipecaConfig()` — `cmd_status` |

**These keep passing.** They replace `_load_config` entirely, so a guard *inside* it is never executed by them. Critically: **none of these patches exists to bypass a load failure** — every one stubs a config so the command body can run without a real file. So moving the guard inside `_load_config` does not weaken them and does not require editing them.

The reason this matters for the plan: it is the reason **T3 must not be written as a unit test that patches `_load_config`.** A unit test that stubs `_load_config` and asserts an error message would test nothing — it would assert on its own stub. Every new test in T3 **must** go through `subprocess` + `python -m guaipeca` so the real guard runs. This is the same harness style as `tests/test_config_cli.py:24-38` and `tests/test_config_validate_get.py`, and it is *load-bearing*, not stylistic.

### 1.5 Rejected options

| Option | Why rejected |
|---|---|
| Per-command `try/except` in the 13 `cmd_*` functions | 14 copies of four lines; the 15th command added forgets it. The issue text pushes this way; premises §"Design fork" already argued against. |
| Collapse both clauses into `Error: could not load config: …` | Would rewrite type-violation wording for 13 commands (`Error: embedding.dimensions must be a positive integer, got: '384'` → prefixed). Coordinator decision, correctly, says don't. Also loses `validate`'s own message text, which tests already pin (`test_serve_type_error_names_validate`). |
| Catch `Exception` broadly in `_load_config` | Would swallow real bugs (an `OSError` mid-write, a `NameError` in a constructor) and report "could not load config", which is a lie. The five-class set is the contract `decode_config` already uses (`config_cli.py:76`) — same set, same reasoning. |
| Fix in `GuaipecaConfig.from_yaml` instead | Would change the library's contract for `config_cli` (which needs the exception to build `ConfigDecodeError`) and for `config_editor.py:833`. Wrong layer: this is a CLI presentation bug, not a parse bug. |
| Change `from_yaml` to raise `ValueError` for YAML errors | Then one clause would suffice — but it re-types a `yaml.YAMLError` at the library boundary, and `config_cli.decode_detail` branches on `isinstance(exc, yaml.YAMLError)` to redact. Would break redaction. Rejected. |

---

## 2. Task graph

Five tasks plus one optional. Dependency order is strict for T1→T3, relaxed elsewhere as marked.

```
T0 (pre-flight, no code)  ──────────────────────────────┐
                                                        v
T1  guard in _load_config  ──┬──> T3  traceback matrix (14 cmds)
                             ├──> T4  token redaction
                             ├──> T5  happy-path smoke (14 cmds)
                             └──> T6  CHANGELOG
T2  delete dead serve/ui blocks  (optional, independent of T3–T6)
T7  qa negative control  (depends on T1 + T3)
```

### T0 — Pre-flight: confirm a test environment exists

**Why:** this phase could not run `pytest` — the sandbox has no `pytest` module, and `faiss`/`fastembed` are not installed (`ModuleNotFoundError`, measured). The repo's own test deps live in `pyproject.toml [dev]`. Every acceptance criterion below assumes `pytest` runs. If qa cannot run the suite, none of the tests are evidence.

**Acceptance criteria**
- `python -m pytest --version` succeeds in the environment qa will use.
- `python -c "import faiss, fastembed"` succeeds, **or** the owner explicitly accepts running the T5 smoke test in a dependency-light env with the reduced assertion stated in T5.
- Baseline recorded: `python -m pytest tests/ -q` green (or the pre-existing failure list captured verbatim) **before** T1 lands, so "nothing regressed" is a diff against a known state and not against an assumption.

**Verification:** paste the baseline summary line into the PR description.

---

### T1 — Guard `_load_config` (BLOCKS everything in code)

**Outcome:** every CLI path that loads config reports a config error as one `Error:` line instead of a traceback.

**Change:** `src/guaipeca/cli.py`, `_load_config` only — wrap the single `from_yaml` call in the two-clause handler of §1.2. Nothing else in the file.

**Acceptance criteria** (each testable, each verified by subprocess)
1. With a structururally broken YAML on `--config`, `status` prints, as its **first stderr line**, exactly `Error: could not load config: invalid YAML at line <L>, column <C>` and exits 1.
2. With the same file, `stderr` **contains no `Traceback (most recent call last)`**, and neither does stdout. *(This, not the exit code, is the criterion — see §3.)*
3. With a type violation (`embedding.dimensions: "384"`), `status` prints `Error: embedding.dimensions must be a positive integer, got: '384'` **without** the `could not load config:` prefix, and exits 1. This is the split shape preserved.
4. A second stderr line equals `Run 'guaipeca config validate' to check the configuration.` in both cases above.
5. **Sample-config refusal unchanged:** `--config config/guaipeca.yaml index` still exits **2**, not 1, and still prints `Error: refusing to index with the unmodified sample config`. *(Measured pre-change: exit 2. A guard that swallowed this would be a silent regression in a different feature, #183/#187.)*
6. **Missing file unchanged:** `--config /nonexistent.yaml status` prints `Error: config file not found: /nonexistent.yaml` and exits 1, one line, no hint line. *(Measured: `_find_config` handles it before `from_yaml`; the guard must not add a hint line here.)*
7. `yaml` import still used in `cli.py` (no `ruff --select F401` failure).

**Verification:** T3, T4, T5 all pass; `ruff check src/guaipeca/cli.py` clean.

**Notes for the implementer**
- Copy the two clauses from `cmd_serve`, do not retype them. The comment text ("A type violation…", "A structurally broken file raises something other than ValueError") is part of the contract — it is the note that stops the next person folding the clauses together.
- `config_cli` is already imported at `cli.py:39` (`from . import __version__, config_cli`). No new import.
- `_CONFIG_VALIDATE_HINT` is defined at `cli.py:557`, **below** `_load_config` (line 208). Python resolves it at call time, so this works — but only because `_load_config` is called from `main()` long after module import. Do not "fix" this by moving the constant without reason; if moved, keep the name.

---

### T2 — Delete the now-unreachable serve/ui handlers *(optional; droppable)*

**Outcome:** one guard, one place; no dead duplicate.

**Change:** `cmd_serve` loses `cli.py:562-580`; `cmd_ui` loses `cli.py:623-637`. Each becomes a bare `config = _load_config(args.config)`.

**Acceptance criteria**
- `test_serve_malformed_yaml_is_one_line_and_names_validate` (`tests/test_config_validate_get.py:549`) still passes unchanged — it asserts the exact two lines this guard produces.
- `test_serve_type_error_names_validate` and `test_serve_guard_error_names_validate` still pass unchanged.
- `tests/test_cors_cluster.py` and `tests/test_host_validation.py` still pass — they patch `_load_config` and call `cmd_serve`, so removal of the handler cannot affect them.
- `git diff` shows deletions only in `cmd_serve`/`cmd_ui` in `cli.py`.

**Verification:** `python -m pytest tests/test_config_validate_get.py tests/test_cors_cluster.py tests/test_host_validation.py tests/test_ui_cli.py -q`.

**If this task is dropped:** T1, T3, T4, T5, T6, T7 are unaffected. Say so in the PR rather than leaving two identical guards unexplained.

---

### T3 — Traceback matrix for all 14 entry points (THE core test)

**Outcome:** a table-driven test that fails on the bug and passes on the fix.

**Location:** new file `tests/test_config_load_errors.py`.

**Shape** (subprocess, per §1.4 — never patch `_load_config`):

```python
ENTRY_POINTS = [
    ("index",), ("search", "q"), ("status",),
    ("upload", "--corpus", "docs", "<file>"),
    ("delete", "--corpus", "docs", "a.md"),
    ("uploads-status", "--corpus", "docs"),
    ("uploads-prune", "--corpus", "docs"),
    ("uploads-adopt", "--corpus", "docs", "--from-index"),
    ("get-chunk", "abc"),
    ("get-document", "--corpus", "docs", "--path", "a.md"),
    ("list-documents",), ("list-folders",), ("get-toc", "--corpus", "docs"),
    ("--check-model",),
]

@pytest.mark.parametrize("argv", ENTRY_POINTS, ids=lambda a: a[0].lstrip("-"))
def test_malformed_yaml_is_one_line_no_traceback(argv, tmp_path):
    cfg = _write(tmp_path, "server:\n  allowed_origins: [MARKER-SECRET\n")
    r = _run_cli("--config", str(cfg), *argv)
    assert "Traceback" not in r.stderr      # THE assertion. Not returncode.
    assert "Traceback" not in r.stdout
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert lines[0].startswith("Error: could not load config: invalid YAML at line"), r.stderr
    assert lines[0] == "Error: could not load config: invalid YAML at line 3, column 1"
    assert lines[1] == "Run 'guaipeca config validate' to check the configuration."
    assert len(lines) == 2, r.stderr
    assert "MARKER-SECRET" not in r.stderr + r.stdout
    assert r.stdout == ""
```

**Acceptance criteria**
1. **14 parametrised cases**, one per row of §3's matrix. No `xfail`, no `skip`.
2. Every case asserts `"Traceback" not in stderr` **before** any exit-code assertion, so a future edit that relaxes the exit check cannot hide the traceback.
3. Every case asserts the exact one-line message and the exact line count (`len(lines) == 2`).
4. **Negative control proven**: with T1 reverted (or the `except (KeyError, yaml.YAMLError, …)` clause deleted), **all 14 cases fail** and they fail on the `"Traceback" not in r.stderr` assertion — not on `returncode`. Paste that failure output in the PR. (See T7.)
5. A guard against the obvious wrong fix: a case that deletes only the `except ValueError` clause and keeps the YAML one must **not** be required to pass — but if the implementer folds YAML into `ValueError`, cases must go red. Add a comment saying so; do not add a test that asserts on internal structure.

**Why the matrix and not five commands:** premises measured 14 tracebacks where the issue claims 5, and named three commands (`config validate`, `config get`, `serve`/`ui`) that are already correct. A test written to the issue's list would pass on the bug for the 9 unnamed commands. The matrix is the issue's real acceptance criterion; **the issue's own text is insufficient and must not be used as the test list.**

---

### T4 — Token redaction test (own task, own file section)

**Outcome:** pin that a secret on the offending YAML line never reaches the terminal.

**Why it is its own test and not a case in T3:** T3 proves *no traceback*. A fix that prints `Error: could not load config: {exc}` with `str(exc)` instead of `decode_detail(exc)` produces **no traceback and a clean single line** — it passes every T3 assertion — while leaking the token. Measured: raw `str(exc)` on a config whose offending line is `auth_token: "sk-sekrit-abc123" "unterminated` contains the token (the parser quotes the source line and adds a caret). `decode_detail` returns only `invalid YAML at line 15, column 1`.

```python
def test_malformed_yaml_does_not_echo_a_token_on_the_offending_line(tmp_path):
    cfg = _write(tmp_path, 'server:\n  auth_token: "sk-sekrit-abc123" "unterminated\n')
    r = _run_cli("--config", str(cfg), "status")
    combined = r.stdout + r.stderr
    assert "sk-sekrit-abc123" not in combined       # the criterion
    assert "Traceback" not in r.stderr
    assert r.stderr.splitlines()[0] == (
        "Error: could not load config: invalid YAML at line 3, column 1"
    )
```

**Acceptance criteria**
1. Passes post-fix.
2. **Fails if `decode_detail` is replaced by `str(exc)`** in the guard — verified by T7's second negative control. This is the test's entire reason to exist; confirm it is actually load-bearing, do not assume.
3. The token string appears nowhere in stdout or stderr, including the caret/source-line block a raw parser message would carry.
4. Runs on at least two entry points, one of which is `--check-model` (a top-level flag path, where a future refactor is most likely to bypass the shared guard). Two cases, not fourteen — this test is about the message, not the matrix.

**Note:** `tests/test_config_validate_get.py:325` (`test_validate_token_error_does_not_echo_the_token`) already covers `config validate` for a *type* violation. T4 covers a *parse* failure on the 14 formerly-unfixed paths. Different code path, different assertion; do not treat the existing test as coverage for this.

---

### T5 — Happy-path smoke: all 14 commands on a VALID config

**Outcome:** the guard's blast radius is bounded — nothing that worked now errors.

**The assertion must be scoped, and this is the trap.** A naive `assert "Traceback" not in stderr` **fails today on a valid config** in a dependency-light environment: `faiss` and `fastembed` are not installed here, and `status`, `index`, `search`, `get-document`, `list-documents`, `get-toc` traceback on `ModuleNotFoundError: No module named 'faiss'`. That is pre-existing and unrelated to #186. A smoke test that asserts "no traceback anywhere" would therefore fail for the wrong reason and invite someone to weaken it.

**Correct criterion:** the guard must not *change* the outcome. So:
- If `faiss`/`fastembed` are installed (T0): assert `"Traceback" not in stderr` for all 14, plus the specific known-good line per §3's right-hand column.
- If they are not installed: assert that **no entry point now prints `could not load config:` on a valid config**, and that for the commands that do not import faiss (`list-folders`, `uploads-status`, `uploads-prune`, `get-chunk`, `delete`, `upload`, `uploads-adopt`, `--check-model`) stderr contains no `Traceback`. Record the excluded commands and the reason in the test docstring.

```python
def test_valid_config_no_entry_point_reports_a_config_error(tmp_path, ...):
    cfg = _write_valid(tmp_path)          # real corpus dir, real data_dir
    for argv in ENTRY_POINTS:
        r = _run_cli("--config", str(cfg), *argv)
        assert "could not load config" not in r.stderr, (argv, r.stderr)
        assert "invalid YAML" not in r.stderr
        assert "Empty config file" not in r.stderr
```

**Measured pre-change baseline** (must be reproduced post-change, byte-identical where listed):

| Command | valid config, pre-change | after |
|---|---|---|
| `list-folders` | exit 0, JSON on stdout | identical |
| `uploads-status --corpus docs` | exit 0, no stderr | identical |
| `uploads-prune --corpus docs` | exit 0, no stderr | identical |
| `get-chunk abc` | exit 1, `Error: Chunk not found: abc` | identical |
| `delete --corpus docs a.md` | exit 1, `Error: Refusing to delete …did not upload this file` | identical |
| `upload --corpus docs <file>` | exit 1, `Error: Refusing to overwrite …did not upload this file` | identical |
| `uploads-adopt --corpus docs --from-index` | exit 1, `Error: No index hashes found for corpus 'docs'; run 'guaipeca index' first` | identical |
| `index`, `search`, `status`, `get-document`, `list-documents`, `get-toc` | exit 1, `ModuleNotFoundError: faiss` **(env-limited)** | unchanged; assert no `could not load config` |

(`<L>, <C>` above: the matrix is about shape, not one fixture's coordinates. T3 pins the literal for **its** fixture; see §8 for the three measured values.)
| `--check-model` | exit 1, model-download failure message (env-limited: no fastembed/network) | unchanged; assert no `could not load config` |

**Acceptance criteria**
1. All 14 entry points run on a valid config and **none** prints `could not load config:`, `invalid YAML`, or `Empty config file`.
2. For each command whose pre-change behaviour is fully observable in the env, output is **byte-identical** to the recorded baseline.
3. The test's docstring names which commands are env-limited and why — so a future reader cannot mistake a missing `faiss` for a regression.
4. `index` on the valid config does not exit 2 (it must not be mistaken for the sample-config path).

**Why all 14 and not "the 5 the issue names":** one function, 14 callers. The smoke test is the only thing that would catch a guard placed one line too high (swallowing the sample-config stamp) or a `from_yaml` retyped to raise `ValueError`. T1's criterion 5 covers the exit-2 case explicitly; T5 covers the rest.

---

### T6 — CHANGELOG entry

**Outcome:** the behaviour change is documented as user-visible.

**Change:** `CHANGELOG.md`, under `## [Unreleased]` → a new `### Fixed` section (there is currently no `### Fixed` under Unreleased; add it above or below `### Added` per Keep-a-Changelog order — `Fixed` goes after `Added`/`Changed`).

**Acceptance criteria**
- Entry names the count and the commands: *13 subcommands and the `--check-model` flag* now report `Error: could not load config: …` on a malformed config instead of a Python traceback.
- Entry states that `serve`, `ui`, `config validate`, `config get` were already correct and are unchanged.
- Entry states the two-line shape (message + validate hint) and that the offending line's contents — including any token — are not echoed.
- Entry does **not** claim an exit-code change. Exit was 1 before and after. Claiming a code change would be false.
- Style matches the surrounding entries: bold lead-in, issue number in parentheses, prose paragraph. Reference `(issue #186)`.

**Suggested text:**
> ### Fixed
> - **Malformed config no longer prints a traceback (issue #186).** A config
>   file that fails to parse used to crash thirteen subcommands (`index`,
>   `search`, `status`, `upload`, `delete`, `uploads-status`, `uploads-prune`,
>   `uploads-adopt`, `get-chunk`, `get-document`, `list-documents`,
>   `list-folders`, `get-toc`) and the `--check-model` flag with a Python
>   traceback. They now print the same two lines `serve` and `ui` already
>   printed — `Error: could not load config: <detail>` and the
>   `guaipeca config validate` hint — from one guard in `_load_config`. A type
>   violation keeps its own `Error: <message>` form. The parser message quotes
>   the offending source line, which may contain a token, so only the line and
>   column are reported. The exit code is still 1; nothing about what a
>   successful command does has changed.

---

### T7 — QA negative controls (required, not optional)

**Outcome:** proof that the new tests fail on the bug and on the obvious wrong fix. A test that cannot go red is not evidence.

Three controls, each a temporary local edit that is reverted:

| Control | Edit | Required result |
|---|---|---|
| N1 — the bug | Revert T1 (delete the guard from `_load_config`) | **All 14 T3 cases fail**, on `"Traceback" not in r.stderr`. |
| N2 — the leak | Keep the guard, replace `config_cli.decode_detail(exc)` with `str(exc)` | **T4 fails** on `"sk-sekrit-abc123" not in combined`; T3 still passes (no traceback, still one line) — which is exactly why T4 exists separately. |
| N3 — the wrong fold | Keep the guard, merge the two clauses into `except (ValueError, KeyError, yaml.YAMLError, TypeError, AttributeError)` with the `could not load config:` prefix only | T1's criterion 3 goes red (type-violation prefix); T3 stays green. Proves the split shape is pinned, not incidental. |

**Acceptance criteria**
- Each control run's output is pasted into the PR.
- N2 and N3 are run against the **committed** test files, not edited test files.
- After all three, `git status` in the worktree shows no change to `src/`.

**Also required:** confirm T3 actually exercises the guard and not a stub — e.g. break the guard (N1) and watch 14 tests go red in one run. If fewer than 14 go red, some parametrisation is dead.

---

## 3. The 14-command matrix

Measured pre-change (`c86e222`, malformed config `server: allowed_origins: [MARKER-SECRET`), and **post-change output verified by probe** (guarded `_load_config` applied at runtime, nothing written to disk). All rows: **exit 1**, pre-change first stderr line `Traceback (most recent call last):`.

| # | Command | Post-fix stdout | Post-fix stderr (exact) | Prove with |
|---|---|---|---|---|
| 1 | `index` | *(empty)* | L1 `Error: could not load config: invalid YAML at line <L>, column <C>` / L2 hint | T3[`index`] |
| 2 | `search q` | *(empty)* | same | T3[`search`] |
| 3 | `status` | *(empty)* | same | T3[`status`] |
| 4 | `upload --corpus docs <f>` | *(empty)* | same | T3[`upload`] |
| 5 | `delete --corpus docs a.md` | *(empty)* | same | T3[`delete`] |
| 6 | `uploads-status --corpus docs` | *(empty)* | same | T3[`uploads-status`] |
| 7 | `uploads-prune --corpus docs` | *(empty)* | same | T3[`uploads-prune`] |
| 8 | `uploads-adopt --corpus docs --from-index` | *(empty)* | same | T3[`uploads-adopt`] |
| 9 | `get-chunk abc` | *(empty)* | same | T3[`get-chunk`] |
| 10 | `get-document --corpus docs --path a.md` | *(empty)* | same | T3[`get-document`] |
| 11 | `list-documents` | *(empty)* | same | T3[`list-documents`] |
| 12 | `list-folders` | *(empty)* | same | T3[`list-folders`] |
| 13 | `get-toc --corpus docs` | *(empty)* | same | T3[`get-toc`] |
| 14 | `--check-model` | *(empty)* | same | T3[`check-model`] |

L2 = `Run 'guaipeca config validate' to check the configuration.` — one line, no trailing blank line. `len(stderr.splitlines()) == 2`. `stdout == ""` for all 14 (verified: the guard prints to `stderr` only, and exits before any command prints).

**Reference rows — already correct, must not change** (guard in `_load_config` reproduces them identically; measured pre- and post-change):

| Command | Post-fix stderr | Prove with |
|---|---|---|
| `serve` | L1 + L2, exit 1 | existing `test_serve_malformed_yaml_is_one_line_and_names_validate` (`test_config_validate_get.py:549`) — unchanged |
| `ui` | L1 + L2, exit 1 | `tests/test_ui_cli.py` suite + T2's run |
| `config validate` | `Error: could not load config: invalid YAML at line 9, column 1` — **one line, no hint** | `test_validate_malformed_yaml_is_one_line_and_does_not_echo_the_line` (`:299`) — unchanged |
| `config get` | one line, no hint | `test_get_*` / decode tests — unchanged |

Note the asymmetry and do not "fix" it: `config validate`/`config get` print **one** line (no hint — telling someone to run `config validate` when they just did is absurd), while the 16 `_load_config` callers print **two**. The guard must not be shared with `config_cli`.

### Where the issue's own acceptance criteria are insufficient

The issue asks that the affected commands **exit 1 instead of tracebacking**. Measured: **all 14 already exit 1.** Exit status is identical before and after — the bug lives entirely in *how* the process reports, not its status. Consequences for the plan:

1. **`assert r.returncode == 1` is not an acceptance criterion for this issue.** It passes on the bug. It may appear in a test only *after* the traceback assertion, never as the sole assertion.
2. **The real acceptance criterion is message shape**: exactly two lines, first one starting `Error: could not load config:`, no `Traceback` substring, and no echo of the offending line's contents.
3. The issue's **command list is wrong in both directions** (names 3 already-correct commands; omits 9 broken ones and `--check-model`). T3 must be built from the 14 measured entry points, not from the issue text. The PR should say this explicitly so a reviewer comparing against the issue does not file a "missed `config validate`" comment.
4. The issue does not mention redaction at all. T4 is scope the issue implies but never states. Flag it to the coordinator as an accepted addition, not a silent expansion.

---

## 4. qa verification requirements per task

| Task | qa must run | Pass condition |
|---|---|---|
| T0 | `python -m pytest --version`; `python -c "import faiss, fastembed"`; full suite baseline | Baseline captured verbatim in PR |
| T1 | `python -m pytest tests/test_config_load_errors.py -q`; `ruff check src/guaipeca/cli.py` | Green; no lint error |
| T2 | `python -m pytest tests/test_config_validate_get.py tests/test_cors_cluster.py tests/test_host_validation.py tests/test_ui_cli.py -q` | Green, **no test file edited** |
| T3 | The file, plus **N1** from T7 | 14 pass; with N1, 14 fail on the traceback assertion |
| T4 | The file, plus **N2** from T7 | Pass; with N2, fails on the token assertion |
| T5 | The file; confirm env-limited rows match the recorded baseline | No `could not load config` on valid config |
| T6 | Read the diff; `grep` the CHANGELOG for the command count | Entry present, no exit-code claim |
| T7 | All three controls, reverted after | Output pasted in PR |
| All | `git status --porcelain` — `src/` clean after controls reverted | Only `plan.md`, `premises.md`, the new test file, `CHANGELOG.md`, `cli.py` differ |

**Full-suite gate:** `python -m pytest tests/ -q` green (modulo T0's recorded baseline failures). Specifically watch the six modules in §1.4 — they must pass **without modification**. If any needs editing, that is evidence the guard is in the wrong place and must be reported, not patched.

---

## 5. CHANGELOG recommendation

Yes — **required**, because this is user-visible on 14 entry points. Someone's `guaipeca status` output changes from a stack trace to a two-line message; a script that grepped stderr for `Traceback` stops matching; a human who copied the traceback into a bug report now gets an actionable line. That is a changelog fact. Text in T6.

Do **not** describe it as a bug fix that changes exit codes, and do not put it under `### Changed` — the *command's* contract (exit 1, no stdout) is unchanged; what changed is that the failure is now reported instead of crashing. `### Fixed` is right.

---

## 6. Serial vs parallel-safe

- **T0 → T1:** serial. T0 is a gate.
- **T1 → (T3, T4, T5, T6):** T1 blocks all of them. T3/T4/T5 cannot be written green before the guard exists; T6 describes behaviour that does not exist yet.
- **T3, T4, T5 in parallel: safe.** Three separate files/sections (`tests/test_config_load_errors.py` shared between T3 and T4 — **conflict point**). Either one author writes both (recommended, one file, two clearly headed sections) or T3 and T4 land as separate files (`test_config_load_errors.py`, `test_config_load_redaction.py`). Do not have two authors edit one new file concurrently.
- **T5 in parallel with T3/T4: safe** if it is its own file; it needs a valid-config fixture that T3 does not use.
- **T6 in parallel with everything: safe** — `CHANGELOG.md` touches nothing else.
- **T2 in parallel with T3–T6: safe**, and independent of T1's test outcome (it only deletes now-dead code). But it **must land after T1** in the same branch or it breaks `serve`/`ui` outright.
- **T7 last, serial.** It mutates `src/` temporarily; it must not run while another task's tests are being judged.

**Recommended order for a single developer:** T0, T1, T7/N1, T3, T4, T7/N2+N3, T5, T2, T6.

---

## 7. Requirements → task map

| Requirement | Source | Task |
|---|---|---|
| 14 entry points stop tracebacking on malformed YAML | issue + premises | T1, T3 |
| Split shape preserved: structural vs type violation | coordinator decision | T1 (crit. 3), T3, T7/N3 |
| Do not collapse to one line; do not change `serve`/`ui` *output* | coordinator decision | T1, T2 acceptance |
| `--check-model` in scope | coordinator decision | T1, T3[`check-model`], T4 |
| Guard `_load_config` once, not per-command | coordinator decision | T1 |
| Tests assert absence of traceback, not exit code | coordinator constraint 1 | T3 (ordering), §3 |
| Token redaction gets its own test | coordinator constraint 2 | T4, T7/N2 |
| Smoke all 14 on a valid config | coordinator constraint 3 | T5 |
| Shared-vs-duplicated handler decided | coordinator ask 1 | §1.3, T2 |
| Issue's acceptance criteria mapped, insufficiency noted | coordinator ask 2 | §3 |
| 14-command matrix | coordinator ask 3 | §3 |
| qa verification + negative control | coordinator ask 4 | T7, §4 |
| CHANGELOG | coordinator ask 5 | T6 |
| Serial/parallel | coordinator ask 6 | §6 |
| Exit 2 sample-config refusal preserved | discovered (regression risk) | T1 crit. 5 |
| Exit 1 missing-file preserved | discovered (regression risk) | T1 crit. 6 |
| Six patching test modules untouched | discovered (regression risk) | §1.4, §4 |

---

## 8. Assumptions and what I could not decide

**Assumptions**
- The 14-entry-point set from premises is complete. I re-verified all 14 traceback pre-change and all 14 hit the guard post-change, by probe. `config set` is already guarded in `config_editor.py:833`; `config validate`/`config get` go through `decode_config`. No other caller of `_load_config` exists outside `cli.py` (grep: the only non-`cli.py` hit is a comment in `config.py:837`).
- Line/column numbers in test assertions depend on the fixture the test writes. **Measured with the exact string literals in T3 and T4** (`printf` of the two-line and three-line fixtures above):
  - T3's `"server:\n  allowed_origins: [MARKER-SECRET\n"` → `invalid YAML at line 3, column 1` (PyYAML reports the position *after* the unclosed flow sequence, not on its line).
  - T4's `"server:\n  auth_token: \"sk-sekrit-abc123\" \"unterminated\n"` → `invalid YAML at line 3, column 1`.
  - The same malformed section appended to a six-section config lands at `line 10`.
  Assert the **exact** literal, never `"line" in stderr` — a wrong-but-present line number is exactly the kind of thing a substring check hides. Re-measure after any fixture edit; do not extrapolate from these three.
- qa has or can install `pytest` and the runtime deps. If not, T5's reduced assertion (§T5) is the fallback and must be stated in the PR.

**Could not decide without the owner**
1. **T2 delete-vs-keep.** "Do not edit serve/ui" — does that forbid deleting their now-dead handlers? Output is identical either way; only `cli.py` changes. Cost of deleting: one extra diff hunk. Cost of keeping: three copies of the guard. **Smallest decision: delete (recommended) or keep.**
2. **Nothing else.** The three coordinator decisions are sound for this codebase and I found no evidence against any of them. The two premises "open questions" (message shape, `--check-model` scope) are both already answered by the coordinator; I did not re-open them.

**One correction to the brief, for the record:** the brief asks the plan to "note where the issue's own criteria are insufficient (it asks for exit 1, which is already true)." Confirmed and stronger than stated — **exit is 1 for all 14 before the fix**. The bug is invisible to any exit-code-based test, and also invisible to a naive "one line in stderr" test (a traceback's *last* line is one line). Only the absence-of-`Traceback` assertion, plus the exact-two-lines assertion, distinguishes broken from fixed.
