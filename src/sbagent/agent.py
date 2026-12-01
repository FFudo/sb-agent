"""The agent context: everything one unit of work needs, opened and closed together."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from . import markdown as md
from .config import Config
from .llm.client import LLMClient
from .llm.tasks import Tasks
from .mapdb import MapDB
from .sb.client import SBClient
from .sb.space import MCPSpace, SpaceBackend
from .writer import Writer

log = logging.getLogger(__name__)


@dataclass
class Agent:
    cfg: Config
    space: SpaceBackend
    writer: Writer
    db: MapDB
    tasks: Tasks | None = None  # None: run without the LLM (map without summaries etc.)
    _rules: str | None = field(default=None, repr=False)

    async def rules(self) -> str:
        """User guidance from the rules page (HTML comments removed), cached per unit of work."""
        if self._rules is None:
            text = ""
            try:
                if await self.space.exists(self.cfg.pages.rules):
                    _, body = md.split_frontmatter(await self.space.read(self.cfg.pages.rules))
                    text = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
                    text = re.sub(r"\n{3,}", "\n\n", text).strip()[:3000]
            except Exception as exc:  # noqa: BLE001 - rules are optional
                log.warning("cannot read %s: %s", self.cfg.pages.rules, exc)
            self._rules = text
        return self._rules

    def skip_reason(self, page: str, flag: str = "") -> str | None:
        """Why the agent must not process (modify) this page, or None."""
        if self.writer.is_agent_page(page):
            return "agent page"
        if self.writer.is_protected(page):
            return "protected"
        if flag == "off":
            return f"{self.cfg.fix.flag_key}: off"
        return None

    def link_excludes(self, page: str) -> list[str]:
        p = self.cfg.pages
        return [
            page,
            self.cfg.import_.inbox_folder,
            p.log.rstrip("/") + "/",
            p.rules,
            p.commands,
            self.cfg.map.page,
            *self.cfg.silverbullet.protected_prefixes,
        ]


@asynccontextmanager
async def open_agent(cfg: Config, *, llm: bool = True) -> AsyncIterator[Agent]:
    """Connect to SilverBullet (and the LLM) and open the map database."""
    db = MapDB(cfg.db_path, cfg.fix.flag_key)
    try:
        async with SBClient(cfg) as sb:
            space = MCPSpace(sb, cfg.fix.flag_key)
            writer = Writer(cfg, space)
            if llm:
                async with LLMClient(cfg.llm) as client:
                    agent = Agent(cfg, space, writer, db, Tasks(cfg, client))
                    try:
                        yield agent
                    finally:
                        await writer.flush_log()
            else:
                agent = Agent(cfg, space, writer, db, None)
                try:
                    yield agent
                finally:
                    await writer.flush_log()
    finally:
        db.close()
