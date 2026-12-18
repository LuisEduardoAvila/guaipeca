# Testing

Two suites, deliberately different in kind: a pytest net that runs in CI, and black-box
user-test procedures that need a container. The README carries the
[summary](../README.md#testing).

## The two suites

Two suites, deliberately different in kind.

**Unit and integration tests — `tests/`, run by CI.**

```bash
pytest tests/ -v
```

These import the modules directly and assert their contracts. They are the
regression net for behaviour *inside* the process. `Tests` (`.github/workflows/test.yml`)
is the required check on every PR.

**User-test procedures — `docs/user-tests/`, executed from `tests/user/`.**

Black-box procedures written from the point of view of someone installing and
running Guaipeca, plus the scripts that run them against a real container build.
They exist because the unit suite cannot see installs, sockets, auth or the
container image.

| Where | What |
|---|---|
| [`docs/user-tests/`](user-tests/README.md) | P1–P9 procedures: setup, exact commands, expected observables, FAIL vs false-alarm, and which are automated |
| [`tests/user/`](../tests/user/) | `run.sh` runner + executable scripts for P1, P2, P3, P8, P9 |
| [`Dockerfile.usertest`](../Dockerfile.usertest) | Disposable image the procedures run in (model pre-cached, no network) |
| [`docs/user-tests/FINDINGS.md`](user-tests/FINDINGS.md) | Defects these procedures found |

**Automated:** P1, P2, P3, P8, P9. **Specification only (not yet a script):** P4
(Docker healthcheck) and P5 (upgrade over an old index) — and P6/P7's checks are
exercised by the P3/P9 scripts rather than separately. The Status column in the
[procedure index](user-tests/README.md) is authoritative.

```bash
./tests/user/run.sh P1        # fresh install -> index -> search
./tests/user/run.sh P3        # serve over HTTP, real MCP handshake + auth
./tests/user/run.sh P8        # upload -> search -> delete over MCP HTTP
./tests/user/run.sh P9        # `guaipeca ui` refuses a public bind with no token
```

Each run builds (if needed), starts a **fresh container** with a disposable data
dir and `--network none`, writes a log to `tests/user/logs/`, and exits non-zero
on any failed assertion. A procedure that serves HTTP still runs under
`--network none`: the server and its client share the container's own loopback.
Docker is required; on a host where the socket needs the `docker` group,
`run.sh` re-execs itself under `newgrp docker`.

P1 currently reports `2 failed` on the sample-config assertion. That is the
procedure catching #183, not a harness bug; see
[`docs/user-tests/README.md`](user-tests/README.md#current-expected-failures).

These scripts are not part of the CI `Tests` job: CI runs on a bare runner with
no Docker daemon and no KVM, so a container build there would either be skipped
or untrustworthy. Run them before a release, or after a change to the CLI, the
HTTP server, the UI auth guards or the packaging.

> **Agents:** if you are asked to analyse test coverage or add a user-level
test, start at [`docs/user-tests/README.md`](user-tests/README.md). Do not
> re-derive the procedures; extend them. A defect found here is filed as an
> issue and fixed through the normal close-issue workflow — never by patching
> `src/` inline during analysis.
