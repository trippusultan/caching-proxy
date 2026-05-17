"""caching-proxy — transparent HTTP caching proxy in front of any server.

Usage
-----
  caching-proxy start  --port 3000 --origin http://dummyjson.com
  caching-proxy clear-cache
  caching-proxy stats
"""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
import json
import time
from pathlib import Path
from typing import Any

import click
from flask import Flask, Response, request
import requests
from rich import print as rprint
from rich.console import Console
from rich.table import Table

# ── Constants ──────────────────────────────────────────────────────────────
CACHE_DIR = Path.home() / ".cache" / "caching-proxy"
CACHE_DB  = CACHE_DIR / "cache.json"
console   = Console()

# Headers we never forward (HTTP hop-by-hop + proxy-specific)
_SKIP_HEADERS = frozenset({
    "transfer-encoding", "connection", "keep-alive",
    "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "upgrade",
    "content-encoding",  # requests already decompresses resp.content
})

# Filter a headers dict, lower-casing keys for comparison
def _clean(h: dict) -> dict:
    return {k: v for k, v in h.items() if k.lower() not in _SKIP_HEADERS}


# ── Cache store ────────────────────────────────────────────────────────────

class CacheStore:
    """Key-value store backed by a single JSON file on disk."""

    def __init__(self, db: Path = CACHE_DB) -> None:
        self._db = db
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if self._db.exists():
            try:
                self._data = json.loads(self._db.read_text())
            except json.JSONDecodeError:
                self._data = {}

    def _save(self) -> None:
        self._db.parent.mkdir(parents=True, exist_ok=True)
        self._db.write_text(json.dumps(self._data, indent=2))

    def _key(self, method: str, url: str) -> str:
        parsed = urlparse(url)           # type: ignore[name-defined]
        qs     = urlencode(sorted(parse_qsl(parsed.query)))  # type: ignore[name-defined]
        norm   = urlunparse(parsed._replace(query=qs))        # type: ignore[name-defined]
        return hashlib.sha256(f"{method.upper()}|{norm}".encode()).hexdigest()

    def get(self, method: str, url: str) -> dict | None:
        self._load()
        return self._data.get(self._key(method, url))

    def put(self, method: str, url: str, status_code: int,
            headers: dict, body: bytes, max_age: int | None = None) -> None:
        key  = self._key(method, url)
        self._data[key] = {
            "status_code":  status_code,
            "headers":      _clean(headers),
            "body_b64":     base64.b64encode(body).decode("ascii"),
            "ts":           time.time(),
            "max_age":      max_age,
        }
        self._save()

    def clear(self) -> int:
        n = len(self._data)
        self._data.clear()
        self._save()
        return n

    def size(self) -> int:
        self._load()
        return len(self._data)


# ── Proxy ──────────────────────────────────────────────────────────────────

def create_app(origin: str, store: CacheStore) -> Flask:
    app = Flask(__name__)

    @app.route("/_cache/clear", methods=["POST"])
    def _clear():
        n = store.clear()
        return {"ok": True, "entries_removed": n}

    @app.route("/_cache/stats", methods=["GET"])
    def _stats():
        return {"entries": store.size()}

    @app.route("/", defaults={"path": ""}, methods=[
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"
    ])
    @app.route("/<path:path>", methods=[
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"
    ])
    def _proxy(path: str):
        method = request.method
        url    = _build_url(origin, path, request)

        # Non-GET: passthrough only
        if method != "GET":
            resp = requests.request(
                method=method, url=url,
                headers=_clean(dict(request.headers)),
                data=request.get_data(),
                allow_redirects=True, timeout=30,
            )
            return Response(
                resp.content, status=resp.status_code,
                headers={k: v for k, v in resp.headers.items()
                         if k.lower() not in _SKIP_HEADERS},
            )

        # ── GET → check cache ──
        cached = store.get(method, url)
        if cached is not None:
            rprint(f"[bold cyan]  CACHE HIT  [{method}] {path}[/bold cyan]")
            h = dict(cached["headers"])
            h["X-Cache"] = "HIT"
            return Response(
                base64.b64decode(cached["body_b64"]),
                status=cached["status_code"], headers=h,
            )

        # ── FETCH ──
        try:
            upstream = requests.request(
                method=method, url=url,
                headers=_clean(dict(request.headers)),
                timeout=30, allow_redirects=True,
            )
        except requests.RequestException as exc:
            rprint(f"[red]Upstream error:[/red] {exc}")
            return Response(f"Upstream error: {exc}", status=502)

        # ── Determine max-age ──
        max_age = 60
        for part in upstream.headers.get("Cache-Control", "").split(","):
            part = part.strip()
            if part.startswith("max-age="):
                try:
                    max_age = int(part.split("=")[1])
                except ValueError:
                    pass

        if upstream.status_code == 200:
            store.put(method, url, upstream.status_code,
                      dict(upstream.headers), upstream.content, max_age)

        rprint(f"[bold green]  CACHE MISS  [{method}] {path}[/bold green]")
        h = {k: v for k, v in upstream.headers.items()
             if k.lower() not in _SKIP_HEADERS}
        h["X-Cache"] = "MISS"
        return Response(upstream.content, status=upstream.status_code, headers=h)

    return app


def _build_url(origin: str, path: str, req: request) -> str:
    from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
    p    = urlparse(origin)
    qs   = urlencode(sorted(parse_qsl(req.query_string.decode())))
    full = urlunparse(p._replace(path=f"/{path}" if path else "/", query=qs))
    return full


# ── CLI ─────────────────────────────────────────────────────────────────────

@click.group()
@click.version_option(version="0.1.0", prog_name="caching-proxy")
def cli() -> None:
    """Transparent HTTP caching proxy."""


@cli.command()
@click.option("--port",   required=True, type=int, help="Proxy listen port.")
@click.option("--origin", required=True, help="Upstream server URL.")
def start(port: int, origin: str) -> None:
    """Start the caching proxy server."""
    origin  = origin.rstrip("/")
    store   = CacheStore()
    app     = create_app(origin, store)

    table = Table(title="Caching Proxy", show_header=False, box=None,
                  padding=(0, 2))
    table.add_row("[bold cyan]Upstream[/bold cyan]", origin)
    table.add_row("[bold cyan]Proxy port[/bold cyan]", str(port))
    table.add_row("[bold cyan]Cache DB[/bold cyan]",  str(CACHE_DB))
    table.add_row("", "[dim]Ctrl+C to stop[/dim]")
    console.print(table); console.print()

    app.run(host="0.0.0.0", port=port, threaded=True)


@cli.command()
def clear_cache() -> None:
    """Delete all cached responses."""
    store = CacheStore()
    n = store.clear()
    rprint(f"[yellow]Cache cleared.[/yellow]  ({n} entries removed)")


@cli.command()
def stats() -> None:
    """Show live cache statistics."""
    store = CacheStore()
    table = Table(title="Cache Stats")
    table.add_column("Entries", justify="right", style="cyan")
    table.add_row(str(store.size()))
    console.print(table)


if __name__ == "__main__":
    cli()
