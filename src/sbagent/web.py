"""LAN upload page and health endpoint (Starlette + uvicorn, both already installed with mcp).

* ``GET /health`` – JSON status, no token (for Docker healthchecks / monitoring).
* ``GET /`` – upload form.
* ``POST /upload`` – Markdown files + token; queued for import; shows recent jobs.
* ``GET /jobs`` – recent jobs as JSON (token via ``Authorization: Bearer``).
"""

from __future__ import annotations

import hmac
import html
import logging
from typing import TYPE_CHECKING

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)

MAX_FILES = 20
MAX_BYTES = 2_000_000
ALLOWED = (".md", ".markdown", ".txt")

STYLE = """
body{font-family:system-ui,sans-serif;max-width:44rem;margin:2rem auto;padding:0 1rem;
line-height:1.5;color:#222;background:#fafafa}
@media (prefers-color-scheme:dark){body{color:#ddd;background:#1b1b1b}
input,button{color:#ddd;background:#2a2a2a;border-color:#555}}
h1{font-size:1.4rem}form{display:grid;gap:.8rem;margin:1.5rem 0}
input,button{font:inherit;padding:.45rem .6rem;border:1px solid #bbb;border-radius:6px}
button{cursor:pointer;width:max-content}table{border-collapse:collapse;width:100%}
td,th{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #8884;vertical-align:top}
.failed{color:#c33}.done{color:#393}.muted{opacity:.7;font-size:.9rem}
"""


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Note agent upload</title><style>{STYLE}</style></head><body>{body}</body></html>",
        status_code=status,
    )


FORM = """
<h1>Import notes into SilverBullet</h1>
<p class="muted">Markdown files are filed into a folder, tagged and linked by the agent.
Originals are never changed; every new page is listed in the agent log.</p>
<form method="post" action="upload" enctype="multipart/form-data">
  <label>Files (.md, .markdown, .txt)<br>
  <input type="file" name="files" multiple required accept=".md,.markdown,.txt,text/markdown,text/plain"></label>
  <label>Token<br><input type="password" name="token" required autocomplete="current-password"></label>
  <button type="submit">Upload</button>
</form>
"""


def _authorized(service: Service, supplied: str | None) -> bool:
    expected = service.cfg.web.token
    return bool(expected and supplied) and hmac.compare_digest(
        expected.encode("utf-8"), (supplied or "").encode("utf-8")
    )


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def _jobs_table(service: Service) -> str:
    if not service.jobs:
        return ""
    rows = "".join(
        f"<tr><td>{html.escape(j.filename)}</td><td class='{j.status}'>{j.status}</td>"
        f"<td>{html.escape(j.page)}</td><td class='muted'>{html.escape(j.message)}</td></tr>"
        for j in service.jobs
    )
    return (
        "<h2>Recent uploads</h2><table><tr><th>File</th><th>Status</th><th>Page</th>"
        f"<th>Details</th></tr>{rows}</table>"
        "<p class='muted'>Imports run in the background; reload with the token to refresh.</p>"
    )


def build_app(service: Service) -> Starlette:
    async def health(request: Request) -> Response:
        alive, info = service.health()
        return JSONResponse(info, status_code=200 if alive else 503)

    async def index(request: Request) -> Response:
        return _page(FORM)

    async def upload(request: Request) -> Response:
        try:
            form = await request.form(max_files=MAX_FILES, max_fields=10)
        except Exception as exc:  # noqa: BLE001 - malformed upload
            return _page(
                f"<p class='failed'>Upload rejected: {html.escape(str(exc))}</p>{FORM}", 400
            )
        token = form.get("token")
        if not _authorized(service, token if isinstance(token, str) else _bearer(request)):
            log.warning(
                "upload with wrong token from %s", request.client.host if request.client else "?"
            )
            return _page(f"<p class='failed'>Wrong token.</p>{FORM}", 403)
        notes = []
        for f in form.getlist("files"):
            if isinstance(f, str):
                continue
            name = (f.filename or "upload.md").replace("\\", "/").rsplit("/", 1)[-1]
            data = await f.read(MAX_BYTES + 1)
            if not name.lower().endswith(ALLOWED):
                notes.append(f"{html.escape(name)}: skipped (not Markdown)")
            elif len(data) > MAX_BYTES:
                notes.append(f"{html.escape(name)}: skipped (larger than 2 MB)")
            else:
                try:
                    service.submit(name, data.decode("utf-8"))
                    notes.append(f"{html.escape(name)}: queued")
                except UnicodeDecodeError:
                    notes.append(f"{html.escape(name)}: skipped (not UTF-8 text)")
        await form.close()
        items = "".join(f"<li>{n}</li>" for n in notes) or "<li>No files.</li>"
        return _page(f"<ul>{items}</ul>{FORM}{_jobs_table(service)}")

    async def jobs(request: Request) -> Response:
        if not _authorized(service, _bearer(request)):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(
            [
                {
                    "id": j.id,
                    "file": j.filename,
                    "status": j.status,
                    "page": j.page,
                    "message": j.message,
                    "created": j.created.isoformat(timespec="seconds"),
                }
                for j in service.jobs
            ]
        )

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/", index),
            Route("/upload", upload, methods=["POST"]),
            Route("/jobs", jobs),
        ]
    )


async def serve_web(service: Service) -> None:
    cfg = service.cfg.web
    config = uvicorn.Config(
        build_app(service),
        host=cfg.host,
        port=cfg.port,
        log_level="warning",
        lifespan="off",
        access_log=False,
    )
    log.info("upload page on http://%s:%s/", cfg.host, cfg.port)
    await uvicorn.Server(config).serve()
