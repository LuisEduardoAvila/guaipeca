# Documentation index

Every page in `docs/`, plus the sibling references the README points at. The README is the
entry point; this page is the map for once you are past Quick Start.

## Using Guaipeca

| Page | What it covers |
|---|---|
| [`goals.md`](goals.md) | The product goals: vision, the eleven core and additional goals, the decision principles, and the success criteria. |
| [`configuration.md`](configuration.md) | Transport selection (`stdio` / `http` / `both`), and `guaipeca config set` / `validate` / `get`. |
| [`embedding-models.md`](embedding-models.md) | The full FastEmbed model catalogue, switching models, and per-use-case recommendations. |
| [`MCP-TOOLS.md`](MCP-TOOLS.md) | Reference for all fourteen MCP tools, including `search` arguments, identifiers and descriptors, the agent navigation workflow, and ToC-aware features. |
| [`CLI.md`](CLI.md) | The `guaipeca` command list and its output contract (JSON vs human text). |
| [`browser-ui.md`](browser-ui.md) | The read-only browser UI: routes, token and sessions, network rule, index freshness. |
| [`testing.md`](testing.md) | The pytest suite and the black-box user-test procedures, and which of each are automated. |

## Running it

| Page | What it covers |
|---|---|
| [`systemd-service.md`](systemd-service.md) | The `guaipeca` and `guaipeca-ui` systemd units, verification, logs and management. |
| [`container-deployment.md`](container-deployment.md) | Deploying the Docker image: compose, config, data directory, verification. |
| [`security.md`](security.md) | Operator checklist: binding, `auth_token`, origin and Host validation, HTTP endpoints. |
| [`deployment-security-posture.md`](deployment-security-posture.md) | Which deployment shapes are supported and which are not — the trust model behind the checklist. |

`security.md` and `deployment-security-posture.md` are deliberately two documents: the first is
the steps you perform, the second is the reasoning that decides whether a given setup is
acceptable. Read the posture first if you are choosing a deployment shape.

## Design and internals

| Page | What it covers |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Pipeline, concurrency model, crash safety, and MCP transport internals. |
| [`atomic-index-publish-design.md`](atomic-index-publish-design.md) | Atomic index publish: generation folders, the pointer, the path map, and recovery. |
| [`network-access-design.md`](network-access-design.md) | Network access decision: trust classes, overlay networking, tailnet ACLs. |
| [`document-access-design.md`](document-access-design.md) | Design of `get_document`, `list_documents` and the `/download/...` endpoint. |
| [`return-mode-design.md`](return-mode-design.md) | Design of document-level search results (`return_mode`). |
| [`heading-validation.md`](heading-validation.md) | Heading-tree validation calibration report for PDF heading detection. |

## Evidence and procedures

| Page | What it covers |
|---|---|
| [`user-tests/`](user-tests/README.md) | P1–P9 black-box user-test procedures and their expected failures. |
| [`../benchmarks/README.md`](../benchmarks/README.md) | The retrieval-quality harness, its metrics, baselines, and the answerable-rate pipeline. |
| [`../CONTRIBUTING.md`](../CONTRIBUTING.md) | How to contribute, and where to file an issue. |
