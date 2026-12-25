"""Starlette app for the read-only browser UI.

Only GET/HEAD pages plus the login/logout POSTs are routed. Document text is
addressed by an opaque sha256 id and resolved through the index's own document
list, so a path never appears in a URL and cannot be used to escape the corpus.
"""

from __future__ import annotations

import hashlib
import logging
import re
import urllib.parse

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.routing import Route

from ..config import GuaipecaConfig, _zone_scoped_host_error
from ..mcp_sdk.http import (
    _check_bind_exposure_and_announce,
    _HostMiddleware,
    _security_settings,
    _validate_allowed_hosts,
)
from ..uploads import manifest_status
from .security import (
    COOKIE_NAME,
    BodyLimitMiddleware,
    OriginCheckMiddleware,
    SecurityHeadersMiddleware,
    SessionAuthMiddleware,
    token_matches,
)
from .sessions import SessionStore
from .state import IndexUnavailable, UiState
from .templates import render

logger = logging.getLogger(__name__)

_DOC_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LOGIN_BODY_LIMIT = 4 * 1024


def document_id(source_path: str) -> str:
    """Opaque document id: sha256(source_path)[:32] in hex."""
    raw = str(source_path).encode("utf-8", "surrogateescape")
    return hashlib.sha256(raw).hexdigest()[:32]


def find_document(searcher, corpus: str, doc_id: str) -> str | None:
    """Resolve *doc_id* by unique membership in *corpus*; None if not exactly one."""
    if not isinstance(doc_id, str) or _DOC_ID_RE.fullmatch(doc_id) is None:
        return None
    if corpus not in searcher.corpora:
        return None
    listing = searcher.list_documents(corpus)
    if not isinstance(listing, dict) or listing.get("error"):
        return None
    matches = {
        doc["source_path"]
        for doc in listing.get("documents", [])
        if doc.get("source_path") and document_id(doc["source_path"]) == doc_id
    }
    if len(matches) != 1:
        return None
    return matches.pop()


# ---- request helpers --------------------------------------------------------


def _config(request: Request) -> GuaipecaConfig:
    return request.app.state.ui_config


def _token(request: Request) -> str | None:
    return request.app.state.ui_token


def _authenticated(request: Request) -> bool:
    return bool(_token(request))


def _searcher(request: Request):
    return request.app.state.ui_state.get_searcher()


def _not_found_page(request: Request, status_code: int = 404):
    return render(
        "error.html",
        request,
        title="Not found",
        message="The requested page does not exist.",
        authenticated=_authenticated(request),
        status_code=status_code,
    )


def _unavailable_page(request: Request):
    return render(
        "error.html",
        request,
        title="Index unavailable",
        message="The index is being rebuilt. Try again in a moment.",
        authenticated=_authenticated(request),
        status_code=503,
    )


# ---- pages ------------------------------------------------------------------


def index(request: Request):
    config = _config(request)
    try:
        searcher = _searcher(request)
    except IndexUnavailable:
        return _unavailable_page(request)

    stats = {
        entry.get("corpus"): entry
        for entry in searcher.status.get("corpora", [])
        if isinstance(entry, dict)
    }
    corpora = []
    for corpus in config.corpora:
        entry = stats.get(corpus.name, {})
        corpus_index = searcher.corpora.get(corpus.name)
        corpora.append(
            {
                "name": corpus.name,
                "path": corpus.path,
                "topic": corpus.topic,
                "total_chunks": entry.get("total_chunks", 0),
                "files_tracked": entry.get("files_tracked", 0),
                "total_vectors": entry.get("total_vectors", 0),
                "indexed_at": corpus_index.indexed_at if corpus_index else 0,
                "uploads_allowed": corpus.name in config.upload.allow,
                "replace_all": bool(config.upload.replace.get(corpus.name, False)),
            }
        )
    return render(
        "index.html",
        request,
        corpora=corpora,
        authenticated=_authenticated(request),
    )


def corpus_page(request: Request):
    name = request.path_params["corpus"]
    config = _config(request)
    try:
        searcher = _searcher(request)
    except IndexUnavailable:
        return _unavailable_page(request)
    if name not in searcher.corpora:
        raise HTTPException(status_code=404)

    listing = searcher.list_documents(name)
    if not isinstance(listing, dict) or listing.get("error"):
        raise HTTPException(status_code=404)

    documents = []
    for doc in listing.get("documents", []):
        item = dict(doc)
        item["doc_id"] = document_id(item["source_path"])
        documents.append(item)

    uploads = None
    upload_error = None
    if name in config.upload.allow:
        try:
            status = manifest_status(config, name)
        except Exception:
            logger.exception("manifest_status failed for corpus %r", name)
            upload_error = "Upload manifest status is unavailable."
        else:
            if status.get("error"):
                upload_error = str(status["error"])
            else:
                uploads = status

    corpus_cfg = config.get_corpus(name)
    return render(
        "corpus.html",
        request,
        corpus={
            "name": name,
            "path": corpus_cfg.path if corpus_cfg else "",
            "topic": corpus_cfg.topic if corpus_cfg else "",
        },
        documents=documents,
        uploads=uploads,
        upload_error=upload_error,
        authenticated=_authenticated(request),
    )


def document_page(request: Request):
    corpus = request.path_params["corpus"]
    doc_id = request.path_params["doc_id"]
    try:
        searcher = _searcher(request)
    except IndexUnavailable:
        return _unavailable_page(request)

    source_path = find_document(searcher, corpus, doc_id)
    if source_path is None:
        raise HTTPException(status_code=404)
    document = searcher.get_document(corpus, source_path)
    if not document:
        raise HTTPException(status_code=404)
    return render(
        "document.html",
        request,
        document=document,
        authenticated=_authenticated(request),
    )


def search_page(request: Request):
    config = _config(request)
    query = request.query_params.get("q", "")
    corpus = request.query_params.get("corpus") or None
    if corpus is not None and config.get_corpus(corpus) is None:
        raise HTTPException(status_code=404)

    corpus_names = [c.name for c in config.corpora]
    context = {
        "query": query,
        "corpus": corpus,
        "corpus_names": corpus_names,
        "results": [],
        "error": None,
        "authenticated": _authenticated(request),
    }
    if not query.strip():
        return render("search.html", request, **context)

    try:
        searcher = _searcher(request)
    except IndexUnavailable:
        return _unavailable_page(request)

    try:
        result = searcher.search(
            query,
            top_k=10,
            corpora=[corpus] if corpus else None,
        )
    except Exception:
        logger.exception("UI search failed")
        context["error"] = "The search could not be completed."
        return render("search.html", request, **context)

    if result.get("error"):
        context["error"] = str(result["error"])
        return render("search.html", request, **context)

    hits = []
    for hit in result.get("results", []):
        chunk = searcher.get_chunk(hit["chunk_id"]) if hit.get("chunk_id") else None
        text = chunk.get("text", "") if chunk else hit.get("summary", "")
        heading_path = (
            chunk.get("heading_path") if chunk else hit.get("heading_path")
        ) or []
        if isinstance(heading_path, str):
            heading_path = [heading_path]
        source_path = hit.get("source_path") or (chunk or {}).get("source")
        hits.append(
            {
                "score": hit.get("score", 0.0),
                "filename": hit.get("filename", ""),
                "corpus": hit.get("corpus", corpus or ""),
                "heading_path": heading_path,
                "text": text,
                "doc_url": (
                    f"/corpus/{hit.get('corpus', corpus)}/doc/"
                    f"{document_id(source_path)}"
                    if source_path
                    else ""
                ),
            }
        )
    context["results"] = hits
    return render("search.html", request, **context)


# ---- auth -------------------------------------------------------------------


def login_page(request: Request):
    if not _token(request):
        return RedirectResponse("/", status_code=303)
    return render(
        "login.html",
        request,
        error=None,
        authenticated=False,
    )


async def login_submit(request: Request):
    expected = _token(request)
    if not expected:
        return RedirectResponse("/", status_code=303)

    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return render(
            "login.html",
            request,
            error="Invalid login request.",
            authenticated=False,
            status_code=400,
        )

    body = b""
    async for chunk in request.stream():
        if len(body) + len(chunk) > _LOGIN_BODY_LIMIT:
            return render(
                "login.html",
                request,
                error="Login request is too large.",
                authenticated=False,
                status_code=413,
            )
        body += chunk
    try:
        fields = urllib.parse.parse_qs(
            body.decode("utf-8"), keep_blank_values=True
        )
    except (UnicodeDecodeError, ValueError):
        return render(
            "login.html",
            request,
            error="Invalid login request.",
            authenticated=False,
            status_code=400,
        )

    presented = fields.get("token", [""])[0]
    if not token_matches(presented, expected):
        client = request.client.host if request.client else "unknown"
        logger.warning("UI login failed from %s", client)
        return render(
            "login.html",
            request,
            error="Invalid token.",
            authenticated=False,
            status_code=401,
        )

    session_id = request.app.state.ui_sessions.create()
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        session_id,
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response


async def logout(request: Request):
    session_id = request.cookies.get(COOKIE_NAME)
    request.app.state.ui_sessions.revoke(session_id)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


# ---- app assembly -----------------------------------------------------------

ROUTES = [
    Route("/", index, methods=["GET"]),
    Route("/corpus/{corpus}", corpus_page, methods=["GET"]),
    Route("/corpus/{corpus}/doc/{doc_id}", document_page, methods=["GET"]),
    Route("/search", search_page, methods=["GET"]),
    Route("/login", login_page, methods=["GET"]),
    Route("/login", login_submit, methods=["POST"]),
    Route("/logout", logout, methods=["POST"]),
]


def _not_found(request: Request, exc):
    return _not_found_page(request, status_code=404)


def _server_error(request: Request, exc):
    logger.error("UI request failed", exc_info=exc)
    return render(
        "error.html",
        request,
        title="Server error",
        message="The request could not be completed.",
        authenticated=_authenticated(request),
        status_code=500,
    )


def create_app(
    config: GuaipecaConfig,
    *,
    state: UiState,
    token: str | None,
    sessions: SessionStore | None = None,
    host: str | None = None,
):
    """Build the UI ASGI app, wrapped in the security middleware stack."""
    bind_host = host or config.ui.host
    if isinstance(bind_host, str) and "%" in bind_host:
        from_arg = host is not None and bind_host is host
        key = "host= (overriding ui.host)" if from_arg else "ui.host"
        raise ValueError(
            _zone_scoped_host_error(bind_host, key, allowed_hosts_key="ui.allowed_hosts")
        )
    sessions = sessions if sessions is not None else SessionStore()
    allowed_hosts = _validate_allowed_hosts(
        config.ui.allowed_hosts, key="ui.allowed_hosts"
    )
    router = Starlette(
        routes=ROUTES,
        exception_handlers={404: _not_found, 500: _server_error},
    )
    router.state.ui_state = state
    router.state.ui_token = token
    router.state.ui_sessions = sessions
    router.state.ui_config = config

    inner = BodyLimitMiddleware(router)
    inner = OriginCheckMiddleware(inner)
    inner = SessionAuthMiddleware(inner, token=token, sessions=sessions)
    inner = _HostMiddleware(
        inner,
        _security_settings(bind_host, None, allowed_hosts),
    )
    app = SecurityHeadersMiddleware(inner)
    # Test/introspection helpers: the ASGI wrapper is not a Starlette instance,
    # but callers still need the route table.
    app.routes = router.routes
    app.state = router.state
    return app


def run_ui(config: GuaipecaConfig, host: str | None = None, port: int | None = None):
    """Bind and serve the UI; refuses a non-loopback bind without a token."""
    bind_host = host or config.ui.host
    if isinstance(bind_host, str) and "%" in bind_host:
        from_arg = host is not None and bind_host is host
        key = "host= (overriding ui.host)" if from_arg else "ui.host"
        raise ValueError(
            _zone_scoped_host_error(bind_host, key, allowed_hosts_key="ui.allowed_hosts")
        )
    bind_port = port if port is not None else config.ui.port
    token = config.effective_ui_auth_token

    _check_bind_exposure_and_announce(
        bind_host,
        token,
        announce=False,
        section="ui",
        env_var="GUAIPECA_UI_AUTH_TOKEN",
    )
    if not token:
        logger.warning(
            "serving the browser UI without authentication on %r (loopback "
            "only): every page is open to anything running on this machine. "
            "Set GUAIPECA_UI_AUTH_TOKEN or ui.auth_token to require a login.",
            bind_host,
        )

    state = UiState(config)
    app = create_app(config, state=state, token=token, host=bind_host)
    print(f"Guaipeca UI listening on http://{bind_host}:{bind_port}")

    import uvicorn

    uvicorn.run(app, host=bind_host, port=bind_port)
