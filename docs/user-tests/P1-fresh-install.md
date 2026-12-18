# P1 — Fresh install from a clean environment

**ID:** P1
**Purpose:** A first-time user on a clean host can install Guaipeca, get a version, and learn from the
CLI itself that the bundled sample config is not usable — without a traceback, a silent empty index,
or a missing `~/.guaipeca` tree.

## Preconditions

- A clean container or fresh user account (no preinstalled `guaipeca`, no `~/.guaipeca/`, no model cache).
  Preferred reproducible host:
  ```bash
  docker run --rm -it python:3.13-slim bash
  ```
- Network access (PyPI for install, Hugging Face for the embedding model download — ~90 MB).
- `git` and `curl` available (only `curl` is used below for the corpus download; any way of getting
  three `.md` files works).
- Nothing under `~/.guaipeca/` exists. Verify: `ls ~/.guaipeca` → `No such file or directory`.

## Steps

### 1. Clone and create an isolated venv

```bash
apt-get update && apt-get install -y --no-install-recommends git
git clone https://github.com/LuisEduardoAvila/guaipeca.git
cd guaipeca
python3 -m venv .venv
. .venv/bin/activate
```

`source .venv/bin/activate` is the README line ([Quick Start](../../README.md#quick-start)). `.` is the POSIX-equivalent form; use
`source` if you are in bash and prefer it verbatim.

### 2. Install

```bash
pip install -e ".[all]"
```

`.[all]` is the README install line ([Quick Start](../../README.md#quick-start)). `pip install` without a venv fails on Debian 12+ /
Ubuntu 23.04+ with `externally-managed-environment` (same section, the PEP 668 note) — that failure is expected there and
is **not** a Guaipeca defect; it is why the venv step exists.

### 3. Version check

```bash
guaipeca --version
```

### 4. First run with NO config at all

```bash
guaipeca index
```

(You are still inside the repo, so `./config/guaipeca.yaml` exists and `_find_config` will fall through
to it — that is the "bundled sample" case. A host with no repo copy and no `~/.guaipeca/guaipeca.yaml`
instead hits the "no config file found" branch; note which one you see.)

### 5. Create the user config directory, still unedited

```bash
mkdir -p ~/.guaipeca
cp config/guaipeca.yaml ~/.guaipeca/guaipeca.yaml
guaipeca index; echo "EXIT=$?"
```

### 6. Point the corpus at a real folder

```bash
mkdir -p ~/corpus
printf '# Guaipeca test doc\n\nGuaipeca stores embeddings for retrieval.\n' > ~/corpus/one.md
curl -sLO https://raw.githubusercontent.com/pytorch/pytorch/main/README.md
mv README.md ~/corpus/two.md
sed -i 's|path: /path/to/your/docs|path: '"$HOME"'/corpus|' ~/.guaipeca/guaipeca.yaml
grep -A1 'name: docs' ~/.guaipeca/guaipeca.yaml
```

The `sed` edits only the single `path:` line. The README documents the edit as manual ([Quick Start](../../README.md#quick-start), the `# change this` / `# to this` block);
if you prefer, edit the file by hand instead — the observable checks below are the same.

### 7. Model download, then index

```bash
ls ~/.guaipeca/models 2>&1         # expected: "No such file or directory"
guaipeca --check-model
guaipeca index; echo "EXIT=$?"
ls -la ~/.guaipeca/data
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 3 | stdout is **only** a bare version string, e.g. `0.6.1`, newline-terminated; exit `0`. No `guaipeca ` prefix (cli.py `--version`, `version=__version__`; changelog CHANGELOG.md:575-576. README does **not** document `--version` — a docs gap, not a failure). |
| 4 or 5 (unedited sample) | stderr starts with `Warning: using the bundled sample config - corpus paths are placeholders.` (cli.py:172-176) then `Error: refusing to index with the unmodified sample config.` followed by four aligned lines `  Config:`, `  Problem:`, `  Next:`, `  Check first: guaipeca config validate` (cli.py `cmd_index`). **Exit code `2`.** No traceback. |
| 4 or 5, then `guaipeca config validate` | prints `Warning: this looks like the unmodified sample config ...` and states that `guaipeca index` will refuse it with exit 2, then `Config is valid: <path>`. Exit `0` — the sample is valid YAML, just incomplete. Two commands must agree about the same file. |
| 4 with no repo and no user config | stderr exactly `Error: no config file found. Create one at ~/.guaipeca/guaipeca.yaml`, exit `1` (cli.py:139-140). |
| 7 `ls ~/.guaipeca/models` before | `No such file or directory` — proves the model is not preinstalled by `pip install`. |
| 7 `--check-model` | `⚠ Model not cached. Cache dir: <home>/.guaipeca/models` then `  Loading model 'all-MiniLM-L6-v2'...` then `✓ Model downloaded and loaded successfully!` and `  Cache: ...`; exit `0` (cli.py `_download_model`). |
| 7 `index` | `[docs]` block with `Files indexed: 2`, `Chunks created:` ≥ 2, `Files skipped: 0`, exit `0`. |
| After index | `~/.guaipeca/data/` exists and contains a `corpora/` child; `~/.guaipeca/models/` is no longer empty. |

## Failure signals

**FAIL (defect):**
- `guaipeca --version` prints anything other than a bare version, exits non-zero, or prints `guaipeca 0.6.1`.
- `guaipeca index` against the byte-identical sample config exits `0` (silently "succeeds") or prints a
  Python traceback.
- `guaipeca index` with a real corpus exits non-zero, or reports `0 files matched` for a folder that
  plainly contains `.md` files.
- `--check-model` fails with a network error on a host that has working internet (that is the model
  download path being broken, not an environment issue).
- `pip install -e ".[all]"` fails on `python:3.13-slim` without the `apt-get` build packages — that is a
  real packaging defect for a supported platform, even though the CI does install system packages first.
- `~/.guaipeca/` is not created (the README workflow assumes it exists; `guaipeca index` failing with
  `Permission denied` on `~/.guaipeca/data` is a defect, not a "user forgot"). **Note the ambiguity below.**

**NOT a failure (false alarm):**
- `externally-managed-environment` on a bare `pip install` outside a venv on Debian 12+/Ubuntu 23.04+ —
  documented at [Quick Start](../../README.md#quick-start) (PEP 668 note).
- `Warning: ...` lines on stderr with exit `0` — warnings are expected output on the sample-config path.
- Slow first `--check-model` / first `index` (model download ~90 MB) — give it several minutes on a Pi.
- `Warning: corpus 'docs': 0 files matched` is **not** expected here because you seeded `.md` files;
  if you see it, double-check step 6 actually rewrote `path:` (`grep -A1 'name: docs'`).

## Teardown / cleanup

```bash
deactivate
rm -rf ~/corpus ~/.guaipeca
cd .. && rm -rf guaipeca
```

In the `docker run --rm` container, `exit` the shell — the container and everything in it are gone.

## Covers

- `guaipeca.cli:main` → `--version` (argparse `action="version", version=__version__`) and `--check-model`.
- `guaipeca.cli:cmd_index` sample-config guard (`_is_unedited_sample` + `sys.exit(2)`, cli.py:256-266).
- `guaipeca.cli:cmd_index` missing-corpus guard (`_find_missing_corpora`, cli.py:272-282).
- `guaipeca.cli:_find_config` DEFAULT_CONFIG_PATHS resolution and the "no config" error (cli.py:126-141).
- `guaipeca.embedding:EmbeddingService` model download into `embedding.cache_dir` (config/guaipeca.yaml
  `cache_dir: ~/.guaipeca/models`).
- `guaipeca.index:CorpusIndex` first-build path, creating `indexing.data_dir` (`~/.guaipeca/data`).
- `pyproject.toml [project.scripts] guaipeca = "guaipeca.cli:main"` and the `[all]` extra.

## Open question this procedure will surface (assumption)

The sample config sets `indexing.data_dir: ~/.guaipeca/data`, and no README step creates that
directory. Reading the code, `CorpusIndex.__init__` does `self.index_dir.mkdir(parents=True, exist_ok=True)`
(src/guaipeca/index.py:194), so the data dir is expected to be created on demand and step 7's `ls` should
succeed. **However**, `guaipeca.command` must reach that line: if the embedding model cache_dir or the
converter cache dir is built before `CorpusIndex` and assumes the same parent exists, a clean host can
still fail early with `FileNotFoundError`. Treat that as a real install-path defect (P1 is exactly the
procedure meant to catch it), quote the traceback, and only then add `mkdir -p ~/.guaipeca/data` to get
past it — do not do so preemptively.
