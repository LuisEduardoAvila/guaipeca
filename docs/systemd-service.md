# Running as a systemd service

For an always-on deployment on any Linux host — a Pi 5, a VM, a laptop, a server — run Guaipeca under
systemd. There is one unit for the MCP server (`guaipeca`) and an optional second one for the
read-only UI (`guaipeca-ui`). Both are installed from tracked templates: the real unit files are
gitignored and absent from a fresh clone.

## The MCP server unit

Install Guaipeca as a systemd service.

### 1. Create the service file

`guaipeca.service` is gitignored and absent from a fresh clone, so the tracked template is
the source: it carries the `CHANGEME` user placeholder and `%h`-relative paths, which is why
the real unit is not tracked.

```bash
sed -e 's|CHANGEME|'"$USER"'|g' guaipeca.service.template > /tmp/guaipeca.service
sudo cp /tmp/guaipeca.service /etc/systemd/system/guaipeca.service
sudo systemctl daemon-reload
sudo systemctl enable --now guaipeca
```

The template's `ExecStart` assumes `~/.local/bin/guaipeca`, where a `pipx install` or
`pip install --user` puts the executable — not the repo's `.venv/bin/` from Quick Start.
Install with pipx (recommended for a daemon), or edit that line to the venv path.

### 2. Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable guaipeca   # start on boot
sudo systemctl start guaipeca    # start now
```

This is a no-op if you already ran `enable --now` in step 1; it is the equivalent when you
edited the unit or copied it in by hand.

### 3. Verify

```bash
systemctl status guaipeca
curl http://127.0.0.1:8090/health
# → {"status": "ok", "server": "guaipeca", "version": "<version>"}   (the release you are running; see `guaipeca --version`)
```

### 4. Check logs

```bash
journalctl -u guaipeca -f          # follow logs
journalctl -u guaipeca --since "1 hour ago"
```

### Management

```bash
sudo systemctl stop guaipeca       # stop
sudo systemctl restart guaipeca    # restart
sudo systemctl disable guaipeca    # stop starting on boot
```

### Browser UI service

The read-only UI is a second unit with its own port and its own service file:

```bash
sed -e 's|CHANGEME|'"$USER"'|g' guaipeca-ui.service.template > /tmp/guaipeca-ui.service
sudo cp /tmp/guaipeca-ui.service /etc/systemd/system/guaipeca-ui.service
sudo systemctl daemon-reload
sudo systemctl enable --now guaipeca-ui
```

It listens on `http://127.0.0.1:8091` by default (`ui.host` / `ui.port`) and
refuses a non-loopback bind unless an effective `ui.auth_token` exists. A
loopback UI with no token is announced and open to local users; set
`GUAIPECA_UI_AUTH_TOKEN` or `ui.auth_token` to require the login form. If the
token is unset, it falls back to `server.auth_token` / `GUAIPECA_AUTH_TOKEN`, so
one shared token protects both units.

### Notes

- The service runs `guaipeca serve` with `--transport http` — stdio is not usable under
  systemd, where the unit has no stdin
- Port 8090 is bound to `127.0.0.1` by default (config `server.host`). Setting `0.0.0.0`
  exposes every route to the network and **requires `server.auth_token`** — the server
  refuses to start otherwise. To serve other machines, prefer binding to a
  Tailscale/WireGuard address rather than `0.0.0.0`; see
  [network-access-design.md](network-access-design.md). Run
  `guaipeca config validate` before restarting to see every config problem at once.
- Resource limits (`MemoryMax`, `CPUQuota`) prevent Guaipeca from starving other services on shared or low-resource hosts
- The embedding model loads at startup (~1s with fastembed/ONNX). First search/index may take slightly longer if the model needs to download
- Config changes require a restart: `sudo systemctl restart guaipeca`
- Re-index after adding files: `guaipeca --config ~/.guaipeca/guaipeca.yaml index`
