"""Typed page operations on a SilverBullet space.

``SpaceBackend`` is the small interface the rest of the agent uses; ``MCPSpace``
implements it on top of the MCP tools:

* listing and reading go through the ``lua`` tool, because it returns JSON
  (``index.pages()`` / ``space.readPage``), not display text;
* creating uses ``write`` without ``ifRevision`` (it refuses to overwrite);
* replacing uses ``edit`` with the *whole old text* as ``oldText``: an atomic
  compare-and-swap that fails if the page changed since it was read.

All Lua snippets live in this file so they are easy to adapt if a SilverBullet
release changes its API; ``agent check`` exercises them (read-only).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from .client import MCPToolError, SBClient, ToolResult

log = logging.getLogger(__name__)


class PageConflictError(RuntimeError):
    """The page changed between read and write (or already exists on create)."""


@dataclass
class PageInfo:
    name: str
    last_modified: str = ""
    tags: list[str] = field(default_factory=list)
    flag: str = ""  # value of the frontmatter key `fix.flag_key` (agent: fix|fixing|off)


class SpaceBackend(Protocol):
    async def list_pages(self) -> list[PageInfo]: ...
    async def read(self, page: str) -> str: ...
    async def exists(self, page: str) -> bool: ...
    async def create(self, page: str, content: str) -> None: ...
    async def replace(self, page: str, old: str, new: str) -> None: ...
    async def delete(self, page: str) -> None: ...


def lua_str(s: str) -> str:
    """A Lua string literal (JSON escapes are valid Lua escapes for these characters)."""
    return json.dumps(s, ensure_ascii=False)


_COUNT_LINE = re.compile(r"\A\d+ results?\s*\n")


def lua_result(res: ToolResult) -> Any:
    """The value returned by the ``lua`` tool.

    SilverBullet returns ``structuredContent: {"result": <value>, "count"?: n}``;
    the text is the same value as JSON, preceded by ``"<n> results"`` for queries.
    """
    s = res.structured
    if isinstance(s, dict) and "result" in s:
        return s["result"]
    text = _COUNT_LINE.sub("", res.text.strip()).strip()
    if not text:
        return s
    try:
        return json.JSONDecoder().raw_decode(text)[0]  # console output may follow
    except ValueError:
        raise MCPToolError("lua", f"result is not JSON: {text[:200]!r}") from None


# Candidate page sources, tried in order; the first one that works is remembered.
_PAGE_SOURCES = ("index.pages()", 'index.tag("page")')
_REVISION = re.compile(r"\brevision\W{0,3}[\s`\"']*([A-Za-z0-9_.:+/=-]{4,})", re.IGNORECASE)


class MCPSpace:
    def __init__(self, sb: SBClient, flag_key: str = "agent"):
        self.sb = sb
        self.flag_key = flag_key
        self._source: str | None = None

    async def lua(self, code: str) -> Any:
        return lua_result(await self.sb.call("lua", {"code": code}))

    async def list_pages(self) -> list[PageInfo]:
        sel = (
            "select {name = p.name, lastModified = p.lastModified, tags = p.tags, "
            f"flag = p[{lua_str(self.flag_key)}]}}"
        )
        errors: list[str] = []
        for src in [self._source] if self._source else _PAGE_SOURCES:
            try:
                rows = await self.lua(f"query[[from p = {src} {sel}]]")
            except MCPToolError as exc:
                errors.append(f"{src}: {exc.message}")
                continue
            if rows == {} or rows is None:  # an empty Lua table serialises as {}
                rows = []
            if not isinstance(rows, list):
                errors.append(f"{src}: unexpected result {str(rows)[:100]}")
                continue
            self._source = src
            return [_page_info(r) for r in rows if isinstance(r, dict) and r.get("name")]
        raise MCPToolError("lua", "cannot list pages: " + "; ".join(errors))

    async def read(self, page: str) -> str:
        value = await self.lua(f"space.readPage({lua_str(page)})")
        if not isinstance(value, str):
            raise MCPToolError("lua", f"readPage({page!r}) returned {type(value).__name__}")
        return value

    async def exists(self, page: str) -> bool:
        return bool(await self.lua(f"space.pageExists({lua_str(page)})"))

    async def create(self, page: str, content: str) -> None:
        try:
            await self.sb.call("write", {"page": page, "content": content})
        except MCPToolError as exc:
            if await self.exists(page):
                raise PageConflictError(f"{page} already exists") from exc
            raise

    async def replace(self, page: str, old: str, new: str) -> None:
        if old == new:
            return
        if old.strip():
            try:
                await self.sb.call(
                    "edit", {"page": page, "edits": [{"oldText": old, "newText": new}]}
                )
            except MCPToolError as exc:
                # Error texts vary between versions: decide by looking at the page itself.
                try:
                    current = await self.read(page)
                except MCPToolError:
                    current = None
                if current != old:
                    raise PageConflictError(f"{page} changed while the agent worked on it") from exc
                raise
            return
        # An empty page cannot be matched by `edit`; use `write` with its revision.
        res = await self.sb.call("read", {"page": page})
        rev = None
        if isinstance(res.structured, dict):
            rev = res.structured.get("revision")
        if rev is None:
            m = _REVISION.search(res.text)
            rev = m.group(1) if m else None
        if rev is None:
            raise MCPToolError("read", f"no revision in read output for {page!r}")
        await self.sb.call("write", {"page": page, "content": new, "ifRevision": str(rev)})

    async def delete(self, page: str) -> None:
        await self.lua(f"space.deletePage({lua_str(page)})")


def _page_info(row: dict[str, Any]) -> PageInfo:
    tags = row.get("tags") or []
    if isinstance(tags, str):
        tags = [t for t in re.split(r"[,\s]+", tags) if t]
    elif isinstance(tags, dict):  # Lua empty table may serialise as {}
        tags = list(tags.values())
    flag = row.get("flag")
    return PageInfo(
        name=str(row["name"]),
        last_modified=str(row.get("lastModified") or ""),
        tags=[str(t) for t in tags],
        flag=str(flag).strip().lower() if isinstance(flag, str) else "",
    )
