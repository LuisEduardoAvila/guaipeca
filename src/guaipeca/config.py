"""Configuration loader for Guaipeca.

Loads and validates YAML config defining corpora, embedding, chunking, and server settings.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


# Encodings tried when reading a config file, in order. UTF-8 is the only
# encoding this project writes; the others exist so a file produced by another
# tool (Notepad, a Windows editor, an agent on a cp1252 default) still loads
# instead of failing with a traceback from inside PyYAML.
_CONFIG_ENCODINGS = ("utf-8-sig", "cp1252")


# Above this, server.max_body_size is a type_errors() refusal, not an advisory.
# Module scope because validate() must not warn about a value type_errors()
# already rejects; the message text interpolates this constant unchanged.
_MAX_BODY_SIZE_HINT = 1_073_741_824  # 1 GB


def _read_config_text(path: str, *, warn: bool = True) -> str:
    """Read a YAML config as text, tolerating common Windows encodings.

    UTF-8 (with or without a BOM) is read silently. Any other encoding that
    decodes cleanly produces a warning naming the encoding, the file, and how
    to fix it, because a mis-encoded config will still break other tools that
    touch the same file.

    ``warn=False`` decodes identically but logs nothing. Only callers that are
    making a *secondary* read of a file already loaded through this function
    pass it (the sample-config marker check): the user must see the encoding
    warning once per command, not once per read. The decoding cascade itself is
    never weakened - a quiet read and a loud read of the same bytes return the
    same text.

    Raises:
        ValueError: if the file cannot be decoded by any known encoding.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise ValueError(f"Cannot read config file {path}: {e}") from e

    for encoding in _CONFIG_ENCODINGS:
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if warn and encoding != "utf-8-sig":
            logger.warning(
                "Config file %s is not UTF-8; decoded as %s. Re-save it as UTF-8 "
                "to avoid problems in other tools.",
                path,
                encoding,
            )
        return text

    # Report the offset from a strict UTF-8 attempt: that is the error a user
    # is most likely to hit, and the one whose position they can act on.
    try:
        raw.decode("utf-8")
        # Unreachable: non-UTF-8 input failed above.
        raise AssertionError("decode should have failed")
    except UnicodeDecodeError as e:
        byte = raw[e.start]
        line = raw[: e.start].count(b"\n") + 1
        raise ValueError(
            f"Config file {path} is not valid UTF-8: byte 0x{byte:02x} at offset "
            f"{e.start} (line {line}). This usually means "
            "the file was saved as Windows-1252 with non-ASCII characters "
            "(smart quotes, em dashes, accented letters). Re-save it as UTF-8."
        ) from e


def corpus_name_problem(name: str) -> str | None:
    """Return why ``name`` is unusable as a corpus name, or ``None`` if valid.

    A corpus name is a single path component under ``data_dir/corpora`` and the
    prefix of every stable chunk ID (``<name>:<chunk_id>``), so a separator,
    NUL or ``:`` either escapes the data directory or corrupts ID parsing.
    ``.``/``..`` are path components in their own right and empty names have no
    path component at all.

    Deliberately not an allowlist: names containing ``-``, ``_``, spaces or
    leading dots are accepted, because nothing in the evidence says they break
    anything and rejecting them would invalidate configs already in use.
    """
    if not name:
        return "must not be empty"
    if name in (".", ".."):
        return "must not be '.' or '..'"
    if "/" in name:
        return "must not contain '/'"
    if "\\" in name:
        return "must not contain '\\\\'"
    if "\x00" in name:
        return "must not contain NUL"
    if ":" in name:
        return "must not contain ':'"
    return None


@dataclass
class CorpusConfig:
    """A single document corpus definition."""
    name: str
    path: str
    topic: str = ""
    weight: float = 1.0
    extensions: list[str] = field(default_factory=lambda: [".md", ".txt"])
    # Relevance floor for dense (cosine) hits in this corpus: keep only chunks
    # with cosine similarity >= 1 - max_distance. None (default) = no floor,
    # preserving the pre-#12 behaviour. BM25-only hits are never filtered.
    max_distance: float | None = None

    def __post_init__(self):
        # Expand ~ in path
        self.path = os.path.expanduser(self.path)
        # Normalize extensions to lowercase with leading dot; coerce None.
        # Consumers compare Path(filename).suffix.lower().
        if self.extensions is None:
            self.extensions = [".md", ".txt"]
        else:
            self.extensions = [
                (ext if ext.startswith(".") else f".{ext}").lower()
                for ext in self.extensions
            ]


@dataclass
class EmbeddingConfig:
    """Embedding model configuration."""
    model: str = "all-MiniLM-L6-v2"
    dimensions: int = 384
    cache_dir: str = "~/.guaipeca/models"
    preprocess: bool = True  # Preprocess text before embedding (heading + first 500 chars)
    cache_ttl_seconds: int = 3600  # Embedding cache TTL (1 hour)
    cache_max_entries: int = 10000  # Max embedding cache entries

    def __post_init__(self):
        self.cache_dir = os.path.expanduser(self.cache_dir)


@dataclass
class ChunkingConfig:
    """Chunking parameters."""
    max_size: int = 2000
    overlap: int = 200  # ~10% of max_size; carried between consecutive chunks
    table_aware: bool = True
    split_on_headings: bool = True


@dataclass
class IndexingConfig:
    """Indexing settings."""
    data_dir: str = "~/.guaipeca/data"
    incremental: bool = True
    max_file_size: int = 52428800  # 50MB
    exclude_dirs: list[str] = field(
        default_factory=lambda: ["node_modules", ".git", "venv", "__pycache__"]
    )

    def __post_init__(self):
        self.data_dir = os.path.expanduser(self.data_dir)


@dataclass
class SearchConfig:
    """Search configuration for hybrid BM25 + dense search."""
    # Enable BM25 hybrid search. Default true: measured better or equal on every
    # metric (recall@5, hit@1, MRR) across a 25-query golden set — see
    # tools/eval_retrieval.py. Set false to force dense-only.
    hybrid: bool = True
    bm25_weight: float = 1.0     # Weight for BM25 scores in RRF fusion
    dense_weight: float = 1.0   # Weight for dense (FAISS) scores in RRF fusion
    rrf_k: int = 60              # RRF constant (standard value from literature)
    max_chars: int = 8000        # Threshold for auto return_mode (chars)
    toc_rerank: bool = False     # Enable ToC keyword re-ranking (Phase 5)
    toc_rerank_weight: float = 0.3  # Weight for ToC re-ranking boost
    fusion_alpha: float = 0.3    # Score-vs-rank blend in normalized RRF (0=pure rank, 1=pure score)
    # Global relevance floor for dense hits. None (default) = disabled. A corpus
    # may override it with its own corpus.max_distance.
    max_distance: float | None = None


@dataclass
class UploadConfig:
    """Upload configuration for MCP file ingestion.

    Controls which corpora accept uploaded files and sets safety limits.
    Only corpora explicitly listed in allow can receive uploads.
    """
    allow: list[str] = field(default_factory=list)  # corpus names that accept uploads
    max_file_size: int = 52428800  # 50MB — same as indexing default
    allowed_extensions: list[str] = field(
        default_factory=lambda: [".md", ".txt", ".markdown", ".pdf", ".docx", ".doc",
                                 ".pptx", ".ppt", ".xlsx", ".xls", ".html", ".htm", ".csv"]
    )
    auto_index: bool = True  # index the corpus after uploading a file
    # Per-corpus replacement permission: corpus name -> bool. True allows
    # overwriting a file the server did not upload itself; absent/false
    # refuses it. Re-uploading a file the server uploaded is always allowed.
    replace: dict[str, bool] = field(default_factory=dict)

    def __post_init__(self):
        # Normalize extensions to have a leading dot and be lowercase,
        # mirroring CorpusConfig. Consumers compare Path(filename).suffix.lower().
        self.allowed_extensions = [
            (ext if ext.startswith(".") else f".{ext}").lower()
            for ext in self.allowed_extensions
        ]


@dataclass
class ServerConfig:
    """MCP server configuration."""
    # "both" does NOT run two listeners: it means stdio when launched as a
    # subprocess, HTTP when launched as a daemon (the SDK runs one server per
    # transport). "sse" was removed in the MCP SDK migration — use "http".
    transport: str = "both"  # stdio | http | both
    port: int = 8090
    host: str = "127.0.0.1"  # P1-5: default to localhost for security
    auth_token: str | None = None  # P1-5: optional Bearer token auth
    # Max HTTP request body size (bytes). Caps the streamable-HTTP/SSE request
    # bodies so a single request cannot exhaust memory. Note upload file content
    # is base64-encoded in the JSON body (~4/3 of raw size), so this must exceed
    # upload.max_file_size by ~33% or large uploads will 413 before the upload
    # tool's own size check runs. Default 70MB leaves headroom for a 50MB file.
    max_body_size: int = 73400320  # 70MB
    # Allowed browser Origin values for CORS / DNS-rebinding protection.
    # None (default) => allow only loopback origins (http/https on
    # localhost, 127.x, [::1], any port). A non-empty list => exact-match
    # allowlist. Requests with NO Origin header (curl, CLI, non-browser
    # MCP clients) are always allowed.
    allowed_origins: list[str] | None = None
    # Allowed Host header values for DNS-rebinding protection on every route.
    # Entries are exact Host header values (host and port only, no scheme; the
    # SDK compares the raw header bytes, so matching is case-sensitive). A
    # trailing ":*" matches host:port with any port, NOT the portless Host.
    # Any other "*" is rejected at startup.
    # None (default) => loopback plus a concrete bind host; a wildcard bind has
    # no Host form, so it uses the host's own interface addresses instead (a
    # startup snapshot). A non-empty list is added on top of loopback and the
    # bind host, and replaces the derived addresses on a wildcard bind.
    allowed_hosts: list[str] | None = None


@dataclass
class UiConfig:
    """Read-only browser UI configuration (``guaipeca ui``).

    A separate process from the MCP server. ``auth_token=None`` falls back to
    ``server.auth_token`` through :attr:`GuaipecaConfig.effective_ui_auth_token`;
    an explicit empty string is a type error, not "disabled".
    """
    host: str = "127.0.0.1"
    port: int = 8091
    auth_token: str | None = None
    # Exact Host header values, same syntax as server.allowed_hosts.
    allowed_hosts: list[str] | None = None


def _zone_scoped_host_error(
    host: str,
    key: str = "server.host",
    *,
    allowed_hosts_key: str | None = None,
) -> str:
    """Refusal for a bind host carrying a ``%`` suffix (issue #227).

    Any ``%`` is treated as an IPv6 zone id, not a host name: a zone is
    bind-side information and never appears in a Host header, so refusing is
    the only honest answer. The repair names a zone-less bind the kernel
    accepts (a link-local literal without a zone fails with EINVAL) and the
    ``<section>.allowed_hosts`` entry for the Host form. Shared with
    ``build_app``, ``serve`` and the UI so direct callers get the loader's
    message.
    """
    if allowed_hosts_key is None:
        allowed_hosts_key = f"{key.split('.', 1)[0]}.allowed_hosts"
    return (
        f"{key} must not carry an IPv6 zone id; got: {host!r}. "
        "Bind a reachable zone-less address (e.g. '::' with authentication "
        "configured, or a global address) and list the Host clients actually "
        f"send, e.g. '[fe80::1]' and '[fe80::1]:*', in {allowed_hosts_key}."
    )


def _auth_token_errors(token, key: str) -> list[str]:
    """Type/portability checks shared by ``server.auth_token`` and ``ui.auth_token``.

    The message texts are the server's, with only the key name interpolated:
    for ``key="server.auth_token"`` every string is byte-identical to the old
    single-section checks. A token is a secret whether it authenticates the
    MCP server or the browser UI.
    """
    errors: list[str] = []
    if token is not None and not isinstance(token, str):
        errors.append(f"{key} must be a string or null, got: {type(token).__name__}")
    # An explicitly configured but empty token is falsy, so the charset check
    # below is skipped AND _check_bearer's `if not auth_token: return True`
    # short-circuits before reading the header at all. Measured: with
    # auth_token: "" every request authenticated, including one with no
    # Authorization header. That is worse than an open server, because a
    # configured token makes it look protected. Absent/null stays the way to
    # disable auth; an empty string is a typo, not a decision.
    if isinstance(token, str) and not token.strip():
        errors.append(
            f"{key} is empty (or whitespace only). A configured "
            "token must have a value: an empty one would silently disable "
            "authentication while appearing to enable it. Remove the "
            "auth_token key entirely to run without authentication."
        )
    # Non-ASCII token carriage is client-dependent, and that is the reason
    # for this gate (#43). The comparison encodes the secret as UTF-8, so a
    # client that sends UTF-8 header bytes CAN authenticate with a secret
    # above U+00FF - this is not a hard protocol limit. But clients that
    # encode the header as latin-1 (Python's http.client, some proxies) send
    # different bytes and get a permanent silent 401, and the operator has
    # no way to tell which kind their client is. Restricting to ASCII makes
    # the token portable; anything else is a trap waiting for a client swap.
    #
    # Control characters are rejected for the same reason from the other
    # direction: they encode fine but cannot legally appear in an HTTP field
    # value, so the token could never be presented at all.
    if isinstance(token, str) and token:
        try:
            token.encode("latin-1")
        except UnicodeEncodeError:
            errors.append(
                f"{key} contains characters above U+00FF. Those "
                "only authenticate with clients that send UTF-8 header "
                "bytes; latin-1 clients would get a permanent silent 401. "
                "Use printable ASCII."
            )
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
            errors.append(
                f"{key} contains control characters, which cannot "
                "appear in an HTTP header value; such a token could never be "
                "presented. Use printable ASCII."
            )
    return errors


def _is_cwd_path(path) -> bool:
    """True when ``path`` lexically denotes the process working directory.

    ``Path("")`` is ``Path(".")``, and ``normpath`` folds every spelling of
    the current directory - ``''``, ``'   '``, ``'.'``, ``'./'``, ``'./.'``,
    ``'sub/..'``, ``' . '`` - to ``'.'``. This is the predicate every channel
    that treats such a value as a refusal must share, so ``type_errors()`` and
    ``validate()`` cannot disagree (a ``'sub/..'`` whose ``sub`` is absent is
    not a directory, so a duplicated, narrower check would print an error and
    a contradicting "does not exist" warning for the same field).

    Lexical only - no ``resolve()`` and no ``Path.cwd()`` - so config
    validity never depends on the directory the command was started in. An
    absolute path is a deliberate choice even when it happens to equal the
    CWD, and ``'..'`` names the parent, not the launch directory, so both stay
    accepted (recorded decisions for #144).
    """
    return isinstance(path, str) and os.path.normpath(path.strip()) == os.curdir


def _blank_path_errors(path, key: str) -> list[str]:
    """Refuse a configured directory that is blank or is the working directory.

    Same shape and intent as :func:`_auth_token_errors`: a blank value is a
    typo, not a request. ``Path("")`` is the process working directory, so a
    blank ``corpus.path`` makes every reader and writer - ``save_upload``,
    ``delete_upload``, ``manifest_status``, ``prune_orphans``,
    ``adopt_uploads``, ``CorpusIndex._scan_files`` and the MCP file-download
    handler - address wherever Guaipeca was started, with upload and delete
    authority over it. ``'.'``, ``'./'``, ``'./.'`` and ``'sub/..'`` are the
    same value and get their own message, because "empty" and "points at the
    launch directory" are different mistakes to fix. A whitespace-only value
    is refused as empty (and because ``mkdir`` would create a directory
    literally named that).

    This guards everything loaded through ``GuaipecaConfig.from_yaml``; the
    ``config get``/``config set`` repair path loads with
    ``validate_types=False`` and is unaffected. A hand-built
    ``GuaipecaConfig`` skips this check, exactly as it skips every other
    ``type_errors`` check.
    """
    if not isinstance(path, str):
        return []
    if not path.strip():
        return [
            (
                f"{key} is empty (or whitespace only), got: {path!r}. "
                "An empty path resolves to the process working directory, so files "
                "would be read or written wherever Guaipeca was started. "
                "Set an explicit directory."
            )
        ]
    if _is_cwd_path(path):
        return [
            (
                f"{key} is the process working directory, got: {path!r}. "
                "Files would be read or written wherever Guaipeca was started. "
                "Set a named directory, or the absolute path if you really mean it."
            )
        ]
    return []


def _build(cls, data: dict | None, *, section: str, **explicit):
    """Build a config dataclass from a YAML mapping.

    Keys that match dataclass fields are passed through; keys the YAML omits
    take the dataclass defaults, so the field declaration is the single
    source of truth for every default. Keys that match no field warn (naming
    the key and the section) instead of being dropped silently. Values in
    ``explicit`` win over the YAML and cover required fields and
    pre-validated values.
    """
    fields = {f.name for f in dataclasses.fields(cls)}
    data = data or {}
    for key in data:
        if key not in fields:
            logger.warning(
                "Unknown key %r in config section %r; ignoring it.", key, section
            )
    kwargs = {k: v for k, v in data.items() if k in fields}
    kwargs.update(explicit)
    return cls(**kwargs)


@dataclass
class GuaipecaConfig:
    """Top-level Guaipeca configuration."""
    corpora: list[CorpusConfig] = field(default_factory=list)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    chunking: ChunkingConfig = field(default_factory=ChunkingConfig)
    indexing: IndexingConfig = field(default_factory=IndexingConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    upload: UploadConfig = field(default_factory=UploadConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    config_path: str | None = None

    @classmethod
    def from_yaml(
        cls,
        path: str,
        apply_env_token: bool = True,
        *,
        validate_types: bool = True,
        transport: str | None = None,
    ) -> GuaipecaConfig:
        """Load config from a YAML file.

        ``apply_env_token`` keeps the ``GUAIPECA_AUTH_TOKEN`` environment
        override on by default. A caller that is judging the file exactly as
        written - not the running environment - passes ``False`` so a token in
        the calling shell cannot mask the token the file carries or lacks.

        ``validate_types`` is on by default, so every existing caller still
        fails with the first type error exactly as before. The config CLI passes
        ``False`` to get the loaded object and then asks
        :meth:`type_errors` for the whole list.

        ``transport`` is an effective-transport override (``serve --transport``)
        for transport-dependent checks such as the IPv6 zone refusal; other
        fields are still judged as written.
        """
        path = os.path.expanduser(path)
        text = _read_config_text(path)
        data = yaml.safe_load(text)

        if not data:
            raise ValueError(f"Empty config file: {path}")

        # Top-level keys that match no section are a typo or a key for another
        # version; warn so they are not dropped silently.
        known_sections = {"corpora", "embedding", "chunking", "indexing",
                          "server", "ui", "upload", "search"}
        for key in data:
            if key not in known_sections:
                logger.warning(
                    "Unknown top-level config key %r; ignoring it.", key
                )

        # Parse corpora
        corpora = []
        for c in data.get("corpora", []):
            corpora.append(_build(
                CorpusConfig,
                c,
                section=f"corpora[{c.get('name')!r}]",
                name=c["name"],
                path=c["path"],
            ))

        # Parse embedding
        embedding = _build(EmbeddingConfig, data.get("embedding"), section="embedding")

        # Parse chunking
        chunking = _build(ChunkingConfig, data.get("chunking"), section="chunking")

        # Parse indexing
        indexing = _build(IndexingConfig, data.get("indexing"), section="indexing")

        # Parse server
        server = _build(ServerConfig, data.get("server"), section="server")
        # Allow env var override for auth token (security best practice)
        if apply_env_token:
            env_token = os.environ.get("GUAIPECA_AUTH_TOKEN")
            if env_token:
                server.auth_token = env_token

        # Parse the browser UI section. It is a separate process from the MCP
        # server, so it has its own host/port/token and Host allowlist. The
        # env override is applied the same way as the server token; leaving
        # ui.auth_token unset falls back to server.auth_token.
        ui = _build(UiConfig, data.get("ui"), section="ui")
        if apply_env_token:
            env_ui_token = os.environ.get("GUAIPECA_UI_AUTH_TOKEN")
            if env_ui_token:
                ui.auth_token = env_ui_token

        # Parse upload. Type-shaped checks for allow, max_file_size and replace
        # live in type_errors(), not here: `config validate` must be able to
        # aggregate an upload error with errors in other sections, and
        # `config get` must still load a file `config set` is repairing. The
        # raw values are passed through so type_errors() can name them.
        upl = data.get("upload") or {}
        replace = upl.get("replace")
        if replace is None:
            replace = {}
        if isinstance(replace, dict):
            # Keys become strings exactly as before; a non-boolean value is left
            # untouched for type_errors() to report.
            replace = {str(name): flag for name, flag in replace.items()}
        upload = _build(
            UploadConfig,
            {**upl, "replace": replace},
            section="upload",
        )

        # Parse search
        search = _build(SearchConfig, data.get("search"), section="search")

        config = cls(
            corpora=corpora,
            embedding=embedding,
            chunking=chunking,
            indexing=indexing,
            server=server,
            ui=ui,
            upload=upload,
            search=search,
            config_path=path,
        )

        # P2-6: Validate config value types
        if validate_types:
            config._validate_types(transport)

        return config

    def _validate_types(self, transport: str | None = None) -> None:
        """Raise the first type/limit violation reported by :meth:`type_errors`.

        Every message text is unchanged from the old raise path. The first
        *surfaced* message can differ from it only when a file fails both an
        upload check and an earlier-section check: the upload checks now live
        in :meth:`type_errors` instead of running eagerly in ``from_yaml``, so
        the section error sorts first. That move is deliberate - it is what lets
        ``config validate`` aggregate and ``config get`` still load the file.
        """
        errors = self.type_errors(transport)
        if errors:
            raise ValueError(errors[0])

    def type_errors(self, transport: str | None = None) -> list[str]:
        """Return every type/limit violation, in a stable, documented order.

        Every message that existed before is identical to the string the old
        single-raise code produced. The first *surfaced* message can differ from
        the old raise path in one case only: a file that fails both an upload
        check (``allow``/``max_file_size``/``replace``) and an earlier-section
        check reports the earlier section first, because those upload checks
        moved here from ``from_yaml`` so ``config validate`` can aggregate them
        and ``config get`` can still load a file ``config set`` is repairing.

        ``transport`` overrides ``server.transport`` for transport-dependent
        checks, matching the process ``serve --transport`` would start.

        Dependent checks are guarded so one bad value cannot hide the others
        behind a ``TypeError``/``AttributeError``.
        """
        errors: list[str] = []

        # Corpus names must be strings: they key the per-corpus index and the
        # upload allow/replace maps, and an unhashable name (a YAML list or
        # mapping) crashed duplicate detection in validate() with TypeError.
        for index, c in enumerate(self.corpora):
            if not isinstance(c.name, str):
                errors.append(
                    f"corpora[{index}].name must be a string, "
                    f"got: {type(c.name).__name__}"
                )
            else:
                # The name becomes a path component and a chunk-ID prefix.
                problem = corpus_name_problem(c.name)
                if problem is not None:
                    errors.append(
                        f"corpora[{index}].name {problem}, got: {c.name!r}"
                    )
            # Anchored to the index, not the name: the name itself may be
            # invalid (or unhashable), and corpora[N].path is the field the
            # operator has to edit.
            errors.extend(_blank_path_errors(c.path, f"corpora[{index}].path"))
            # Corpus weights must be numeric and non-negative
            if isinstance(c.weight, bool) or not isinstance(c.weight, (int, float)):
                errors.append(
                    f"Corpus '{c.name}' weight must be a number, got: {type(c.weight).__name__}"
                )
            elif c.weight < 0:
                errors.append(
                    f"Corpus '{c.name}' weight must be >= 0, got: {c.weight}"
                )
            if c.max_distance is not None and (
                isinstance(c.max_distance, bool)
                or not isinstance(c.max_distance, (int, float))
                or c.max_distance < 0
            ):
                errors.append(
                    f"corpora[{c.name}].max_distance must be null or a number >= 0 "
                    f"(1 - cosine similarity), got: {c.max_distance!r}"
                )

        # Chunking config. The two comparisons below only run when both values
        # are already known to be integers; otherwise the old code would have
        # raised on the type check above before reaching them.
        max_size_ok = (
            isinstance(self.chunking.max_size, int)
            and not isinstance(self.chunking.max_size, bool)
            and self.chunking.max_size >= 1
        )
        overlap_ok = (
            isinstance(self.chunking.overlap, int)
            and not isinstance(self.chunking.overlap, bool)
            and self.chunking.overlap >= 0
        )
        if not max_size_ok:
            errors.append(f"chunking.max_size must be a positive integer, got: {self.chunking.max_size!r}")
        if not overlap_ok:
            errors.append(f"chunking.overlap must be a non-negative integer, got: {self.chunking.overlap!r}")
        if max_size_ok and overlap_ok:
            if self.chunking.overlap >= self.chunking.max_size:
                errors.append(
                    f"chunking.overlap ({self.chunking.overlap}) must be less than "
                    f"chunking.max_size ({self.chunking.max_size})"
                )
            # A chunk that starts almost where the previous one ended advances
            # about one byte per chunk: the index grows quadratically and retrieval
            # returns near-duplicates. Half the window is the documented ceiling
            # for a carried overlap; equality is accepted.
            elif self.chunking.overlap > self.chunking.max_size // 2:
                errors.append(
                    f"chunking.overlap ({self.chunking.overlap}) must be at most "
                    f"half of chunking.max_size ({self.chunking.max_size}); a "
                    f"near-max overlap advances about one byte per chunk"
                )

        # Indexing config
        errors.extend(_blank_path_errors(self.indexing.data_dir, "indexing.data_dir"))
        if not isinstance(self.indexing.max_file_size, int) or isinstance(self.indexing.max_file_size, bool) or self.indexing.max_file_size < 1:
            errors.append(f"indexing.max_file_size must be a positive integer, got: {self.indexing.max_file_size!r}")

        # Upload config. These checks used to run eagerly in from_yaml, which
        # aborted the rest of the file; keeping them here lets `config
        # validate` aggregate them and lets `config get` still load the file.
        # Messages are unchanged, including the indexed allow entry.
        allow = self.upload.allow
        if not isinstance(allow, list):
            errors.append(
                f"upload.allow must be a list of corpus names (strings), "
                f"got: {allow!r}"
            )
        else:
            for index, entry in enumerate(allow):
                if not isinstance(entry, str):
                    errors.append(
                        f"upload.allow[{index}] must be a string, "
                        f"got {entry!r}"
                    )
        if not isinstance(self.upload.max_file_size, int) or isinstance(self.upload.max_file_size, bool) or self.upload.max_file_size < 1:
            errors.append(
                f"upload.max_file_size must be a positive integer, "
                f"got: {self.upload.max_file_size!r}"
            )
        if not isinstance(self.upload.auto_index, bool):
            errors.append(f"upload.auto_index must be a boolean, got: {type(self.upload.auto_index).__name__}")
        # Require real booleans. bool() would turn the string "false" and the
        # string "0" into True, silently granting overwrite authority the
        # operator wrote as false - so a coerced value is an error, not a
        # convenience.
        replace = self.upload.replace
        if not isinstance(replace, dict):
            errors.append(
                f"upload.replace must be a mapping of corpus name to boolean, "
                f"got: {replace!r}"
            )
        else:
            for name, flag in replace.items():
                if not isinstance(flag, bool):
                    errors.append(
                        f"upload.replace[{name!r}] must be true or false, "
                        f"got: {flag!r}. Quote-free booleans only - the string "
                        f"\"false\" reads as true and would enable overwriting."
                    )

        # Embedding config
        if not isinstance(self.embedding.dimensions, int) or isinstance(self.embedding.dimensions, bool) or self.embedding.dimensions < 1:
            errors.append(f"embedding.dimensions must be a positive integer, got: {self.embedding.dimensions!r}")

        # Server config
        if not isinstance(self.server.port, int) or isinstance(self.server.port, bool) or self.server.port < 1 or self.server.port > 65535:
            errors.append(f"server.port must be an integer 1-65535, got: {self.server.port!r}")
        # host was previously unchecked: an int crashed the bind guard with
        # AttributeError, and null was misreported as an unauthenticated public
        # bind. The loader rejects both here; build_app() rejects a non-string
        # host again, because a direct caller or from_yaml(validate_types=False)
        # never passes through this method (issue #135).
        if not isinstance(self.server.host, str):
            errors.append(f"server.host must be a string, got: {type(self.server.host).__name__}")
        elif "%" in self.server.host and (transport or self.server.transport) != "stdio":
            # #227: any '%' is treated as a zone id, not a host name. transport:
            # stdio never binds server.host (host-gate-scope), so it is exempt;
            # a --transport override decides the process that actually runs.
            errors.append(_zone_scoped_host_error(self.server.host))
        errors.extend(_auth_token_errors(self.server.auth_token, "server.auth_token"))
        body_ok = (
            isinstance(self.server.max_body_size, int)
            and not isinstance(self.server.max_body_size, bool)
            and self.server.max_body_size >= 1
        )
        if not body_ok:
            errors.append(f"server.max_body_size must be a positive integer, got: {self.server.max_body_size!r}")
        else:
            if self.server.max_body_size > _MAX_BODY_SIZE_HINT:
                errors.append(
                    f"server.max_body_size ({self.server.max_body_size}) exceeds "
                    f"the recommended maximum of {_MAX_BODY_SIZE_HINT} bytes (1 GB). "
                    f"This is unsafe on hosts with limited memory."
                )
        if self.server.transport == "sse":
            errors.append(
                "server.transport is 'sse', but the legacy SSE transport was removed in the "
                "MCP SDK migration. Use 'http' instead: it serves POST /mcp for both protocol "
                "eras. Valid values: 'stdio', 'http', 'both'."
            )
        elif self.server.transport not in ("stdio", "http", "both"):
            errors.append(
                f"server.transport must be one of 'stdio', 'http', 'both', got: "
                f"{self.server.transport!r}"
            )
        if self.server.allowed_origins is not None and (
            not isinstance(self.server.allowed_origins, list)
            or not all(isinstance(o, str) for o in self.server.allowed_origins)
        ):
            errors.append(
                f"server.allowed_origins must be a list of strings or null, got: "
                f"{self.server.allowed_origins!r}"
            )
        if self.server.allowed_hosts is not None and (
            not isinstance(self.server.allowed_hosts, list)
            or not all(isinstance(h, str) for h in self.server.allowed_hosts)
        ):
            errors.append(
                f"server.allowed_hosts must be a list of strings or null, got: "
                f"{self.server.allowed_hosts!r}"
            )

        # Browser UI config. The UI binds its own socket regardless of
        # server.transport, so its fields are checked here like the server's.
        if not isinstance(self.ui.host, str):
            errors.append(f"ui.host must be a string, got: {type(self.ui.host).__name__}")
        elif "%" in self.ui.host:
            errors.append(_zone_scoped_host_error(self.ui.host, "ui.host"))
        if (not isinstance(self.ui.port, int) or isinstance(self.ui.port, bool)
                or self.ui.port < 1 or self.ui.port > 65535):
            errors.append(f"ui.port must be an integer 1-65535, got: {self.ui.port!r}")
        errors.extend(_auth_token_errors(self.ui.auth_token, "ui.auth_token"))
        if self.ui.allowed_hosts is not None and (
            not isinstance(self.ui.allowed_hosts, list)
            or not all(isinstance(h, str) for h in self.ui.allowed_hosts)
        ):
            errors.append(
                f"ui.allowed_hosts must be a list of strings or null, got: "
                f"{self.ui.allowed_hosts!r}"
            )

        # Search config
        if not isinstance(self.search.hybrid, bool):
            errors.append(f"search.hybrid must be a boolean, got: {type(self.search.hybrid).__name__}")
        if not isinstance(self.search.toc_rerank, bool):
            errors.append(f"search.toc_rerank must be a boolean, got: {type(self.search.toc_rerank).__name__}")
        if not isinstance(self.search.toc_rerank_weight, (int, float)) or isinstance(self.search.toc_rerank_weight, bool) or self.search.toc_rerank_weight < 0:
            errors.append(
                f"search.toc_rerank_weight must be a non-negative number, got: {self.search.toc_rerank_weight!r}"
            )
        if not isinstance(self.search.fusion_alpha, (int, float)) or isinstance(self.search.fusion_alpha, bool) or not (0.0 <= self.search.fusion_alpha <= 1.0):
            errors.append(
                f"search.fusion_alpha must be a number in [0, 1], "
                f"got: {self.search.fusion_alpha!r}"
            )
        if not isinstance(self.search.bm25_weight, (int, float)) or isinstance(self.search.bm25_weight, bool) or self.search.bm25_weight < 0:
            errors.append(f"search.bm25_weight must be a non-negative number, got: {self.search.bm25_weight!r}")
        if not isinstance(self.search.dense_weight, (int, float)) or isinstance(self.search.dense_weight, bool) or self.search.dense_weight < 0:
            errors.append(f"search.dense_weight must be a non-negative number, got: {self.search.dense_weight!r}")
        if not isinstance(self.search.rrf_k, int) or isinstance(self.search.rrf_k, bool) or self.search.rrf_k < 1:
            errors.append(f"search.rrf_k must be a positive integer, got: {self.search.rrf_k!r}")
        if not isinstance(self.search.max_chars, int) or isinstance(self.search.max_chars, bool) or self.search.max_chars < 1:
            errors.append(f"search.max_chars must be a positive integer, got: {self.search.max_chars!r}")
        if self.search.max_distance is not None and (
            isinstance(self.search.max_distance, bool)
            or not isinstance(self.search.max_distance, (int, float))
            or self.search.max_distance < 0
        ):
            errors.append(
                "search.max_distance must be null or a number >= 0 "
                f"(1 - cosine similarity), got: {self.search.max_distance!r}"
            )
        # The old tail re-checked toc_rerank_weight, fusion_alpha, and
        # toc_rerank after the checks above. Each duplicate was unreachable: the
        # value had already been rejected by a strictly stronger check, so it is
        # omitted here rather than reporting the same field twice.

        return errors

    def get_corpus(self, name: str) -> CorpusConfig | None:
        """Find a corpus by name."""
        for c in self.corpora:
            if c.name == name:
                return c
        return None

    def validate(self) -> list[str]:
        """Validate config and return list of advisory warnings.

        Covers duplicate corpus names, missing corpus paths, an
        ``upload.allowed_extensions`` entry no corpus in ``upload.allow``
        scans, and a ``server.max_body_size`` above 100 MB.
        """
        warnings = []
        seen_names = set()
        for c in self.corpora:
            # A non-string name (a YAML list or mapping) is reported by
            # type_errors(); it is also unhashable, so never use it as a set
            # key here. `config validate` called this outside a handler and
            # died with `TypeError: unhashable type` instead of one Error line.
            if isinstance(c.name, str):
                if c.name in seen_names:
                    warnings.append(f"Duplicate corpus name: {c.name}")
                seen_names.add(c.name)
            # type_errors() refuses a blank path or one that is the working
            # directory; the "does not exist" text would contradict it
            # (os.path.isdir('') is False for the CWD, and 'sub/..' is not a
            # directory when 'sub' is absent). Shared predicate, so the two
            # channels cannot drift apart. Same rule as the max_body_size
            # advisory below: a field with an error is not also warned about.
            if _is_cwd_path(c.path):
                continue
            if not os.path.isdir(c.path):
                warnings.append(f"Corpus path does not exist: {c.path} ({c.name})")
        # Advisory, not a refusal: an extension the upload surface accepts but
        # no upload-enabled corpus scans is accepted by the API and then
        # stepped over by the indexer, so the document sits on disk and is
        # searchable nowhere. One line per extension, naming the corpora the
        # extension would have to be scanned by. `upload.allow` naming no
        # corpus — and a non-list value, which type_errors() refuses and which
        # would make `name in allow` a substring test — leaves nothing to
        # compare against, so the rule stays silent there rather than warning
        # about the whole upload list. Same rule as the path check above: a
        # field with an error is not also warned about.
        if isinstance(self.upload.allow, list):
            upload_corpora = [
                c
                for c in self.corpora
                if isinstance(c.name, str) and c.name in self.upload.allow
            ]
            if upload_corpora:
                scanned = {ext for c in upload_corpora for ext in c.extensions}
                names = ", ".join(c.name for c in upload_corpora)
                for ext in self.upload.allowed_extensions:
                    if ext not in scanned:
                        warnings.append(
                            f"upload.allowed_extensions includes {ext!r}, "
                            f"which no upload-enabled corpus scans ({names})"
                        )
        # Advisory, not a refusal: a cap above 100 MB is memory pressure on a
        # constrained host, but it is the operator's call. It lives here rather
        # than in type_errors() so `config validate` (and `_load_config`) print
        # it as a `Warning:` line instead of a timestamped log record. A
        # non-integer value is type_errors()' error, and a value above the 1 GB
        # ceiling is its error too, so neither also warns here.
        size = self.server.max_body_size
        if (
            isinstance(size, int)
            and not isinstance(size, bool)
            and 100 * 1024 * 1024 < size <= _MAX_BODY_SIZE_HINT
        ):
            warnings.append(
                f"server.max_body_size is {size} bytes "
                f"({size / (1024 * 1024):.1f} MB); consider keeping it "
                f"below 100 MB to avoid memory pressure on resource-constrained hosts"
            )
        return warnings

    @property
    def data_dir(self) -> Path:
        """Corpora data directory."""
        return Path(self.indexing.data_dir) / "corpora"

    @property
    def effective_ui_auth_token(self) -> str | None:
        """The token the browser UI will require.

        ``ui.auth_token`` wins when it is not None; otherwise the UI falls back
        to ``server.auth_token`` (and therefore ``GUAIPECA_AUTH_TOKEN``), so the
        common single-token deployment keeps working. An explicit empty string
        is a type error, never "disabled": None is the only way to unset.
        """
        return self.ui.auth_token if self.ui.auth_token is not None else self.server.auth_token