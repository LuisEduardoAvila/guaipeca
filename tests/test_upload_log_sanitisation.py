"""Client filenames with terminal control bytes must stay inert in logs (#235)."""

from __future__ import annotations

import logging
import os

import pytest

from guaipeca.config import CorpusConfig, GuaipecaConfig, UploadConfig
from guaipeca.uploads import delete_upload, save_upload


def _config(tmp_path) -> GuaipecaConfig:
    return GuaipecaConfig(
        corpora=[CorpusConfig(name="demo", path=str(tmp_path), extensions=[".txt"])],
        upload=UploadConfig(
            allow=["demo"],
            allowed_extensions=[".txt"],
            max_file_size=1024,
        ),
    )


def _has_raw_control(text: str) -> bool:
    return any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in text)


def _upload_messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "guaipeca.uploads"]


@pytest.mark.parametrize("control", ["\x1b", "\x07", "\x7f", "\x9b"])
def test_upload_log_escapes_control_bytes_and_keeps_disk_name(tmp_path, caplog, control):
    config = _config(tmp_path)
    name = f"evil{control}[31mred.txt"
    with caplog.at_level(logging.DEBUG, logger="guaipeca.uploads"):
        result = save_upload(config, "demo", name, b"hello", do_index=False)

    assert result["saved"] is True
    messages = _upload_messages(caplog)
    assert any("Uploaded " in m for m in messages), messages
    assert all(not _has_raw_control(m) for m in messages), messages
    assert f"\\x{ord(control):02x}" in "\n".join(messages)
    assert os.fsencode(name) in os.listdir(os.fsencode(tmp_path))


def test_plain_upload_log_is_unchanged(tmp_path, caplog):
    config = _config(tmp_path)
    with caplog.at_level(logging.INFO, logger="guaipeca.uploads"):
        result = save_upload(config, "demo", "report.txt", b"hello", do_index=False)

    assert result["saved"] is True
    assert _upload_messages(caplog) == ["Uploaded report.txt to corpus 'demo' (5 bytes)"]


def test_upload_drift_and_umask_logs_escape_control_bytes(tmp_path, caplog, monkeypatch):
    config = _config(tmp_path)
    name = "evil\x1b[31mred\x07.txt"
    save_upload(config, "demo", name, b"hello", do_index=False)
    (tmp_path / name).write_bytes(b"changed")

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="guaipeca.uploads"):
        monkeypatch.delattr(os, "umask")
        result = save_upload(config, "demo", name, b"new", do_index=False)

    assert result["saved"] is True
    messages = _upload_messages(caplog)
    assert any("overwrites a drifted file" in m for m in messages), messages
    assert any("keeps mkstemp's 0600 mode" in m for m in messages), messages
    assert all(not _has_raw_control(m) for m in messages), messages
    assert all("\\x1b" in m and "\\x07" in m for m in messages), messages


def test_delete_log_escapes_control_bytes(tmp_path, caplog):
    config = _config(tmp_path)
    name = "evil\x1b[31mred\x07.txt"
    save_upload(config, "demo", name, b"hello", do_index=False)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="guaipeca.uploads"):
        result = delete_upload(config, "demo", name, do_index=False)

    assert result["deleted"] is True
    messages = _upload_messages(caplog)
    assert messages == ["Deleted evil\\x1b[31mred\\x07.txt from corpus 'demo' (5 bytes)"]
    assert all(not _has_raw_control(m) for m in messages), messages


def test_delete_error_log_escapes_control_bytes(tmp_path, caplog, monkeypatch):
    config = _config(tmp_path)
    name = "evil\x1b[31mred\x07.txt"
    save_upload(config, "demo", name, b"hello", do_index=False)

    def fail_unlink(path):
        raise OSError(f"cannot remove {path}")

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="guaipeca.uploads"):
        monkeypatch.setattr("guaipeca.uploads.os.unlink", fail_unlink)
        result = delete_upload(config, "demo", name, do_index=False)

    assert "error" in result
    messages = _upload_messages(caplog)
    assert any("Failed to delete" in m for m in messages), messages
    assert all(not _has_raw_control(m) for m in messages), messages
