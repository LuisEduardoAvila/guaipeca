"""CLI registration and pre-service guard tests for `guaipeca ui` (#87)."""

from __future__ import annotations

import pytest

from guaipeca import cli


def _write_config(tmp_path, body: str):
    path = tmp_path / "guaipeca.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _args(config_path, port=None):
    return type("Args", (), {"config": str(config_path), "port": port})()


def test_ui_subcommand_registered_and_port_override():
    parser = cli.build_parser()
    subparsers = next(
        action
        for action in parser._actions
        if action.dest == "command" and action.choices
    )
    assert "ui" in subparsers.choices
    ui_parser = subparsers.choices["ui"]
    assert ui_parser.get_default("func") is cli.cmd_ui
    options = {opt for action in ui_parser._actions for opt in action.option_strings}
    assert "--port" in options
    # UI is CLI-only: it must not appear in the MCP parity map.
    assert "ui" not in cli.MCP_TOOL_TO_CLI
    assert "ui" not in cli.MCP_TOOL_TO_CLI.values()


def test_ui_refuses_public_bind_before_services(tmp_path, capsys, monkeypatch):
    cfg = _write_config(
        tmp_path,
        "ui:\n  host: 0.0.0.0\n  port: 8091\n",
    )

    def boom(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("run_ui was constructed despite the bind guard")

    from guaipeca.ui import app as ui_app

    monkeypatch.setattr(ui_app, "run_ui", boom)

    with pytest.raises(SystemExit) as excinfo:
        cli.cmd_ui(_args(cfg))
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "ui.host='0.0.0.0'" in err
    assert "ui.auth_token" in err
    assert "GUAIPECA_UI_AUTH_TOKEN" in err
    assert "Traceback" not in err


def test_ui_port_override_reaches_run_ui(tmp_path, monkeypatch):
    cfg = _write_config(
        tmp_path,
        "ui:\n  host: 127.0.0.1\n  port: 8091\n",
    )
    calls = []

    from guaipeca.ui import app as ui_app

    monkeypatch.setattr(
        ui_app,
        "run_ui",
        lambda config, host=None, port=None: calls.append((config, host, port)),
    )

    cli.cmd_ui(_args(cfg, port=9999))
    assert len(calls) == 1
    config, host, port = calls[0]
    assert host == "127.0.0.1"
    assert port == 9999
    assert config.ui.port == 8091


def test_ui_server_token_fallback_allows_public_bind(tmp_path, monkeypatch):
    cfg = _write_config(
        tmp_path,
        "server:\n  auth_token: server-secret\n"
        "ui:\n  host: 100.x.y.z\n  port: 8091\n",
    )
    calls = []

    from guaipeca.ui import app as ui_app

    monkeypatch.setattr(
        ui_app,
        "run_ui",
        lambda config, host=None, port=None: calls.append((host, port)),
    )

    cli.cmd_ui(_args(cfg))
    assert calls == [("100.x.y.z", 8091)]
