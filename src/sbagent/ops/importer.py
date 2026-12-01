"""Import Markdown notes (local files, web uploads, the SilverBullet ``Inbox/`` folder)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .. import markdown as md
from ..agent import Agent
from ..llm.client import LLMError
from ..mapdb import content_hash
from ..sb.space import PageInfo
from ..writer import WriteRefusedError
from .enrich import Enriched, enrich

log = logging.getLogger(__name__)

MAX_NAME = 120


@dataclass
class ImportResult:
    source: str
    page: str = ""
    ok: bool = False
    message: str = ""
    enriched: Enriched | None = field(default=None, repr=False)


def clean_title(title: str) -> str:
    t = re.sub(r"[\[\]|#^@{}<>\\:*?\"]", " ", title.replace("/", "-"))
    t = re.sub(r"\s+", " ", t).strip(" .-")
    t = re.sub(r"\.(md|markdown|txt)$", "", t, flags=re.IGNORECASE)
    return t[:MAX_NAME].strip() or "Imported note"


def normalize_newlines(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    return text if text.endswith("\n") else text + "\n"


def _folder_options(agent: Agent) -> dict[str, int]:
    excludes = agent.link_excludes("")
    return {
        f: n
        for f, n in sorted(agent.db.folders().items())
        if not any(f.startswith(x) for x in excludes if x.endswith("/"))
    }


async def _unique_name(agent: Agent, base: str) -> str:
    name, n = base, 2
    while name in agent.db.names() or await agent.space.exists(name):
        name = f"{base} ({n})"
        n += 1
    return name


async def import_note(
    agent: Agent, source: str, content: str, *, folder: str | None = None
) -> ImportResult:
    """Create one new page from ``content``. Never overwrites an existing page."""
    cfg = agent.cfg
    res = ImportResult(source=source)
    text = normalize_newlines(content)
    if not text.strip():
        res.message = "empty file"
        return res
    stem = source.rsplit("/", 1)[-1]
    title = md.title_of(text, re.sub(r"\.(md|markdown|txt)$", "", stem, flags=re.IGNORECASE))
    flag = md.flag_value(text, cfg.fix.flag_key)
    hands_off = flag == "off"

    if folder is None:
        folder = ""
        if agent.tasks is not None:
            try:
                folder, title = await agent.tasks.place(
                    title, text, _folder_options(agent), await agent.rules()
                )
            except LLMError as exc:
                log.warning("placement failed for %s, using top level: %s", source, exc)
    folder = folder.strip("/") + "/" if folder.strip("/") else ""
    page = folder + clean_title(title)
    if not agent.writer.writable(page) and cfg.silverbullet.write_prefixes:
        # Testing mode: keep the chosen structure, but below the first allowed prefix.
        page = cfg.silverbullet.write_prefixes[0] + page
    try:
        agent.writer.check(page)
    except WriteRefusedError as exc:
        res.message = str(exc)
        return res
    page = await _unique_name(agent, page)

    if cfg.import_.marker_source:
        text = md.set_frontmatter_value(text, "source", cfg.import_.marker_source)
    enriched = Enriched(text)
    if not hands_off:
        enriched = await enrich(
            agent,
            page,
            text,
            tags=True,
            links=cfg.linking.on_import,
            related_section=cfg.linking.related_section,
        )
    detail = f"imported from {source}; {enriched.describe()}"
    await agent.writer.create(page, enriched.text, action="import", detail=detail)
    if not cfg.dry_run:
        agent.db.upsert_content(page, "", enriched.text)  # "" = re-read on the next sync
    res.page, res.ok, res.message, res.enriched = page, True, detail, enriched
    return res


async def process_inbox(agent: Agent, infos: list[PageInfo]) -> list[ImportResult]:
    """Import pages that sit in the inbox folder and have not changed for one poll interval."""
    cfg = agent.cfg
    prefix = cfg.import_.inbox_folder
    if not cfg.import_.inbox_enabled or not prefix:
        return []
    results = []
    present = set()
    for info in infos:
        if not info.name.startswith(prefix) or info.name == prefix.rstrip("/"):
            continue
        present.add(info.name)
        key = f"inbox:{info.name}"
        if agent.db.meta(key) != info.last_modified:
            agent.db.set_meta(key, info.last_modified)  # first sighting / still being edited
            continue
        if info.flag == "off":
            continue
        if not agent.writer.writable(info.name):
            if agent.db.meta(f"inbox-warned:{info.name}") != "1":
                log.warning(
                    "inbox page %s is not writable (write_prefixes/protected_prefixes); "
                    "it is left alone",
                    info.name,
                )
                agent.db.set_meta(f"inbox-warned:{info.name}", "1")
            continue
        content = await agent.space.read(info.name)
        done_key = f"inbox-done:{info.name}"
        if agent.db.meta(done_key) == content_hash(content):
            # Imported before, but removing it from the inbox failed: only retry the delete.
            await _remove_from_inbox(agent, info.name, content, agent.db.meta(f"{done_key}:page"))
            continue
        res = await import_note(agent, info.name[len(prefix) :], content)
        results.append(res)
        if not res.ok:
            log.warning("inbox import of %s failed: %s", info.name, res.message)
            continue
        if not cfg.dry_run:
            agent.db.set_meta(done_key, content_hash(content))
            agent.db.set_meta(f"{done_key}:page", res.page)
        await _remove_from_inbox(agent, info.name, content, res.page)
    return results


async def _remove_from_inbox(agent: Agent, name: str, content: str, new_page: str) -> None:
    try:
        await agent.writer.delete(name, content, action="inbox", detail=f"moved to [[{new_page}]]")
    except Exception as exc:  # noqa: BLE001 - the content is safe in the new page
        log.warning("could not remove %s from the inbox: %s", name, exc)
