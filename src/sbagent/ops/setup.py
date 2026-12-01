"""Install the agent's own pages into the space, and restore pages from backups."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from ..agent import Agent
from ..backup import Backup

log = logging.getLogger(__name__)

SPACELUA = Path(__file__).resolve().parent.parent / "spacelua"


def starter_page(name: str, flag_key: str) -> str:
    text = (SPACELUA / name).read_text(encoding="utf-8")
    return text.replace("{{flag_key_pattern}}", re.sub(r"(\W)", r"%\1", flag_key)).replace(
        "{{flag_key}}", flag_key
    )


async def install_pages(agent: Agent, *, force: bool = False) -> list[str]:
    """Create the rules and commands pages when missing; ``force`` updates the commands page."""
    cfg = agent.cfg
    done = []
    for page, file, replace in (
        (cfg.pages.rules, "Rules.md", False),  # user-owned once created: never replaced
        (cfg.pages.commands, "Commands.md", force),
    ):
        content = starter_page(file, cfg.fix.flag_key)
        if not agent.writer.writable(page, agent_owned=True):
            log.warning("cannot install %s: outside silverbullet.write_prefixes", page)
            continue
        if await agent.space.exists(page):
            if not replace:
                continue
            old = await agent.space.read(page)
            if old == content:
                continue
            await agent.writer.replace(
                page, old, content, action="setup", detail="updated", agent_owned=True
            )
        else:
            await agent.writer.create(
                page, content, action="setup", detail="installed", agent_owned=True
            )
        done.append(page)
    return done


async def restore(agent: Agent, page: str, backup: Backup) -> str:
    """Put a backup back. The current version is backed up first, so this can be undone."""
    content = backup.read()
    agent.writer.check(page)
    if await agent.space.exists(page):
        current = await agent.space.read(page)
        if current == content:
            return "already identical to the backup"
        await agent.writer.replace(
            page, current, content, action="restore", detail=f"restored backup {backup.id}"
        )
        return f"restored backup {backup.id}"
    await agent.writer.create(
        page, content, action="restore", detail=f"re-created from backup {backup.id}"
    )
    return f"re-created from backup {backup.id}"
