# Premises — Issue #186: malformed YAML prints a traceback instead of an error

**Phase:** premises
**Worktree:** `/tmp/wt-186-premises` (branch `premises/issue-186`, from `origin/main`)
**Commit examined:** `c86e222` — "fix(config): refuse a corpus path that resolves to the working directory (#144) (#187)"
**Shared checkout:** branch `main`, `git status --porcelain` = `?? .close-issue/issue-183/` only (untracked, not mine; left untouched). Clean enough to work.
**Method:** read current source at the commit above; every behavioural claim below was *measured* by running `python3 -m guaipeca` from source against two deliberately malformed configs. No source files modified.

**VERDICT: `premises-hold` — the bug is real — but the issue's SCOPE is wrong.**

The mechanism the issue describes is correct. The issue's list of five affected commands is a large undercount: **13 of the 17 config-loading entry points traceback**, not 5. The issue also implies a fix shape (`decode_detail`) that already exists and is safe; what is missing is that `guipeca config validate`/`get`/`serve`/`ui` were already fixed one-by-one and the fix was never applied to the other thirteen. That is a correction to the issue text, not a reason to stop: the correction makes the work *larger* and *simpler* (one shared fix, one new test table).

---

## Verdict table — premise by premise

| # | Premise (as the issue states it) | Verdict | Evidence at c86e222 |
|---|---|---|---|
| P1 | `GuaipecaConfig.from_yaml` lets `yaml.YAMLError` propagate uncaught | **confirmed** | `config.py:430` `def from_yaml`; `config.py:451` `data = yaml.safe_load(text)`. No `try/except` in the function. The only `raise` it performs itself is `ValueError(f"Empty config file: ...")` at `config.py:454` (and `_validate_types` → `ValueError` at `config.py:556`). A `ScannerError`/`ParserError`/`ComposerError` escapes as itself. Measured: `from_yaml` on malformed input raises `yaml.scanner.ScannerError`, and `issubclass(ScannerError, ValueError)` is **False**. |
| P2 | `config_cli.decode_config` catches it and wraps it in a safe message | **confirmed** | `config_cli.py:67` `def decode_config`; the `except (ValueError, KeyError, yaml.YAMLError, TypeError, AttributeError)` clause is at `config_cli.py:76`, re-raising `ConfigDecodeError(decode_detail(exc)) from None`. |
| P3 | Only `index`/`status`/`search` (+2) are affected | **FALSE** | Measured: **13** commands traceback. See the measured table below. The issue names 5; the real count is 13, and it names one command that is already fixed (`config validate`). |
| P4 | `decode_detail()` can be reused, and it redacts a secret on the offending line | **confirmed** | `config_cli.py:41`. For a `yaml.YAMLError` it returns only `problem_mark` → `"invalid YAML at line L, column C"`; it never calls `str(exc)`. Tested with a config whose offending line is `auth_token: "sk-sekrit-abc123" "unterminated`: raw `str(exc)` **leaks** the token (249 chars, includes the source line and a caret), `decode_detail()` returns `invalid YAML at line 4, column 1` with no token. So the helper is *necessary*, not just convenient — `print(exc)` would have leaked. |
| P5 | The issue's command list is the complete set of affected entry points | **FALSE** | 16 code paths call `_load_config`; 13 of them are unfixed, 2 fixed (`serve`, `ui`), 1 already correct by construction (`config validate`/`config get` go through `decode_config`). `--check-model` (top-level flag, `cli.py:1356` → `cmd_check_model`) is **not named in the issue and also tracebacks**. Full enumeration below. |
| P6 | `serve`/`ui` already handle this differently, by catching `ValueError` | **FALSE as stated — the mechanism is narrower than "ValueError"** | `serve` (`cli.py:560`) and `ui` (`cli.py:621`) have **two** except clauses. `except ValueError` (`cli.py:564`, `cli.py:625`) catches type violations and prints `Error: {exc}` + the validate hint. The YAML case is caught by a *separate* `except (KeyError, yaml.YAMLError, TypeError, AttributeError)` at `cli.py:569` / `cli.py:629`, which routes through `config_cli.decode_detail`. A `YAMLError` does **not** become a `ValueError` anywhere: confirmed by MRO (`YAMLError` → `Exception`) and by measurement. Anyone who "fixes" the others by widening an `except ValueError` will not catch YAML. |
| P7 | `mcp_server` / UI server / config_editor load config and can traceback | **FALSE (out of scope, and not affected)** | `mcp_server.py`, `ui/*.py`, `mcp_sdk/*.py` take an already-built config object; no `from_yaml`, no `_load_config`, no `decode_config` (grep: zero hits). `config_editor.py:833` does call `from_yaml`, but inside `config set`, already guarded: `except yaml.YAMLError` → `ValueError("...is not valid YAML after the edit")` (`config_editor.py:834-835`). Not an affected entry point. |

---

## Measured command table

Config used: `/tmp/p186/bad.yaml` (valid corpora, then an unterminated quoted scalar in `embedding.model` — a plain `yaml.scanner.ScannerError`). Invocation: `python3 -m guaipeca --config /tmp/p186/bad.yaml <command>`, from source at c86e222. "TB" = a literal `Traceback (most recent call last)` appeared in stdout+stderr.

| Command | Traceback | Exit | First output line |
|---|---|---|---|
| `index` | **YES** | 1 | `Traceback (most recent call last):` |
| `search` | **YES** | 1 | `Traceback (most recent call last):` |
| `status` | **YES** | 1 | `Traceback (most recent call last):` |
| `upload` | **YES** | 1 | `Traceback (most recent call last):` |
| `delete` | **YES** | 1 | `Traceback (most recent call last):` |
| `uploads-adopt` | **YES** | 1 | `Traceback (most recent call last):` |
| `uploads-status` | **YES** | 1 | `Traceback (most recent call last):` |
| `uploads-prune` | **YES** | 1 | `Traceback (most recent call last):` |
| `get-chunk` | **YES** | 1 | `Traceback (most recent call last):` |
| `get-document` | **YES** | 1 | `Traceback (most recent call last):` |
| `list-documents` | **YES** | 1 | `Traceback (most recent call last):` |
| `list-folders` | **YES** | 1 | `Traceback (most recent call last):` |
| `get-toc` | **YES** | 1 | `Traceback (most recent call last):` |
| `--check-model` (top-level flag) | **YES** | 1 | `Traceback (most recent call last):` |
| `serve` | no | 1 | `Error: could not load config: invalid YAML at line 9, column 1` |
| `ui` | no | 1 | `Error: could not load config: invalid YAML at line 9, column 1` |
| `config validate` | no | 1 | `Error: could not load config: invalid YAML at line 9, column 1` |
| `config get` | no | 1 | `Error: could not load config: invalid YAML at line 9, column 1` |

**Count: 14 traceback (13 subcommands + the `--check-model` flag path), 4 handled.**

Notes on the measurement, because two of them matter to the plan:
- `config validate` / `config get` are **correct today** and are not part of the defect. The issue lists them among the broken; that is wrong.
- `serve` and `ui` are **correct today**, fixed earlier, and are the reference implementation to copy. Also wrong in the issue.
- The already-fixed four all exit **1** with a single `Error: could not load config: <detail>` line (plus the validate hint for `serve`/`ui`). The broken ones also exit **1** — but by falling out of the exception, i.e. by *crashing*, not by reporting. Exit codes therefore do not distinguish broken from fixed here; a test that only checks `returncode == 1` would pass on the bug. **The test must assert `"Traceback" not in stderr`, not the exit code.**

---

## Affected entry-point enumeration (every place config is loaded)

Every CLI path funnels through `_load_config` (`cli.py:208`) → `GuaipecaConfig.from_yaml` (`cli.py:221`). `serve`/`ui` add their own guards around it; nobody else does.

| # | Entry point | Loads via | Exception handling around load | Affected? |
|---|---|---|---|---|
| 1 | `index` (`cmd_index`, cli.py:321) | `_load_config` | none | **YES** |
| 2 | `search` (cli.py:424) | `_load_config` | none | **YES** |
| 3 | `status` (cli.py:511) | `_load_config` | none | **YES** |
| 4 | `upload` (cli.py:727) | `_load_config` | none | **YES** |
| 5 | `delete` (cli.py:751) | `_load_config` | none | **YES** |
| 6 | `uploads-status` (cli.py:768) | `_load_config` | none | **YES** |
| 7 | `uploads-prune` (cli.py:806) | `_load_config` | none | **YES** |
| 8 | `uploads-adopt` (cli.py:836) | `_load_config` | none | **YES** |
| 9 | `get-chunk` (cli.py:672) | `_load_config` | none | **YES** |
| 10 | `get-document` (cli.py:684) | `_load_config` | none | **YES** |
| 11 | `list-documents` (cli.py:699) | `_load_config` | none | **YES** |
| 12 | `list-folders` (cli.py:709) | `_load_config` | none | **YES** |
| 13 | `get-toc` (cli.py:715) | `_load_config` | none | **YES** |
| 14 | `--check-model` (`cmd_check_model`, cli.py:897) | `_load_config` | none | **YES** (not in issue) |
| 15 | `serve` (cli.py:563) | `_load_config` | `except ValueError` + `except (KeyError, yaml.YAMLError, TypeError, AttributeError)` | no — fixed |
| 16 | `ui` (cli.py:624) | `_load_config` | same two clauses | no — fixed |
| 17 | `config validate` (`cmd_config_validate`) | `config_cli.decode_config` | `except ConfigDecodeError` | no — correct |
| 18 | `config get` (`cmd_config_get`) | `config_cli.decode_config` | `except ConfigDecodeError` | no — correct |
| 19 | `config set` (`config_editor`) | `from_yaml` at editor.py:833 | `except yaml.YAMLError` → `ValueError` | no — correct |
| — | `mcp_server`, `ui` server, `mcp_sdk` | n/a (receive a config object) | n/a | n/a |

**Corrections to the issue's own text:**
1. The issue's command list is wrong in both directions: it omits 13 affected commands (`upload`, `delete`, `uploads-*`, `get-chunk`, `get-document`, `list-documents`, `list-folders`, `get-toc`, `--check-model`) and names 3 that are already correct (`config validate`, `config get`, and by extension `serve`/`ui` are its implicit model).
2. Any stated line numbers from the issue are stale; the current anchors are `config.py:451`, `config_cli.py:67/76`, `cli.py:208`, `cli.py:564/569`, `cli.py:625/629`.
3. The natural fix is **not** "add a `try/except` to index/status/search". It is "give `_load_config` the same guard `serve`/`ui` already have", which fixes all 14 at once and leaves a single place for the message. Two designs exist (see below) and the choice is a human decision.

---

## Design fork the plan must not silently pick

**Option A — guard inside `_load_config` (recommended).** Catch `(KeyError, yaml.YAMLError, TypeError, AttributeError)` and `ValueError` in `_load_config`, print `Error: could not load config: {decode_detail(exc)}` plus the existing validate hint, `sys.exit(1)`. One fix for 14 entry points; identical output to `serve`/`ui`; the `serve`/`ui` clauses become dead-but-harmless duplicates (or are deleted). **Risk:** `_load_config`'s callers today *rely* on `ValueError` escaping? They do not — measurement shows they crash on it too, so no caller has a working handler to preserve. The one behaviour change is that `index`'s exit-2 "sample config" refusal still happens after a *successful* load, unaffected.

**Option B — fix each `cmd_*`.** Rejected as the default: 14 copies of the same three lines, and the next command added will forget it. The issue as written pushes toward this.

**Open question for the human (smallest concrete decision):** with either option, should a `ValueError` from `from_yaml` keep its current `Error: {exc}` rendering (as `serve` does, so a type violation is not prefixed "could not load config"), or should all load failures collapse to one `Error: could not load config: …` line? Option A as written above changes the type-violation wording for 13 commands. This is a user-visible message change and is the only decision I cannot make from the repository.

**Second, smaller question:** should `--check-model` be included? It is a top-level flag, not a subcommand, and the issue never mentions it. Including it is free under Option A and arguably more correct (it needs a config to read the embedding model name); excluding it leaves a documented inconsistency.

---

## What I could not decide

- The message-shape question above (one wording vs two).
- Whether `--check-model` is in scope. It is affected; the issue does not say.
- Whether the existing `serve`/`ui` duplicated clauses should be deleted as part of this change or left. Functionally inert either way.

## Facts vs. uncertainty

- **Fact (read + run):** the 14-vs-4 traceback split; the exit codes; the `decode_detail` redaction behaviour with a token on the offending line; `YAMLError` is not a `ValueError`; `_load_config` has 16 call sites; `mcp_server`/`ui`/`mcp_sdk` never load config.
- **Fact (read):** `decode_config` and `decode_detail` are exactly the right primitives and need no change.
- **Uncertainty:** none on the premise side. The only open items are product decisions, listed above — not missing evidence.

## Artifacts

- `premises.md` (this file), at `/tmp/wt-186-premises/premises.md`
- Reproducer configs and harness: `/tmp/p186/bad.yaml`, `/tmp/p186/bad_token.yaml`, `/tmp/p186/run.py`
- Worktree left in place at `/tmp/wt-186-premises` for the next phase. No source file was modified (`git status` in the worktree is clean apart from this untracked markdown).
