"""Auth, session and browser-hardening tests for the read-only UI (#87)."""

from __future__ import annotations

from _ui_fakes import FakeSearcher, FakeState, make_config
from starlette.testclient import TestClient

from guaipeca.ui.app import create_app
from guaipeca.ui.sessions import SessionStore

BASE_URL = "http://127.0.0.1:8091"


def _client(tmp_path, *, token="secret", searcher=None, sessions=None):
    config = make_config(tmp_path)
    app = create_app(
        config,
        state=FakeState(searcher or FakeSearcher()),
        token=token,
        sessions=sessions,
        host="127.0.0.1",
    )
    return TestClient(app, base_url=BASE_URL, follow_redirects=False)


def _login(client, token):
    return client.post("/login", data={"token": token})


def _session_cookie(response):
    raw = response.headers.get("set-cookie", "")
    first = raw.split(";", 1)[0]
    name, _, value = first.partition("=")
    return name, value


def test_login_required_and_redirect(tmp_path):
    client = _client(tmp_path)
    r = client.get("/")
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_wrong_token_401_no_cookie(tmp_path):
    client = _client(tmp_path, token="MARKER-SECRET")
    r = _login(client, "wrong")
    assert r.status_code == 401
    assert "set-cookie" not in r.headers
    assert "MARKER-SECRET" not in r.text
    assert "wrong" not in r.text


def test_correct_token_sets_opaque_httponly_samesite_strict_cookie(tmp_path):
    client = _client(tmp_path, token="MARKER-SECRET")
    r = _login(client, "MARKER-SECRET")
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    raw = r.headers["set-cookie"].lower()
    assert "httponly" in raw
    assert "samesite=strict" in raw
    assert "path=/" in raw
    name, value = _session_cookie(r)
    assert name == "guaipeca_ui_session"
    assert value
    assert value != "MARKER-SECRET"
    assert "MARKER-SECRET" not in value


def test_session_works_and_logout_revokes(tmp_path):
    client = _client(tmp_path)
    r = _login(client, "secret")
    assert r.status_code == 303
    _, value = _session_cookie(r)
    assert client.get("/").status_code == 200

    r = client.post("/logout")
    assert r.status_code == 303
    assert r.headers["location"] == "/login"

    # The old id is revoked server-side, so re-presenting it does not work.
    r = client.get("/", headers={"cookie": f"guaipeca_ui_session={value}"})
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_session_store_is_per_process(tmp_path):
    first = _client(tmp_path)
    r = _login(first, "secret")
    _, value = _session_cookie(r)

    # A fresh app with its own store models a process restart.
    second = _client(tmp_path, sessions=SessionStore())
    r = second.get("/", headers={"cookie": f"guaipeca_ui_session={value}"})
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_session_expiry_with_fake_clock():
    now = [0.0]
    store = SessionStore(ttl_seconds=5, clock=lambda: now[0])
    sid = store.create()
    assert store.valid(sid)
    now[0] = 4.9
    assert store.valid(sid)
    now[0] = 5.0
    assert not store.valid(sid)
    assert not store.valid(sid)


def test_tokenless_loopback_is_open(tmp_path):
    client = _client(tmp_path, token=None)
    r = client.get("/")
    assert r.status_code == 200
    assert "Corpora" in r.text


def test_cross_origin_post_403(tmp_path):
    client = _client(tmp_path)
    r = client.post(
        "/login",
        data={"token": "secret"},
        headers={"origin": "http://evil.example"},
    )
    assert r.status_code == 403
    assert "set-cookie" not in r.headers


def test_multiple_origin_headers_403(tmp_path):
    client = _client(tmp_path)
    r = client.post(
        "/login",
        data={"token": "secret"},
        headers=[
            ("origin", "http://127.0.0.1:8091"),
            ("origin", "http://evil.example"),
        ],
    )
    assert r.status_code == 403


def test_missing_origin_allowed(tmp_path):
    client = _client(tmp_path)
    r = client.post("/login", data={"token": "secret"})
    assert r.status_code == 303


def test_sec_fetch_cross_site_403(tmp_path):
    client = _client(tmp_path)
    r = client.post(
        "/login",
        data={"token": "secret"},
        headers={"sec-fetch-site": "cross-site"},
    )
    assert r.status_code == 403


def test_opaque_origin_same_origin_post_allowed(tmp_path):
    """An opaque ``Origin: null`` with same-origin fetch metadata logs in.

    A document served with ``Referrer-Policy: no-referrer`` submits its form
    with ``Origin: null`` (captured from Android Chrome through
    ``tailscale serve``). ``urlsplit("null")`` has no scheme, so the old
    comparison refused it with 403 and every real browser was locked out
    while curl -- which sends no ``Origin`` at all -- kept passing.

    The guard that matters is ``Sec-Fetch-Site``: a cross-site submit still
    fails, which the sibling test above pins.
    """
    client = _client(tmp_path)
    r = client.post(
        "/login",
        data={"token": "secret"},
        headers={"origin": "null", "sec-fetch-site": "same-origin"},
    )
    assert r.status_code == 303


def test_opaque_origin_cross_site_403(tmp_path):
    """An opaque origin claiming cross-site is still refused."""
    client = _client(tmp_path)
    r = client.post(
        "/login",
        data={"token": "secret"},
        headers={"origin": "null", "sec-fetch-site": "cross-site"},
    )
    assert r.status_code == 403


def test_bad_host_421(tmp_path):
    client = _client(tmp_path)
    r = client.get("/", headers={"host": "evil.example"})
    assert r.status_code == 421
    assert r.text == "Invalid Host header"


def test_security_headers(tmp_path):
    client = _client(tmp_path, token=None)
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-frame-options"] == "DENY"
    # ``same-origin``, not ``no-referrer``: a document served with
    # ``no-referrer`` submits its form with an opaque ``Origin: null``, which
    # no ``form-action 'self'`` value can match, so the login form is refused
    # client-side before the request ever reaches the server. ``same-origin``
    # still sends no referrer to another origin.
    assert r.headers["referrer-policy"] == "same-origin"


def test_body_limit_413(tmp_path):
    client = _client(tmp_path)
    r = client.post(
        "/login",
        content=b"x" * (64 * 1024 + 1),
        headers={
            "origin": BASE_URL,
            "content-type": "application/x-www-form-urlencoded",
        },
    )
    assert r.status_code == 413


def test_login_rejects_other_content_types(tmp_path):
    client = _client(tmp_path)
    r = client.post(
        "/login",
        content=b'{"token": "secret"}',
        headers={
            "origin": BASE_URL,
            "content-type": "application/json",
        },
    )
    assert r.status_code == 400
    assert "Invalid login request" in r.text


def test_login_body_too_large_after_parse(tmp_path):
    """The login endpoint has its own 4 KiB cap below the 64 KiB middleware cap."""
    client = _client(tmp_path)
    r = client.post(
        "/login",
        content=b"token=" + b"x" * (4 * 1024),
        headers={
            "origin": BASE_URL,
            "content-type": "application/x-www-form-urlencoded",
        },
    )
    assert r.status_code == 413
