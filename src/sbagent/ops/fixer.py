"""Fix spelling, grammar and formatting of a page, chunk by chunk, with safety checks.

A chunk's correction is only accepted when it is still very similar to the
original (``fix.similarity_threshold``) and keeps every link, tag, URL, inline
code span and Lua expression. Code blocks, tables and frontmatter are never sent
to the LLM.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .. import markdown as md
from ..agent import Agent
from ..llm.client import LLMBadOutputError, LLMUnavailableError
from ..sb.client import SBUnavailableError
from ..writer import WriteRefusedError

log = logging.getLogger(__name__)

CHUNK_CHARS = 3000


class FixRefusedError(RuntimeError):
    pass


@dataclass
class FixResult:
    page: str
    parts: int = 0
    changed: int = 0
    rejected: int = 0
    linked: list[str] | None = None
    written: bool = False

    def describe(self) -> str:
        s = f"{self.changed} of {self.parts} parts corrected"
        if self.rejected:
            s += f", {self.rejected} rejected by the safety check"
        if self.linked:
            s += "; links " + ", ".join(f"[[{x}]]" for x in self.linked)
        return s


def chunks(body: str, limit: int = CHUNK_CHARS) -> list[tuple[bool, str]]:
    """``(fixable, text)`` pieces whose concatenation is ``body``."""
    out: list[tuple[bool, str]] = []
    for kind, seg in md.segments(body):
        if kind != "text":
            out.append((False, seg))
            continue
        buf = ""
        for para in re.split(r"(?<=\n\n)", seg):  # keep separators attached
            if buf and len(buf) + len(para) > limit:
                out.append((True, buf))
                buf = ""
            buf += para
        if buf:
            out.append((True, buf))
    return out


def accept(original: str, fixed: str, threshold: float) -> bool:
    if not fixed.strip():
        return False
    if md.similarity(original, fixed) < threshold:
        return False
    return md.protected_tokens(original) <= md.protected_tokens(fixed)


async def fix_text(agent: Agent, body: str) -> tuple[str, FixResult]:
    assert agent.tasks is not None
    res = FixResult(page="")
    out = []
    for fixable, text in chunks(body):
        core = text.strip()
        if not fixable or not core or not re.search(r"[^\W\d_]{2,}", core):
            out.append(text)
            continue
        res.parts += 1
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        try:
            fixed = (await agent.tasks.fix(core)).strip()
        except LLMBadOutputError as exc:
            log.warning("fix: unusable answer for one part: %s", exc)
            res.rejected += 1
            out.append(text)
            continue
        if fixed == core:
            out.append(text)
        elif accept(core, fixed, agent.cfg.fix.similarity_threshold):
            res.changed += 1
            out.append(lead + fixed + trail)
        else:
            res.rejected += 1
            log.info("fix: rejected a change (similarity %.2f)", md.similarity(core, fixed))
            out.append(text)
    return "".join(out), res


async def fix_page(agent: Agent, page: str, *, explicit: bool = False) -> FixResult:
    """Fix one page. ``explicit`` (CLI) also works on pages without the flag."""
    cfg = agent.cfg
    key = cfg.fix.flag_key
    if agent.tasks is None:
        raise FixRefusedError("fixing needs the LLM")
    if agent.writer.is_agent_page(page) or agent.writer.is_protected(page):
        raise FixRefusedError(f"{page} is protected")
    agent.writer.check(page)
    original = await agent.space.read(page)
    flag = md.flag_value(original, key)
    if flag == "off" and not explicit:
        raise FixRefusedError(f"{page} has {key}: off")

    working = original
    marked = flag in ("fix", "fixing")
    if flag == "fix" and not cfg.dry_run:
        # Show the user that the agent is on it (and keep the original in the backup).
        working = md.set_frontmatter_value(original, key, "fixing")
        await agent.writer.replace(
            page, original, working, action="fix", detail="started", record=False
        )
    try:
        _, body = md.split_frontmatter(working)
        head = working[: len(working) - len(body)]
        new_body, res = await fix_text(agent, body)
        res.page = page
        new = head + new_body
        if marked:
            new = md.set_frontmatter_value(new, key, None)
        if cfg.linking.on_fix and flag != "off":
            from .enrich import add_links

            linked = await add_links(agent, page, new, related_section=False)
            new, res.linked = linked.text, linked.linked
        if new != working:
            await agent.writer.replace(page, working, new, action="fix", detail=res.describe())
            res.written = True
        return res
    except (LLMUnavailableError, SBUnavailableError):
        raise  # transient: the page stays marked and is retried next time
    except Exception as exc:
        if marked and not cfg.dry_run:
            await _unmark(agent, page, key, f"fix failed: {exc}")
        raise


async def _unmark(agent: Agent, page: str, key: str, detail: str) -> None:
    """Remove the flag after a permanent failure so the page is not retried forever."""
    try:
        current = await agent.space.read(page)
        await agent.writer.replace(
            page, current, md.set_frontmatter_value(current, key, None), action="fix", detail=detail
        )
    except (WriteRefusedError, Exception) as exc:  # noqa: BLE001
        log.warning("could not clear %s on %s: %s", key, page, exc)


async def process_flagged(agent: Agent, names: list[str]) -> list[FixResult]:
    results = []
    for name in names:
        reason = agent.skip_reason(name)
        if reason:
            log.info("fix: skipping %s (%s)", name, reason)
            continue
        try:
            results.append(await fix_page(agent, name))
        except (LLMUnavailableError, SBUnavailableError):
            raise
        except Exception as exc:  # noqa: BLE001 - logged, next page
            log.warning("fix of %s failed: %s", name, exc)
    return results
