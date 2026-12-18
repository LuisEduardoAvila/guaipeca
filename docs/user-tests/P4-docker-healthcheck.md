# P4 — Docker build, compose health, and volume persistence

**ID:** P4
**Purpose:** The shipped `Dockerfile` builds; `docker compose up` starts; the container's `HEALTHCHECK`
reaches `healthy` (so the probe sends the token and `/health` answers 200); and the `/data` volume keeps
the index across a container restart.

## Preconditions

- Docker Engine 24+ with Buildx and Docker Compose v2 (docs/container-deployment.md Prerequisites).
- Run from the **repo root** (compose and `Dockerfile` are resolved relative to `docker-compose.yml`).
- No existing container named `guaipeca` and no host process on 8090:
  ```bash
  docker rm -f guaipeca 2>/dev/null; docker compose down -v 2>/dev/null
  ss -ltnp | grep :8090 || echo "8090 free"
  ```
- ~800 MB free disk (image `~643MB before model download`, [Container Data Layout](../../README.md#container-data-layout)) plus the model (~90 MB) and
  your corpus.
- Network access for `pip install` during build and the model download on first run.

## Steps

### 1. Build the actual image from the real Dockerfile

```bash
docker build -t guaipeca-p4:local . ; echo "EXIT=$?"
docker image inspect guaipeca-p4:local --format '{{.Size}}'
```

### 2. Prepare the data tree exactly as the README says

```bash
rm -rf data
mkdir -p data/{config,corpora,index,models}
cp config/guaipeca.container.yaml data/config/guaipeca.yaml
mkdir -p data/corpora/epm-docs
printf '# HFM notes\n\nHFM metadata changes require a change ticket.\n' > data/corpora/epm-docs/hfm.md
ls -R data | head -20
```

Data layout matches [Container Data Layout](../../README.md#container-data-layout) and the container config's `corpora[0].path = /data/corpora/epm-docs`
(config/guaipeca.container.yaml).

### 3. Start with the required token in the environment

```bash
export GUAIPECA_AUTH_TOKEN="$(openssl rand -hex 16)"
docker compose up -d; echo "EXIT=$?"
docker compose ps
```

`docker-compose.yml` enforces `${GUAIPECA_AUTH_TOKEN:?...}`; without it compose refuses to start and names
the variable — that refusal is covered by P7, not here.

### 4. Wait for healthy

```bash
for i in $(seq 1 40); do
  st=$(docker inspect --format='{{.State.Health.Status}}' guaipeca 2>/dev/null || echo starting)
  echo "$i $st"
  [ "$st" = healthy ] && break
  sleep 15
done
docker inspect --format='{{.State.Health.Status}}' guaipeca
```

The probe has `start_period: 60s` (docker-compose.yml healthcheck) and the model downloads on first run
~90 MB, so allow several minutes. docs/container-deployment.md:346 says "wait 60+ seconds".

### 5. Health from the host, with and without the token

```bash
curl -sS -o /dev/null -w 'noauth=%{http_code}\n' http://127.0.0.1:8090/health
curl -sS -o /tmp/p4-health.json -w 'auth=%{http_code}\n' -H "Authorization: Bearer $GUAIPECA_AUTH_TOKEN" http://127.0.0.1:8090/health
cat /tmp/p4-health.json
```

### 6. Index inside the container (first time)

```bash
docker compose exec guaipeca guaipeca --config /data/config/guaipeca.yaml index; echo "EXIT=$?"
docker compose exec guaipeca ls -la /data/index
```

[Quick Start (Docker)](../../README.md#quick-start-docker) step 5 uses exactly `docker compose exec guaipeca guaipeca --config /data/config/guaipeca.yaml index`.

### 7. Prove the index is on the host volume

```bash
ls -la data/index
find data/index -maxdepth 2 -type f | head
```

### 8. Restart and confirm the index survived

```bash
docker compose restart guaipeca
sleep 20
docker compose exec guaipeca guaipeca --config /data/config/guaipeca.yaml status
```

(`status` reads the on-disk index without re-embedding files; `cmd_status`.)

### 9. Search inside the container

```bash
docker compose exec guaipeca guaipeca --config /data/config/guaipeca.yaml search "HFM change ticket"; echo "EXIT=$?"
```

### 10. Tear down

```bash
docker compose down
docker image rm guaipeca-p4:local 2>/dev/null || true
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 1 | Build exits `0`. Image size is on the order of several hundred MB (README says ~643MB). |
| 3 | `docker compose ps` shows the container `Up`; no `error while interpolating` about `GUAIPECA_AUTH_TOKEN`. |
| 4 | `docker inspect ... .State.Health.Status` → `healthy`, and stays `healthy` across a later `docker compose ps`. Never flips to `unhealthy` before first success. |
| 5 no-auth | `401` (because the token is set; `/health` requires the Bearer header then, mcp_sdk/http.py:6-9). |
| 5 auth | `200`, body `{"status":"ok","server":"guaipeca","version":"<ver>"}`. |
| 6 | `[epm-docs]` block, `Files indexed: 1`, `Chunks created: >=1`; exit `0`. |
| 7 | `data/index/` contains on-disk files (FAISS + metadata + `corpora/epm-docs/...`). Non-empty host dir proves the bind mount works. |
| 8 | After restart, `status` shows `[epm-docs]` with `Total chunks: >=1` and `Files tracked: 1` — **same numbers as before restart** (no rebuild, nothing lost). |
| 9 | Human search output with `Results: >=1`; top hit is the HFM doc. Exit `0`. |

## Failure signals

**FAIL (defect):**
- Container reaches `unhealthy` while `curl -H "Authorization: Bearer $GUAIPECA_AUTH_TOKEN" .../health`
  from inside the container returns `200`. That is the probe/token-resolution bug class described in
  `docker-healthcheck.py`'s docstring (probe must read `GUAIPECA_AUTH_TOKEN` first, then config).
- `/health` inside the container answers `200` **without** any token even though `GUAIPECA_AUTH_TOKEN`
  is set — the env override did not reach `server.auth_token` (config.py `apply_env_token`).
- Step 8 shows `Total chunks: 0` after a successful step 6, or re-indexes everything on restart (volume
  not mounted at `/data`, or entrypoint writing elsewhere).
- Step 6 fails with `Permission denied` under `/data` — the entrypoint's `chown -R guaipeca:guaipeca /data`
  (docker-entrypoint.sh) failing or the non-root user being unable to write.
- The image builds but the entrypoint cannot find `guaipeca` (PATH broken in the runtime stage).
- Build fails on `pip install -e ".[pdf,docx,pptx,xlsx,monitor]"` for reasons other than a transient PyPI
  outage (Dockerfile builder stage).

**NOT a failure (false alarm):**
- The container being `starting` for up to ~90 s + model download — the healthcheck `start_period` and
  model fetch are expected.
- Host `5090`/other ports already mapped elsewhere — unrelated; only 8090 matters here.
- `GUAIPECA_AUTH_TOKEN` not being echoed anywhere — it must **not** be printed; its absence from logs is
  correct (docker-healthcheck.py, [Configuration reference, Editing config values](../configuration.md#editing-config-values-with-guaipeca-config-set)).
- `docker compose down` leaving the `data/` dir in place — named here as cleanup; the bind volume is a host
  dir, not a Docker volume, so `down -v` does not remove it. Remove `data/` manually at the end if you
  want a clean re-run.

## Teardown / cleanup

```bash
docker compose down
rm -rf data /tmp/p4-health.json
docker image rm guaipeca-p4:local 2>/dev/null || true
unset GUAIPECA_AUTH_TOKEN
```

## Covers

- `Dockerfile` (two-stage build, pinned `mcp==2.3.0` via pyproject, `HEALTHCHECK CMD python /usr/local/bin/healthcheck.py`).
- `docker-entrypoint.sh` (mkdir + chown + `runuser -u guaipeca`).
- `docker-compose.yml` (`GUAIPECA_AUTH_TOKEN` required interpolation, `127.0.0.1:8090:8090` mapping,
  `./data:/data` volume, healthcheck block).
- `docker-healthcheck.py:_auth_token` / `main` (env-first token resolution, 401 handling).
- `guaipeca.config:GuaipecaConfig.from_yaml` env override (`GUAIPECA_AUTH_TOKEN`), container config paths.
- `guaipeca.cli:cmd_index` and `cmd_status` inside the container.

## Assumptions

- `docker compose` reads `GUAIPECA_AUTH_TOKEN` from the shell (or a `.env` next to `docker-compose.yml`);
  both paths are documented (docker-compose.yml comment, config/guaipeca.container.yaml comment).
- The `ghcr.io` image line is overridden by `build:`, so `docker compose up -d` builds locally even if
  the registry image is unavailable. If Compose tries to pull first and fails offline, run
  `docker compose build` explicitly before `up`.
- Docker/Compose availability is an environment precondition, not a Guaipeca defect; if Docker is missing
  on the test host, report the whole procedure as **unverified**, not FAILED.
