"""Tests for the operator wrapper (PR #166 review, finding J1).

``benchmarks/answerable/operator_chat.py`` is a subprocess contract, so it is
exercised exactly the way the harness runs it: one JSON request on stdin, one
JSON response on stdout. Nothing here imports it.

The endpoint is never reached: a plaintext remote base URL and an HTTP
redirect are both refused before the bearer token leaves the process, and the
local servers used to prove that are loopback only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "benchmarks" / "answerable" / "operator_chat.py"

REQUEST = {
    "stage": "answer",
    "prompt": (
        "Answer the query using only the context. Return exactly one JSON "
        'object: {"answer": "<your answer>"}'
    ),
    "query": "what is it?",
    "context": "the chunk text",
}

COMPLETION = {
    "choices": [
        {"message": {"content": json.dumps({"answer": "it", "used_context": True})}}
    ]
}

# A reasoning model that exhausted its budget on the schema instead of the
# answer: empty content, and the trace quotes the prompt's example.
TEMPLATE_COMPLETION = {
    "choices": [
        {
            "message": {
                "content": "",
                "reasoning": (
                    "The prompt says to return one JSON object: "
                    '{"answer": "<your answer>"}'
                ),
            },
            "finish_reason": "length",
        }
    ]
}

# The same empty-content shape, but the trace contains a real answer.
REASONING_COMPLETION = {
    "choices": [
        {
            "message": {
                "content": "",
                "reasoning": (
                    "I read the context. "
                    '{"answer": "it", "used_context": true}'
                ),
            },
            "finish_reason": "length",
        }
    ]
}


def _run(
    base_url: str, *, attempts: int = 1, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    }
    env.update(extra_env or {})
    env["ANSWERABLE_BASE_URL"] = base_url
    env["ANSWERABLE_API_KEY"] = "test-bearer-token"
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--model",
            "test-model",
            "--attempts",
            str(attempts),
            "--http-timeout",
            "5",
        ],
        check=False,
        input=json.dumps(REQUEST),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


class _Recorder:
    """A loopback HTTP server that records every request it receives."""

    def __init__(self, handler_factory):
        self.seen: list[tuple[str, dict[str, str], bytes]] = []
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                recorder.seen.append((self.path, dict(self.headers), body))
                handler_factory(self)

            def do_GET(self):
                recorder.seen.append((self.path, dict(self.headers), b""))
                handler_factory(self)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1"


def _reply_with(payload: dict, status: int = 200):
    def factory(handler: BaseHTTPRequestHandler) -> None:
        body = json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    return factory


def test_plaintext_remote_base_url_is_refused():
    """A non-loopback http:// endpoint would leak the token in clear text."""
    result = _run("http://provider.example/v1")
    assert result.returncode == 2
    assert "must use https://" in result.stderr
    assert "test-bearer-token" not in result.stdout + result.stderr


def test_localhost_name_is_refused_because_it_resolves_at_connect_time():
    """A name can be pointed at a non-loopback address by /etc/hosts or DNS.

    ``localhost`` looks like loopback, but urllib resolves the URL host when it
    connects, so accepting the name would let a resolver send the bearer token
    in clear text after the check passed. Only numeric literals are accepted.
    """
    result = _run("http://localhost:8099/v1")
    assert result.returncode == 2
    assert "numeric loopback address" in result.stderr
    assert "test-bearer-token" not in result.stdout + result.stderr


def test_schemeless_base_url_is_refused():
    result = _run("provider.example/v1")
    assert result.returncode == 2
    assert "absolute http:// or https:// URL" in result.stderr


def _redirect_to(location: str):
    def factory(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(302)
        handler.send_header("Location", location)
        handler.end_headers()

    return factory


def test_redirect_is_refused_and_the_token_is_not_forwarded():
    """A 302 must not re-send Authorization to the redirect target."""
    with (
        _Recorder(_reply_with(COMPLETION)) as target,
        _Recorder(_redirect_to(target.url + "/chat/completions")) as origin,
    ):
        result = _run(origin.url)

    assert result.returncode == 3
    assert "refusing to follow" in result.stderr
    assert target.seen == [], "the redirect target received a request"
    headers = {key.lower() for _, hdrs, _ in origin.seen for key in hdrs}
    assert "authorization" in headers  # the token did reach the configured host


def test_environment_proxy_never_receives_the_token():
    """An operator proxy in the environment must not see the bearer token."""
    with (
        _Recorder(_reply_with(COMPLETION)) as endpoint,
        _Recorder(_reply_with(COMPLETION)) as proxy,
    ):
        result = _run(
            endpoint.url,
            extra_env={
                "http_proxy": proxy.url,
                "https_proxy": proxy.url,
                "all_proxy": proxy.url,
            },
        )

    assert result.returncode == 0, result.stderr
    assert proxy.seen == [], "the environment proxy received a request"
    assert len(endpoint.seen) == 1
    assert endpoint.seen[0][1].get("Authorization") == "Bearer test-bearer-token"


def test_loopback_http_endpoint_still_works():
    """Loopback http is allowed, and a normal reply is still parsed."""
    with _Recorder(_reply_with(COMPLETION)) as endpoint:
        result = _run(endpoint.url)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"answer": "it", "used_context": True}
    assert len(endpoint.seen) == 1
    assert endpoint.seen[0][1].get("Authorization") == "Bearer test-bearer-token"


def test_reasoning_schema_example_is_not_recorded_as_the_answer():
    """A trace that quotes the prompt template is empty, never an answer."""
    with _Recorder(_reply_with(TEMPLATE_COMPLETION)) as endpoint:
        result = _run(endpoint.url)

    assert result.returncode == 3
    assert "repeats a JSON example from the prompt" in result.stderr
    assert result.stdout.strip() == ""


def test_reasoning_fallback_still_salvages_a_real_reply():
    """Empty content with a real JSON object in the trace is still used."""
    with _Recorder(_reply_with(REASONING_COMPLETION)) as endpoint:
        result = _run(endpoint.url)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"answer": "it", "used_context": True}
    assert len(endpoint.seen) == 1
