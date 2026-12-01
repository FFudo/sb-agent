"""Thin async wrapper around the MCP SDK client for SilverBullet.

Only generic tool calling lives here; typed helpers for the individual
SilverBullet tools are built in ``sb/space.py`` against the schemas the real
server returns (see ``docs/mcp-tools.json``).
"""

from __future__ import annotations

import json
import logging
import re
import ssl
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Self

import httpx2
from mcp import Client, Implementation
from mcp.client.streamable_http import streamable_http_client

from .. import __version__
from ..config import Config
from .oauth import LoginRequiredError, build_provider

log = logging.getLogger(__name__)


class MCPToolError(RuntimeError):
    """A tool call returned ``isError``."""

    def __init__(self, tool: str, message: str):
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message


class SBUnavailableError(RuntimeError):
    """SilverBullet could not be reached (network / TLS / DNS). Retryable."""


class SpaceError(RuntimeError):
    """The configured space is not available to this login."""


@dataclass(frozen=True)
class Space:
    name: str
    id: str
    runtime: bool


_SPACE_ROW = re.compile(
    r"^\|\s*(?P<name>[^|]+?)\s*\|\s*`?(?P<id>[^|`]+?)`?\s*\|\s*(?P<rt>[^|]*?)\s*\|$"
)


def parse_spaces(help_text: str) -> list[Space]:
    """Parse the `# Spaces` table from the MCP `help` output."""
    spaces: list[Space] = []
    in_section = False
    for line in help_text.splitlines():
        if line.startswith("# "):
            in_section = line.strip().lower() == "# spaces"
            continue
        if not in_section:
            continue
        m = _SPACE_ROW.match(line.strip())
        if not m or m["name"].lower() in ("space", "---") or set(m["name"]) <= {"-", " "}:
            continue
        spaces.append(Space(m["name"], m["id"], m["rt"].strip().lower().startswith("yes")))
    return spaces


def pick_space(spaces: list[Space], wanted: str) -> Space:
    if wanted:
        for s in spaces:
            if wanted in (s.name, s.id):
                return s
        names = ", ".join(s.name for s in spaces) or "none"
        raise SpaceError(f"Space {wanted!r} not available to this login (available: {names})")
    if len(spaces) == 1:
        return spaces[0]
    names = ", ".join(s.name for s in spaces) or "none"
    raise SpaceError(f"Set silverbullet.space in the config (available: {names})")


@dataclass
class ToolResult:
    text: str
    structured: Any = None
    images: list[tuple[str, str]] = field(default_factory=list)  # (mime_type, base64)
    raw: Any = None

    def json(self) -> Any:
        """Structured content if present, else the text parsed as JSON."""
        if self.structured is not None:
            return self.structured
        return json.loads(self.text)


def find_exception(exc: BaseException, kind: type[BaseException]) -> BaseException | None:
    """Find ``kind`` anywhere in an exception group / cause chain."""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, kind):
            return e
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        for nxt in (e.__cause__, e.__context__):
            if nxt is not None:
                stack.append(nxt)
    return None


def _tls_verify(verify: bool, ca_bundle: str) -> ssl.SSLContext | bool:
    if not verify:
        return False
    if ca_bundle:
        return ssl.create_default_context(cafile=ca_bundle)
    return True


class SBClient:
    """``async with SBClient(cfg) as sb: await sb.call("read", {...})``

    ``server`` may be an in-process MCP server object (tests only).
    """

    def __init__(self, cfg: Config, *, interactive: bool = False, server: Any = None):
        self.cfg = cfg
        self.interactive = interactive
        self._server = server
        self._stack: AsyncExitStack | None = None
        self.client: Client | None = None
        self._space: Space | None = None

    async def __aenter__(self) -> Self:
        stack = AsyncExitStack()
        try:
            if self._server is not None:
                target: Any = self._server
            else:
                provider, storage = build_provider(self.cfg, interactive=self.interactive)
                if not self.interactive and not storage.has_tokens():
                    raise LoginRequiredError(
                        f"No SilverBullet login found ({self.cfg.token_file}). Run `agent login` first."
                    )
                sbc = self.cfg.silverbullet
                http = await stack.enter_async_context(
                    httpx2.AsyncClient(
                        auth=provider,
                        verify=_tls_verify(sbc.verify_tls, sbc.ca_bundle),
                        timeout=httpx2.Timeout(30.0, read=max(sbc.timeout_seconds, 30.0)),
                        headers={"User-Agent": f"sbagent/{__version__}"},
                    )
                )
                target = streamable_http_client(sbc.mcp_url, http_client=http)
            self.client = await stack.enter_async_context(
                Client(
                    target,
                    read_timeout_seconds=self.cfg.silverbullet.timeout_seconds,
                    client_info=Implementation(name="sbagent", version=__version__),
                )
            )
        except BaseException as exc:
            await stack.aclose()
            login = find_exception(exc, LoginRequiredError)
            if login is not None:
                raise LoginRequiredError(str(login)) from None
            net = find_exception(exc, httpx2.TransportError)
            if net is not None:
                raise SBUnavailableError(
                    f"Cannot reach SilverBullet at {self.cfg.silverbullet.mcp_url}: "
                    f"{type(net).__name__}: {net}"
                ) from net
            raise
        self._stack = stack
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self.client = None

    @property
    def _c(self) -> Client:
        if self.client is None:
            raise RuntimeError("SBClient used outside 'async with'")
        return self.client

    @property
    def server_info(self) -> dict[str, Any]:
        sess = self._c.session
        impl = sess.server_info
        return {
            "protocol_version": sess.protocol_version,
            "server": impl.model_dump(mode="json", exclude_none=True) if impl else None,
            "instructions": sess.instructions,
        }

    async def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            res = await self._c.list_tools(cursor=cursor)
            for t in res.tools:
                tools.append(t.model_dump(mode="json", by_alias=True, exclude_none=True))
            cursor = res.next_cursor
            if not cursor:
                return tools

    async def resolve_space(self) -> Space:
        """The configured space (or the only one), as listed by `help`. Cached."""
        if self._space is None:
            listing = parse_spaces((await self.call("help", {}, with_space=False)).text)
            self._space = pick_space(listing, self.cfg.silverbullet.space)
        return self._space

    async def call(
        self, name: str, arguments: dict[str, Any] | None = None, *, with_space: bool = True
    ) -> ToolResult:
        """Call a tool. ``space`` is filled in automatically unless given or disabled."""
        args = dict(arguments or {})
        if with_space and "space" not in args:
            args["space"] = (await self.resolve_space()).id
        log.debug("MCP call %s %s", name, _short(args))
        res = await self._c.call_tool(name, args)
        texts: list[str] = []
        images: list[tuple[str, str]] = []
        for block in res.content or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                texts.append(block.text)
            elif btype == "image":
                images.append((block.mime_type, block.data))
        text = "\n".join(texts)
        if res.is_error:
            raise MCPToolError(name, text or "unknown error")
        return ToolResult(text=text, structured=res.structured_content, images=images, raw=res)


def _short(obj: Any, limit: int = 200) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str) if obj is not None else ""
    return s if len(s) <= limit else s[:limit] + "…"
