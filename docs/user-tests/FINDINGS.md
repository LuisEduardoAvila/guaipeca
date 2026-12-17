# User-test findings

Defects and gaps found by running the procedures in `docs/user-tests/` against a real
build. One entry per finding: what the user sees, the minimal reproduction, and the
severity. Nothing here is fixed by this file — it is the report.

## F1 — The "unmodified sample config" guard (exit 2) never fires in an installed package

**Severity:** medium (wrong error code + misleading message on a first-run mistake path)
**Found by:** P1, step "unedited sample config is refused"; P1's executable script skipped
the assertion because the sample does not exist in the image.

### What the user sees

A user copies the shipped sample config to `~/.guaipeca/guaipeca.yaml`, does not edit the
placeholder corpus path, and runs `guaipeca index`. The documented, designed behaviour is
**exit 2** with:

```
Error: refusing to index with the unmodified sample config - corpus paths are
placeholders (/path/to/your/docs). Edit the config to point at your real folders, then retry.
```

(source: `src/guaipeca/cli.py:256-266`)

What actually happens in a pip-installed / container build:

```
Warning: Corpus path does not exist: /path/to/your/docs (docs)
Error: corpus 'docs': path does not exist: /path/to/your/docs
Fix: edit paths in /tmp/t/.guaipeca/guaipeca.yaml
EXIT=1
```

No mention of "sample config", and exit **1** — indistinguishable from a real index
failure, which is exactly the distinction exit 2 was introduced to preserve.

### Minimal reproduction

```bash
docker run --rm guaipeca:usertest bash -c '
mkdir -p /tmp/t/.guaipeca /tmp/t/corpus
cat > /tmp/t/.guaipeca/guaipeca.yaml <<YAML
corpora:
  - name: docs
    path: /path/to/your/docs
    extensions: [.md]
embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: /cache
indexing:
  data_dir: /tmp/t/.guaipeca/data
YAML
cd /tmp/t
HOME=/tmp/t /opt/venv/bin/guaipeca index; echo "EXIT=$?"
'
```

### Root cause

`_is_unedited_sample()` compares the candidate config byte-for-byte against a reference
at `Path(__file__).resolve().parents[2] / "config" / "guaipeca.yaml` (`cli.py:74-83`).
That path only resolves in a source checkout. The wheel does not ship `config/`
(`pyproject.toml` has no `package-data`/`include` for it, and the builder stage copies
only `pyproject.toml`, `README.md`, `src/` — `Dockerfile:41-42`). The `except OSError`
branch returns `False` (`cli.py:81-82`), so the guard silently disables itself.

The container path is also affected differently: `Dockerfile:80` passes
`--config /data/config/guaipeca.yaml` explicitly, and `_find_config` only marks a config
as the sample when the path was *not* explicit (`cli.py:166`). So the guard is doubly
unreachable there.

### Suggested fix (not applied)

Ship the sample inside the package — e.g. move it to `src/guaipeca/data/guaipeca.yaml`
and resolve the reference via `importlib.resources` — or fall back to a marker check
(e.g. any corpus path equal to `/path/to/your/...`) when the reference file is absent.
The marker fallback is the smaller change and covers third-party packaging layouts.

### Why the existing suite does not catch it

`tests/test_install_guards.py` exercises the guard against the **source tree**, where the
reference file exists. Nothing runs the guard from an installed wheel. P1 is the only
procedure that would have caught it, which is the point of having one.

---

## Harness observations

- `tests/user/p1_fresh_install.sh` asserts the exit-2 path against a fixture,
  `tests/user/fixtures/sample-config.yaml` (a verbatim copy of `config/guaipeca.yaml`).
  Asking the image for the sample was wrong: an installed wheel has no `config/`, so the
  lookup skipped the assertion exactly when the defect was present. With the fixture the
  assertion runs and **fails** on F1 (`expected '2', got '1'`), which is the intended
  behaviour until #183 is fixed.
- `Dockerfile.usertest` pre-caches the model at `/opt/model-cache`. Every procedure runs with
  `--network none`, including the ones that serve HTTP: the server and its `curl` client share the
  container's own loopback, so no egress is needed or possible. A model download would therefore
  fail loudly rather than silently reaching the network. (Earlier revisions ran P3 and P8 under
  `--network host` on the mistaken belief that loopback needed it; that also gave the container the
  host's interfaces and its outbound connections, contradicting the isolation claim.)
- `Dockerfile.usertest` mirrors the production `Dockerfile`'s builder and runtime stages. That is a
  known maintenance risk: the production image can drift while this one silently keeps older system
  packages or dependency pins. When the production Dockerfile changes, this one must change with it.
  Shared build stages would remove the duplication and are the eventual fix.
