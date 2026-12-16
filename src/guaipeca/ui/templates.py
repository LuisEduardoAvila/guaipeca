"""Jinja2 templates for the read-only UI.

Templates live as strings so there is no package-data to forget in a wheel.
Autoescaping is on by default and no template uses ``|safe``; a test asserts
both. There is no JavaScript.
"""

from __future__ import annotations

from datetime import UTC, datetime

from jinja2 import DictLoader, Environment
from starlette.responses import HTMLResponse

_BASE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Guaipeca{% endblock %}</title>
<style>
body { font-family: system-ui, sans-serif; margin: 0; color: #1f2328; background: #f6f8fa; }
header { display: flex; gap: 1rem; align-items: center; padding: .75rem 1.25rem;
         background: #24292f; color: #fff; }
header a { color: #fff; text-decoration: none; font-weight: 600; }
header form { margin: 0 0 0 auto; }
header button { background: #57606a; color: #fff; border: 0; padding: .35rem .7rem;
                border-radius: 4px; cursor: pointer; }
main { max-width: 70rem; margin: 1.5rem auto; padding: 0 1.25rem; }
table { border-collapse: collapse; width: 100%; background: #fff; margin: .75rem 0 1.5rem; }
th, td { border: 1px solid #d0d7de; padding: .4rem .55rem; text-align: left;
         vertical-align: top; }
th { background: #eaeef2; }
pre { background: #fff; border: 1px solid #d0d7de; padding: 1rem; overflow-x: auto;
      white-space: pre-wrap; }
.error { color: #b42318; background: #fff; border: 1px solid #f1aeb5;
         padding: .6rem .8rem; margin: .75rem 0; }
.muted { color: #57606a; }
form.search { display: flex; gap: .5rem; margin: 1rem 0; }
form.search input[type=text] { flex: 1; padding: .45rem; }
input, button { font: inherit; }
</style>
</head>
<body>
<header>
  <a href="/">Guaipeca</a>
  <a href="/search">Search</a>
  {% if authenticated %}<form method="post" action="/logout"><button type="submit">
    Log out</button></form>{% endif %}
</header>
<main>
{% block content %}{% endblock %}
</main>
</body>
</html>
"""

_INDEX = """{% extends "base.html" %}
{% block title %}Corpora · Guaipeca{% endblock %}
{% block content %}
<h1>Corpora</h1>
{% if corpora %}
<table>
  <thead>
    <tr><th>Corpus</th><th>Path</th><th>Topic</th><th>Chunks</th><th>Files</th>
        <th>Vectors</th><th>Indexed at</th><th>Uploads</th></tr>
  </thead>
  <tbody>
  {% for corpus in corpora %}
    <tr>
      <td><a href="/corpus/{{ corpus.name }}">{{ corpus.name }}</a></td>
      <td>{{ corpus.path }}</td>
      <td>{{ corpus.topic }}</td>
      <td>{{ corpus.total_chunks }}</td>
      <td>{{ corpus.files_tracked }}</td>
      <td>{{ corpus.total_vectors }}</td>
      <td>{{ corpus.indexed_at|ts }}</td>
      <td>
        {% if corpus.uploads_allowed %}
          allowed
          {% if corpus.replace_all %}(replace all){% else %}(no replace-all){% endif %}
        {% else %}
          not allowed
        {% endif %}
      </td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="muted">No corpora are configured.</p>
{% endif %}
{% endblock %}
"""

_CORPUS = """{% extends "base.html" %}
{% block title %}{{ corpus.name }} · Guaipeca{% endblock %}
{% block content %}
<h1>{{ corpus.name }}</h1>
<p><a href="/">All corpora</a> ·
   <a href="/search?corpus={{ corpus.name }}">Search this corpus</a></p>
{% if upload_error %}<div class="error">{{ upload_error }}</div>{% endif %}
{% if uploads %}
<h2>Uploads</h2>
<p>Tracked: {{ uploads.tracked }} · Drifted: {{ uploads.drifted|length }} ·
   Orphans: {{ uploads.orphan_files|length }} · Missing: {{ uploads.missing_files|length }}</p>
{% if uploads.drifted %}
<table>
  <thead><tr><th>Drifted file</th><th>Expected</th><th>Actual</th></tr></thead>
  <tbody>
  {% for entry in uploads.drifted %}
    <tr><td>{{ entry.filename }}</td><td>{{ entry.expected }}</td><td>{{ entry.actual }}</td></tr>
  {% endfor %}
  </tbody>
</table>
{% endif %}
{% if uploads.orphan_files %}
<p>Orphans: {{ uploads.orphan_files|join(", ") }}</p>
{% endif %}
{% if uploads.missing_files %}
<p>Missing: {{ uploads.missing_files|join(", ") }}</p>
{% endif %}
{% endif %}
<h2>Documents</h2>
{% if documents %}
<table>
  <thead><tr><th>File</th><th>Chunks</th><th>Size</th><th>Last indexed</th>
             <th>Source</th></tr></thead>
  <tbody>
  {% for doc in documents %}
    <tr>
      <td><a href="/corpus/{{ corpus.name }}/doc/{{ doc.doc_id }}">{{ doc.filename }}</a></td>
      <td>{{ doc.chunk_count }}</td>
      <td>{{ doc.file_size|filesize }}</td>
      <td>{{ doc.last_indexed|ts }}</td>
      <td>{{ doc.source_path }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="muted">No indexed documents.</p>
{% endif %}
{% endblock %}
"""

_DOCUMENT = """{% extends "base.html" %}
{% block title %}{{ document.filename }} · Guaipeca{% endblock %}
{% block content %}
<h1>{{ document.filename }}</h1>
<p><a href="/corpus/{{ document.corpus }}">{{ document.corpus }}</a> ·
   {{ document.file_size|filesize }} · {{ document.chunk_count }} chunks</p>
<p class="muted">{{ document.source_path }}</p>
<pre>{{ document.text }}</pre>
{% endblock %}
"""

_SEARCH = """{% extends "base.html" %}
{% block title %}Search · Guaipeca{% endblock %}
{% block content %}
<h1>Search</h1>
<form class="search" method="get" action="/search">
  <input type="text" name="q" value="{{ query }}" placeholder="Search indexed documents">
  <select name="corpus">
    <option value="">All corpora</option>
    {% for name in corpus_names %}
      <option value="{{ name }}"{% if name == corpus %} selected{% endif %}>{{ name }}</option>
    {% endfor %}
  </select>
  <button type="submit">Search</button>
</form>
{% if error %}<div class="error">{{ error }}</div>{% endif %}
{% if query %}
  {% if results %}
  <table>
    <thead><tr><th>Score</th><th>File / heading</th><th>Text</th></tr></thead>
    <tbody>
    {% for hit in results %}
      <tr>
        <td>{{ "%.4f"|format(hit.score) }}</td>
        <td>
          <a href="{{ hit.doc_url }}">{{ hit.filename }}</a><br>
          <span class="muted">{{ hit.heading_path|join(" › ") }}</span>
        </td>
        <td>{{ hit.text }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="muted">No results.</p>
  {% endif %}
{% endif %}
{% endblock %}
"""

_LOGIN = """{% extends "base.html" %}
{% block title %}Log in · Guaipeca{% endblock %}
{% block content %}
<h1>Log in</h1>
<p>Enter the shared UI token.</p>
{% if error %}<div class="error">{{ error }}</div>{% endif %}
<form method="post" action="/login">
  <input type="password" name="token" autocomplete="current-password" autofocus>
  <button type="submit">Log in</button>
</form>
{% endblock %}
"""

_ERROR = """{% extends "base.html" %}
{% block title %}{{ title }} · Guaipeca{% endblock %}
{% block content %}
<h1>{{ title }}</h1>
<div class="error">{{ message }}</div>
<p><a href="/">Back to corpora</a></p>
{% endblock %}
"""

_TEMPLATES = {
    "base.html": _BASE,
    "index.html": _INDEX,
    "corpus.html": _CORPUS,
    "document.html": _DOCUMENT,
    "search.html": _SEARCH,
    "login.html": _LOGIN,
    "error.html": _ERROR,
}

environment = Environment(
    autoescape=True,
    loader=DictLoader(_TEMPLATES),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _ts(value) -> str:
    """Render a UNIX timestamp in UTC; 0/None is "never"."""
    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return "never"
    if stamp <= 0:
        return "never"
    return datetime.fromtimestamp(stamp, tz=UTC).strftime(
        "%Y-%m-%d %H:%M UTC"
    )


def _filesize(value) -> str:
    """Render bytes as a short human-readable size."""
    try:
        size = int(value)
    except (TypeError, ValueError):
        return "unknown"
    if size < 1024:
        return f"{size} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        size /= 1024.0
        if size < 1024.0:
            return f"{size:.1f} {unit}"
    return f"{size:.1f} PiB"


environment.filters["ts"] = _ts
environment.filters["filesize"] = _filesize


def render(name: str, request, *, status_code: int = 200, **context) -> HTMLResponse:
    """Render *name* with autoescaping and return it as an HTML response."""
    template = environment.get_template(name)
    html = template.render(request=request, **context)
    return HTMLResponse(html, status_code=status_code)
