"""OAuth 2.1 + PKCE login for the SilverBullet MCP server.

The heavy lifting (discovery, dynamic client registration, PKCE, token exchange,
refresh) is done by the MCP SDK's ``OAuthClientProvider``. This module adds:

* an interactive login that works on a headless VM / in Docker: we print the
  authorization URL, then accept the redirect either on a local callback port
  *or* pasted back into the terminal, whichever comes first;
* a non-interactive mode for the service that fails fast with
  ``LoginRequiredError`` instead of waiting for a browser;
* restoring the access-token expiry after a restart (see tokens.py).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

from ..config import Config
from .tokens import EXPIRY_SKEW_SECONDS, FileTokenStorage

log = logging.getLogger(__name__)


class LoginRequiredError(RuntimeError):
    """Raised when no usable tokens exist and we're not allowed to prompt."""


class OAuthCallbackError(RuntimeError):
    """The authorization server redirected back with an error."""


class AgentOAuthProvider(OAuthClientProvider):
    """SDK provider that also restores the absolute token expiry on load.

    Relies on the SDK's ``_initialize`` hook (mcp 2.x, pinned <3).
    """

    def __init__(self, *args, storage: FileTokenStorage, **kwargs):
        super().__init__(*args, storage=storage, **kwargs)
        self._file_storage = storage

    async def _initialize(self) -> None:
        await super()._initialize()
        expires_at = self._file_storage.expires_at()
        if self.context.current_tokens and expires_at:
            self.context.token_expiry_time = expires_at - EXPIRY_SKEW_SECONDS


def parse_redirect(text: str) -> AuthorizationCodeResult:
    """Parse what the user pasted: the full redirect URL, a query string, or a bare code."""
    text = text.strip().strip('"').strip("'")
    if not text:
        raise ValueError("empty input")
    if "://" in text:
        query = urlparse(text).query
    elif "=" in text:
        query = text.split("?", 1)[-1]
    else:
        return AuthorizationCodeResult(code=text)
    params = {k: v[0] for k, v in parse_qs(query).items() if v}
    if "error" in params:
        raise OAuthCallbackError(
            f"{params['error']}: {params.get('error_description', '')}".strip(": ")
        )
    if "code" not in params:
        raise ValueError("no 'code' parameter found in the pasted URL")
    return AuthorizationCodeResult(
        code=params["code"], state=params.get("state"), iss=params.get("iss")
    )


_SUCCESS_PAGE = (
    "<!doctype html><meta charset=utf-8><title>Agent login</title>"
    "<body style='font-family:sans-serif;margin:3em'><h2>{title}</h2><p>{msg}</p></body>"
)


async def _serve_callback(
    host: str, port: int, path: str, result: asyncio.Future
) -> asyncio.AbstractServer | None:
    """Tiny one-shot HTTP server for the OAuth redirect."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass  # drain headers
            parts = request_line.split()
            target = parts[1] if len(parts) >= 2 else "/"
            if urlparse(target).path != path:
                status, body = "404 Not Found", _SUCCESS_PAGE.format(title="Not found", msg="")
            else:
                try:
                    parsed = parse_redirect("http://callback" + target)
                    if not result.done():
                        result.set_result(parsed)
                    status, body = (
                        "200 OK",
                        _SUCCESS_PAGE.format(
                            title="Login received",
                            msg="You can close this tab and return to the terminal.",
                        ),
                    )
                except (ValueError, OAuthCallbackError) as exc:
                    if not result.done():
                        result.set_exception(exc)
                    status, body = (
                        "400 Bad Request",
                        _SUCCESS_PAGE.format(title="Login failed", msg=str(exc)),
                    )
            data = body.encode()
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
                + data
            )
            await writer.drain()
        except Exception as exc:  # noqa: BLE001 - never crash the login on a bad request
            log.debug("callback handler error: %s", exc)
        finally:
            writer.close()

    try:
        return await asyncio.start_server(handle, host, port)
    except OSError as exc:
        log.warning(
            "Callback listener on %s:%s unavailable (%s); paste the redirect URL instead.",
            host,
            port,
            exc,
        )
        return None


def _read_stdin_in_thread(loop: asyncio.AbstractEventLoop, result: asyncio.Future) -> None:
    """Read pasted lines on a daemon thread (so it never blocks process exit)."""

    def worker() -> None:
        while True:
            line = sys.stdin.readline()
            if not line:
                return
            if not line.strip():
                continue
            try:
                parsed = parse_redirect(line)
            except OAuthCallbackError as exc:
                loop.call_soon_threadsafe(lambda e=exc: result.done() or result.set_exception(e))
                return
            except ValueError as exc:
                print(
                    f"  Could not read that ({exc}). Paste the full URL from the address bar:",
                    file=sys.stderr,
                )
                continue
            loop.call_soon_threadsafe(lambda p=parsed: result.done() or result.set_result(p))
            return

    threading.Thread(target=worker, name="oauth-paste", daemon=True).start()


def make_interactive_handlers(cfg: Config):
    redirect = urlparse(cfg.oauth.redirect_uri)

    async def redirect_handler(authorization_url: str) -> None:
        bar = "=" * 72
        print(
            f"\n{bar}\nOpen this URL in a browser, log in to SilverBullet and choose the space(s):\n\n"
            f"  {authorization_url}\n\n"
            f"After you click Allow, the browser is sent to {cfg.oauth.redirect_uri} .\n"
            "If that page does not load (normal when the agent runs on another machine),\n"
            "copy the full URL from the browser's address bar and paste it here.\n"
            f"{bar}\n",
            file=sys.stderr,
            flush=True,
        )

    async def callback_handler() -> AuthorizationCodeResult:
        loop = asyncio.get_running_loop()
        result: asyncio.Future = loop.create_future()
        server = await _serve_callback(
            cfg.oauth.callback_listen_host,
            cfg.oauth.callback_listen_port,
            redirect.path or "/",
            result,
        )
        if sys.stdin and sys.stdin.isatty():
            print("Paste redirect URL: ", end="", file=sys.stderr, flush=True)
            _read_stdin_in_thread(loop, result)
        elif server is None:
            raise LoginRequiredError("No terminal to paste into and no callback port available")
        try:
            return await asyncio.wait_for(result, timeout=600)
        except TimeoutError as exc:
            raise LoginRequiredError("Login timed out after 10 minutes") from exc
        finally:
            if server is not None:
                server.close()

    return redirect_handler, callback_handler


def make_noninteractive_handlers(cfg: Config):
    msg = (
        "SilverBullet login required (no valid OAuth tokens or refresh failed). "
        "Run `agent login` (Docker: `docker compose run --rm -p 8765:8765 agent login`)."
    )

    async def redirect_handler(_url: str) -> None:
        raise LoginRequiredError(msg)

    async def callback_handler() -> AuthorizationCodeResult:
        raise LoginRequiredError(msg)

    return redirect_handler, callback_handler


def build_provider(
    cfg: Config, *, interactive: bool
) -> tuple[AgentOAuthProvider, FileTokenStorage]:
    storage = FileTokenStorage(cfg.token_file, cfg.silverbullet.mcp_url)
    redirect_handler, callback_handler = (
        make_interactive_handlers(cfg) if interactive else make_noninteractive_handlers(cfg)
    )
    metadata = OAuthClientMetadata(
        client_name=cfg.oauth.client_name,
        redirect_uris=[cfg.oauth.redirect_uri],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )
    provider = AgentOAuthProvider(
        server_url=cfg.silverbullet.mcp_url,
        client_metadata=metadata,
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )
    return provider, storage


def describe_token_state(storage: FileTokenStorage) -> str:
    if not storage.has_tokens():
        return "not logged in"
    exp = storage.expires_at()
    if exp is None:
        return "logged in (no expiry given)"
    left = exp - time.time()
    if left > 0:
        return f"logged in, access token valid for {int(left // 60)} min (auto-refresh)"
    return "logged in, access token expired (will refresh automatically)"
