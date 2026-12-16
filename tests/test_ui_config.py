"""Config-surface tests for the browser UI section (issue #87)."""

from __future__ import annotations

import json
import logging

import pytest

from guaipeca.config import GuaipecaConfig


def _write(tmp_path, body: str) -> str:
    path = tmp_path / "guaipeca.yaml"
    path.write_text(body, encoding="utf-8")
    return str(path)


def test_ui_defaults_and_parse(tmp_path, caplog):
    """No ui section: the defaults are loopback:8091 with no token/hosts."""
    path = _write(tmp_path, "server:\n  transport: stdio\n")
    with caplog.at_level(logging.WARNING, logger="guaipeca.config"):
        cfg = GuaipecaConfig.from_yaml(path, apply_env_token=False)

    assert cfg.ui.host == "127.0.0.1"
    assert cfg.ui.port == 8091
    assert cfg.ui.auth_token is None
    assert cfg.ui.allowed_hosts is None
    assert cfg.effective_ui_auth_token is None
    assert not [
        r for r in caplog.records if "Unknown top-level config key 'ui'" in r.getMessage()
    ]


def test_ui_section_parses_and_effective_token_falls_back(tmp_path):
    path = _write(
        tmp_path,
        "server:\n  auth_token: server-secret\n"
        "ui:\n  host: 100.x.y.z\n  port: 8092\n"
        "  allowed_hosts: [host.tailnet-name.ts.net:*]\n",
    )
    cfg = GuaipecaConfig.from_yaml(path, apply_env_token=False)

    assert cfg.ui.host == "100.x.y.z"
    assert cfg.ui.port == 8092
    assert cfg.ui.allowed_hosts == ["host.tailnet-name.ts.net:*"]
    # Unset ui.auth_token falls back to the server's token.
    assert cfg.effective_ui_auth_token == "server-secret"


def test_ui_token_env_and_server_fallback(tmp_path, monkeypatch):
    """GUAIPECA_UI_AUTH_TOKEN wins; server.auth_token protects the UI too."""
    path = _write(
        tmp_path,
        "server:\n  auth_token: server-secret\n"
        "ui:\n  auth_token: ui-secret\n",
    )
    monkeypatch.delenv("GUAIPECA_UI_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("GUAIPECA_AUTH_TOKEN", "env-server-secret")
    cfg = GuaipecaConfig.from_yaml(path)
    # The server env override lands on server.auth_token; the explicit ui token
    # still wins over the fallback.
    assert cfg.server.auth_token == "env-server-secret"
    assert cfg.ui.auth_token == "ui-secret"
    assert cfg.effective_ui_auth_token == "ui-secret"

    monkeypatch.setenv("GUAIPECA_UI_AUTH_TOKEN", "env-ui-secret")
    cfg = GuaipecaConfig.from_yaml(path)
    assert cfg.ui.auth_token == "env-ui-secret"
    assert cfg.effective_ui_auth_token == "env-ui-secret"


def test_ui_falls_back_to_server_env_token(tmp_path, monkeypatch):
    path = _write(tmp_path, "server:\n  transport: stdio\n")
    monkeypatch.delenv("GUAIPECA_UI_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("GUAIPECA_AUTH_TOKEN", "env-server-secret")
    cfg = GuaipecaConfig.from_yaml(path)
    assert cfg.effective_ui_auth_token == "env-server-secret"


def test_ui_type_errors(tmp_path):
    path = _write(
        tmp_path,
        "ui:\n"
        "  host: 123\n"
        "  port: not-an-int\n"
        "  auth_token: ''\n"
        "  allowed_hosts: not-a-container\n",
    )
    cfg = GuaipecaConfig.from_yaml(path, apply_env_token=False, validate_types=False)
    errors = cfg.type_errors()

    assert any("ui.host" in e for e in errors), errors
    assert any("ui.port" in e for e in errors), errors
    assert any("ui.auth_token is empty" in e for e in errors), errors
    assert any("ui.allowed_hosts" in e for e in errors), errors
    # None of the messages may echo a secret; there is none here, but keep the
    # key names explicit so a future regression names the wrong section.
    assert not any("server." in e for e in errors if "ui." in e), errors


@pytest.mark.parametrize("token", ["sécret€", "MARKER\x01"])
def test_ui_token_portability_errors(tmp_path, token):
    path = _write(tmp_path, f"ui:\n  auth_token: {json.dumps(token)}\n")
    cfg = GuaipecaConfig.from_yaml(path, apply_env_token=False, validate_types=False)
    errors = cfg.type_errors()
    assert any("ui.auth_token" in e for e in errors), errors
    # The raw value is never echoed.
    assert not any(token in e for e in errors), errors
