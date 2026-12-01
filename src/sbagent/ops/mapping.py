"""Keep the map in sync with the space; optional summaries and published overview page."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..agent import Agent
from ..llm.client import LLMBadOutputError, LLMError, LLMUnavailableError
from ..sb.space import PageInfo

log = logging.getLogger(__name__)


@dataclass
class SyncStats:
    pages: int = 0
    changed: int = 0
    removed: int = 0
    summarized: int = 0
    infos: list[PageInfo] = field(default_factory=list)


async def sync(
    agent: Agent, *, summaries: bool | None = None, max_summaries: int = 25
) -> SyncStats:
    infos = await agent.space.list_pages()
    db = agent.db
    known = {r.name: r for r in db.all()}
    stats = SyncStats(pages=len(infos), infos=infos)
    seen: set[str] = set()
    for info in infos:
        seen.add(info.name)
        row = known.get(info.name)
        if row and info.last_modified and row.last_modified == info.last_modified:
            continue
        try:
            content = await agent.space.read(info.name)
        except Exception as exc:  # noqa: BLE001 - one unreadable page must not stop the sync
            log.warning("cannot read %s: %s", info.name, exc)
            continue
        db.upsert_content(info.name, info.last_modified, content)
        stats.changed += 1
    gone = set(known) - seen
    if gone:
        db.remove(gone)
        stats.removed = len(gone)

    want = agent.cfg.map.summaries if summaries is None else summaries
    if want and agent.tasks is not None:
        stats.summarized = await summarize_pending(agent, max_summaries)
    db.set_meta("last_sync", datetime.now(UTC).isoformat(timespec="seconds"))

    if agent.cfg.map.publish_page and (stats.changed or stats.removed or stats.summarized):
        await publish(agent)
    if stats.changed or stats.removed:
        log.info(
            "map: %d pages, %d changed, %d removed, %d summarised",
            stats.pages,
            stats.changed,
            stats.removed,
            stats.summarized,
        )
    return stats


async def summarize_pending(agent: Agent, limit: int = 25) -> int:
    """Summarise up to ``limit`` pages whose content changed since their last summary."""
    assert agent.tasks is not None
    done = 0
    for row in agent.db.needs_summary():
        if done >= limit:
            break
        if not is_note(agent, row.name):  # agent and protected pages are never link targets
            agent.db.set_summary(row.name, "", row.hash)
            continue
        if row.words < 12:  # nothing to summarise
            agent.db.set_summary(row.name, row.title if row.title != row.name else "", row.hash)
            continue
        try:
            content = await agent.space.read(row.name)
            summary = await agent.tasks.summarize(row.name, content)
        except LLMUnavailableError as exc:
            log.warning("summaries paused, LLM unavailable: %s", exc)
            break
        except LLMBadOutputError as exc:
            log.warning("no summary for %s: %s", row.name, exc)
            summary = ""
        except LLMError as exc:
            log.warning("summaries paused: %s", exc)
            break
        except Exception as exc:  # noqa: BLE001
            log.warning("cannot summarise %s: %s", row.name, exc)
            continue
        # Stored against the hash we *read*, so an edit in between triggers a new summary.
        agent.db.set_summary(row.name, summary, row.hash)
        done += 1
    return done


def is_note(agent: Agent, name: str) -> bool:
    """A user note (not the agent's own pages, not protected ones like Library/)."""
    return not agent.writer.is_agent_page(name) and not agent.writer.is_protected(name)


def render_map(agent: Agent) -> str:
    rows = [r for r in agent.db.all() if is_note(agent, r.name)]
    lines = [
        "# Note map",
        "",
        f"_Maintained by the SilverBullet agent. {len(rows)} pages. Do not edit; it is rewritten._",
    ]
    folder = None
    for r in sorted(rows, key=lambda r: (r.folder, r.name.lower())):
        if r.folder != folder:
            folder = r.folder
            lines += ["", f"## {folder or 'Top level'}"]
        extra = f" — {r.summary}" if r.summary else ""
        tags = f" _({', '.join(r.tags)})_" if r.tags else ""
        lines.append(f"- [[{r.name}]]{extra}{tags}")
    return "\n".join(lines) + "\n"


async def publish(agent: Agent) -> None:
    page = agent.cfg.map.page
    new = render_map(agent)
    try:
        if await agent.space.exists(page):
            old = await agent.space.read(page)
            if old != new:
                await agent.writer.replace(
                    page,
                    old,
                    new,
                    action="map",
                    detail="map updated",
                    agent_owned=True,
                    record=False,
                )
        else:
            await agent.writer.create(
                page, new, action="map", detail="map created", agent_owned=True
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot publish %s: %s", page, exc)


def report(agent: Agent) -> str:
    """Human-readable summary of the map for `agent map` (notes only; protected pages counted)."""
    from collections import Counter

    db = agent.db
    rows = db.all()
    notes = [r for r in rows if is_note(agent, r.name)]
    back = db.backlinks()
    lines = [
        (
            f"Notes: {len(notes)} ({len(rows) - len(notes)} protected/agent pages not shown; "
            f"last sync {db.meta('last_sync', 'never')})"
        )
    ]
    folders = Counter(r.folder for r in notes if r.folder)
    if folders:
        lines.append("Folders: " + ", ".join(f"{f} ({n})" for f, n in sorted(folders.items())))
    tags: Counter[str] = Counter()
    for r in notes:
        tags.update(set(r.tags))
    if tags:
        lines.append("Top tags: " + ", ".join(f"{t} ({n})" for t, n in tags.most_common(20)))
    untagged = [r.name for r in notes if not r.tags]
    orphans = [r.name for r in notes if not r.links and r.name not in back]
    summarized = sum(1 for r in notes if r.summary)
    flagged = [f"{r.name} ({r.flag})" for r in rows if r.flag]
    lines.append(f"Summaries: {summarized}/{len(notes)}")
    lines.append(f"Untagged ({len(untagged)}): " + (", ".join(untagged[:30]) or "-"))
    lines.append(f"Not linked at all ({len(orphans)}): " + (", ".join(orphans[:30]) or "-"))
    if flagged:
        lines.append(f"Flagged ({agent.cfg.fix.flag_key}): " + ", ".join(flagged))
    return "\n".join(lines)
