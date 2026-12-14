#!/usr/bin/env python3
"""Operator wrapper: answerable protocol JSON <-> OpenAI-compatible chat API.

This is the Stage B command described in ``benchmarks/answerable/README.md``.
It is *not* imported by the harness, any test, or CI: the harness treats it as
an opaque command that reads one JSON request on stdin and writes one JSON
response on stdout. Keeping it in the repo makes a recorded run auditable; the
endpoint and token stay in the environment.

    ANSWERABLE_BASE_URL=https://ollama.com/v1 \
    ANSWERABLE_API_KEY=... \
    python benchmarks/answerable/operator_chat.py --model <model-id> --temperature 0

The model sees only the fields its prompt names (``query``/``context`` for the
answerer; ``query``/``gold``/``answer``/``context`` for the judge), never the
protocol metadata. The bearer token is sent only to the configured endpoint:
``ANSWERABLE_BASE_URL`` must be HTTPS unless its host is a numeric loopback
address (``127.0.0.1`` or ``[::1]``), and HTTP redirects are refused rather than
followed, because urllib would otherwise re-send ``Authorization`` to whatever
host the redirect names. A reply that only repeats a JSON example from the
prompt is refused too: a reasoning trace can quote the schema instead of
answering. Any transport, HTTP or JSON failure exits non-zero with a message on
stderr so the harness aborts instead of recording a bad verdict.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

STAGE_ANSWER = "answer"
STAGE_JUDGE = "judge"

# The keys each stage's prompt documents. Anything else in the request is
# protocol metadata and is not shown to the model.
STAGE_FIELDS = {
    STAGE_ANSWER: ("query", "context"),
    STAGE_JUDGE: ("query", "gold", "answer", "context"),
}


class EmptyReply(Exception):
    """The provider returned no usable text; worth one more attempt."""


class RedirectRefused(Exception):
    """A redirect would re-send the bearer token to another URL."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP redirect instead of following it.

    urllib's default handler re-issues the request to the redirect target and
    copies all headers except ``Content-Length``/``Content-Type``, so a
    301/302/303 from the endpoint (or from any proxy in front of it) would
    deliver ``Authorization: Bearer <key>`` to a different host, and an
    HTTPS-to-HTTP redirect would downgrade the token to clear text. A base URL
    that needs to redirect is a misconfiguration: point
    ``ANSWERABLE_BASE_URL`` at the final HTTPS endpoint.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RedirectRefused(f"HTTP {code} redirect to {newurl!r}")


# Built once: passing an HTTPRedirectHandler subclass suppresses urllib's
# default redirect handler, so every request this script makes refuses
# to follow a redirect.
# ProxyHandler({}) overrides urllib's environment-proxy default: an
# http_proxy/https_proxy/all_proxy in the operator's shell must never receive
# the bearer token, not even for a loopback endpoint.
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _NoRedirectHandler
)


def _is_loopback(host: str | None) -> bool:
    """True only for a *numeric* loopback address (127.0.0.0/8 or ::1).

    Names are deliberately not accepted, not even ``localhost``: urllib
    resolves the URL host at connect time, so a ``/etc/hosts`` entry, a
    container resolver or a rebinding answer can point a name at a
    non-loopback address after any check here has passed. A numeric literal is
    never resolved, so the address that is checked is the address that is
    dialled. An operator who needs plaintext must write ``127.0.0.1`` or
    ``[::1]`` explicitly.
    """
    if not host:
        return False
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _require_safe_base_url(base_url: str) -> None:
    """Reject a base URL that cannot carry the token safely.

    The bearer token crosses the network on every call, so the endpoint must
    be an absolute ``https://`` URL unless its host is a numeric loopback
    literal (a local proxy never touches the wire, and a literal cannot be
    re-resolved to another address). A hostname, a bare host, another scheme or
    a plaintext remote URL is a configuration error, not a transport error.
    """
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(
            "must be an absolute http:// or https:// URL, e.g. "
            "https://provider.example/v1"
        )
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise ValueError(
            "must use https:// for a non-loopback host, or http:// with a "
            "numeric loopback address such as 127.0.0.1 or [::1]; a hostname "
            "is resolved at connect time and a plaintext request to another "
            "host would send the bearer token in clear text"
        )


def _content(response: dict) -> str:
    """The assistant text, falling back to a reasoning field when needed.

    A reasoning model can spend the whole token budget thinking and return an
    empty ``content`` with the trace in ``reasoning``. The trace is only used
    when it still contains the JSON object; otherwise this is an ``EmptyReply``
    (retried, then fatal), never a silently empty answer.
    """
    try:
        choice = response["choices"][0]
    except (KeyError, IndexError, TypeError):
        raise SystemExit(
            "operator_chat: response has no choices[0]: "
            + json.dumps(response)[:400]
        )
    message = choice.get("message") or {}
    texts = []
    for key in ("content", "reasoning", "reasoning_content"):
        text = message.get(key)
        if isinstance(text, list):  # some providers return content parts
            text = "".join(
                part.get("text", "") for part in text if isinstance(part, dict)
            )
        if isinstance(text, str) and text.strip():
            texts.append(text)
    if texts and "{" in texts[0]:
        return texts[0]
    if len(texts) > 1 and "{" in texts[-1]:
        return texts[-1]
    raise EmptyReply(
        f"empty message content (finish_reason={choice.get('finish_reason')!r}); "
        f"raw message: {json.dumps(message)[:400]}"
    )


def _extract_json(text: str) -> dict:
    """Parse the model's reply as one JSON object, tolerating code fences."""
    candidates = [text.strip()]
    stripped = text.strip()
    if "```" in stripped:
        for block in stripped.split("```"):
            block = block.strip()
            if block.lower().startswith("json"):
                block = block[4:].strip()
            if block.startswith("{"):
                candidates.append(block)
    first, last = stripped.find("{"), stripped.rfind("}")
    if first != -1 and last > first:
        candidates.append(stripped[first : last + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise SystemExit(
        "operator_chat: model reply is not a JSON object: " + text[:600]
    )


def _prompt_json_objects(prompt: str) -> list[dict]:
    """Every JSON object the prompt itself contains (its schema examples).

    Prompts show the expected shape with an example such as
    ``{"answer": "<your answer>"}``. A reasoning trace can quote that example
    instead of answering, so a reply identical to one of these objects is a
    non-answer even though it parses and validates.
    """
    decoder = json.JSONDecoder()
    objects: list[dict] = []
    index = prompt.find("{")
    while index != -1:
        try:
            parsed, end = decoder.raw_decode(prompt, index)
        except json.JSONDecodeError:
            index = prompt.find("{", index + 1)
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
        index = prompt.find("{", end)
    return objects


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--http-timeout", type=float, default=240.0)
    parser.add_argument(
        "--attempts",
        type=int,
        default=3,
        help="tries per request when the provider returns nothing usable",
    )
    args = parser.parse_args(argv)

    base_url = os.environ.get("ANSWERABLE_BASE_URL", "").rstrip("/")
    api_key = os.environ.get("ANSWERABLE_API_KEY", "")
    if not base_url or not api_key:
        print(
            "operator_chat: ANSWERABLE_BASE_URL and ANSWERABLE_API_KEY must be "
            "set",
            file=sys.stderr,
        )
        return 2
    try:
        _require_safe_base_url(base_url)
    except ValueError as exc:
        print(f"operator_chat: ANSWERABLE_BASE_URL {exc}", file=sys.stderr)
        return 2

    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        print(f"operator_chat: invalid request JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(request, dict):
        print("operator_chat: request is not a JSON object", file=sys.stderr)
        return 2

    stage = request.get("stage")
    fields = STAGE_FIELDS.get(stage)
    if fields is None:
        print(f"operator_chat: unknown stage {stage!r}", file=sys.stderr)
        return 2
    prompt = request.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        print("operator_chat: request has no prompt", file=sys.stderr)
        return 2

    user_payload = {key: request[key] for key in fields if key in request}
    body = {
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "stream": False,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }
    http_request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    prompt_examples = _prompt_json_objects(prompt)
    last_error = "no attempt made"
    for attempt in range(1, max(1, args.attempts) + 1):
        try:
            with _opener.open(http_request, timeout=args.http_timeout) as response:
                raw = response.read().decode("utf-8")
        except RedirectRefused as exc:
            # Deterministic: the endpoint is misconfigured, so no retry.
            print(
                f"operator_chat: refusing to follow {exc}: the bearer token is "
                "never forwarded across a redirect, so point "
                "ANSWERABLE_BASE_URL at the final HTTPS endpoint",
                file=sys.stderr,
            )
            return 3
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:600]
            if exc.code == 429 or exc.code >= 500:
                last_error = f"HTTP {exc.code}: {detail}"
                continue
            print(f"operator_chat: HTTP {exc.code}: {detail}", file=sys.stderr)
            return 3
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"transport error: {exc}"
            continue

        try:
            payload = json.loads(raw)
            return_json = _extract_json(_content(payload))
        except (json.JSONDecodeError, EmptyReply, SystemExit) as exc:
            last_error = str(exc)
            continue
        if return_json in prompt_examples:
            # A reasoning trace that quotes the prompt's schema example used to
            # reach the harness as the answer. Retry instead of recording it.
            last_error = (
                "reply repeats a JSON example from the prompt: "
                + json.dumps(return_json, ensure_ascii=False)[:300]
            )
            continue
        print(json.dumps(return_json, ensure_ascii=False))
        return 0

    print(
        f"operator_chat: no usable reply after {args.attempts} attempt(s): "
        f"{last_error}",
        file=sys.stderr,
    )
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
