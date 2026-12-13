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
protocol metadata. Any transport, HTTP or JSON failure exits non-zero with a
message on stderr so the harness aborts instead of recording a bad verdict.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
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
    last_error = "no attempt made"
    for attempt in range(1, max(1, args.attempts) + 1):
        try:
            with urllib.request.urlopen(
                http_request, timeout=args.http_timeout
            ) as response:
                raw = response.read().decode("utf-8")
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
