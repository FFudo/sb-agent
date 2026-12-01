"""In-process fake of the SilverBullet MCP server for tests.

Pages live in a dict. Tool names and *input* schemas follow the real server
(docs/mcp-tools.json). Output text formats of read/search/lua are provisional
until sample outputs from the real server are captured.
"""

from __future__ import annotations

import hashlib
import json
import re

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

SPACE_NAME = "Notes"
SPACE_ID = "space-0001"

HELP_TEXT = f"""# Spaces

| Space | id | Runtime |
| --- | --- | --- |
| {SPACE_NAME} | `{SPACE_ID}` | yes |

Pass a space's name (or id) as `space`.

# Skills
"""


def revision(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def make_fake_sb(pages: dict[str, str] | None = None) -> tuple[MCPServer, dict[str, str]]:
    store: dict[str, str] = dict(pages or {})
    srv = MCPServer(name="fake-silverbullet", version="0.0-test")

    def _check_space(space: str) -> None:
        if space not in (SPACE_NAME, SPACE_ID):
            raise ValueError(f"unknown space: {space}")

    @srv.tool()
    def help(topic: str | None = None, space: str | None = None) -> str:
        """Spaces and skills."""
        return HELP_TEXT

    @srv.tool()
    def read(space: str, page: str) -> str:
        """Read a page."""
        _check_space(space)
        if page not in store:
            raise ValueError(f"page not found: {page}")
        return store[page]

    @srv.tool()
    def write(space: str, page: str, content: str, ifRevision: str | None = None) -> str:
        """Create a page; replacing needs ifRevision."""
        _check_space(space)
        if page in store:
            if ifRevision is None:
                raise ValueError(f"page exists: {page}")
            if ifRevision != revision(store[page]):
                raise ValueError("revision conflict")
        store[page] = content
        return "ok"

    @srv.tool()
    def edit(space: str, page: str, edits: list[dict], dryRun: bool = False) -> str:
        """Replace exact text; each oldText must match exactly once."""
        _check_space(space)
        if page not in store:
            raise ValueError(f"page not found: {page}")
        text = store[page]
        for e in edits:
            if text.count(e["oldText"]) != 1:
                raise ValueError("oldText does not match exactly once")
            text = text.replace(e["oldText"], e["newText"])
        if not dryRun:
            store[page] = text
        return "edited"

    @srv.tool()
    def lua(space: str, code: str) -> CallToolResult:
        """Understands only the snippets sbagent.sb.space sends; answers like the real server."""
        _check_space(space)
        arg = re.search(r'\(("(?:[^"\\]|\\.)*")\)', code)
        name = json.loads(arg.group(1)) if arg else None
        if code.startswith("query[[from p = index.pages()"):
            result = [
                {"name": n, "lastModified": revision(t), "tags": [], "flag": None}
                for n, t in sorted(store.items())
            ]
            for row, text in zip(result, [store[r["name"]] for r in result], strict=True):
                m = re.search(r"^agent:\s*(\S+)", text, re.MULTILINE)
                if m:
                    row["flag"] = m.group(1)
                else:
                    del row["flag"]  # Lua nil is omitted
        elif code.startswith("space.readPage("):
            if name not in store:
                raise ValueError(f"page not found: {name}")
            result = store[name]
        elif code.startswith("space.pageExists("):
            result = name in store
        elif code.startswith("space.deletePage("):
            store.pop(name)
            result = None
        else:
            raise ValueError(f"fake lua cannot run: {code[:60]}")
        if result == []:
            result = {}  # Lua: an empty table is serialised as an object
        structured = {"result": result}
        text = json.dumps(result, indent=2)
        if isinstance(result, list):
            structured["count"] = len(result)
            text = f"{len(result)} results\n\n{text}"
        return CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content=structured
        )

    return srv, store
