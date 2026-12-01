"""Tags (only ever added) and wiki links for one note's text."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .. import markdown as md
from ..agent import Agent
from ..config import Config
from ..llm.client import LLMError

log = logging.getLogger(__name__)

MAX_TAGS_PER_RUN = 3


def synonym_map(cfg: Config) -> dict[str, str]:
    out: dict[str, str] = {}
    for group in cfg.tags.synonyms:
        norm = [md.normalize_tag(t) for t in group if md.normalize_tag(t)]
        for t in norm:
            out.setdefault(t, norm[0])
    return out


def canonical(cfg: Config, tag: str, syn: dict[str, str] | None = None) -> str:
    t = md.normalize_tag(tag)
    return (syn if syn is not None else synonym_map(cfg)).get(t, t)


def choose_tags(
    cfg: Config, suggested: list[str], current: list[str], vocab: set[str]
) -> list[str]:
    """Filter LLM suggestions: canonical form, no duplicates, limited brand-new tags."""
    syn = synonym_map(cfg)
    have = {canonical(cfg, t, syn) for t in current}
    out: list[str] = []
    new = 0
    for raw in suggested:
        t = canonical(cfg, raw, syn)
        if not t or t in have or t in out or len(t) > 40:
            continue
        if t not in vocab:
            if new >= cfg.tags.max_new_per_note:
                continue
            new += 1
        out.append(t)
        if len(out) >= MAX_TAGS_PER_RUN:
            break
    return out


@dataclass
class Enriched:
    text: str
    tags: list[str] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)

    def describe(self) -> str:
        parts = []
        if self.tags:
            parts.append("tags " + ", ".join(self.tags))
        if self.linked:
            parts.append("links " + ", ".join(f"[[{x}]]" for x in self.linked))
        if self.related:
            parts.append("related " + ", ".join(f"[[{x}]]" for x in self.related))
        return "; ".join(parts) or "no tags or links added"


async def add_tags(agent: Agent, text: str) -> tuple[str, list[str]]:
    if agent.tasks is None:
        return text, []
    current = md.all_tags(text)
    # Vocabulary from the user's notes only: Library/ pages carry SilverBullet's meta/* tags.
    counts = agent.db.tag_counts(lambda n: agent.skip_reason(n) is None)
    try:
        suggested = await agent.tasks.suggest_tags(
            text, current, dict(counts.most_common()), await agent.rules()
        )
    except LLMError as exc:
        log.warning("no tag suggestions: %s", exc)
        return text, []
    chosen = choose_tags(agent.cfg, suggested, current, set(counts))
    return (md.add_tags(text, chosen), chosen) if chosen else (text, [])


async def add_links(agent: Agent, page: str, text: str, *, related_section: bool) -> Enriched:
    result = Enriched(text)
    if agent.tasks is None:
        return result
    candidates = agent.db.candidates(text, exclude=agent.link_excludes(page))
    existing = {x.lower() for x in md.wiki_links(text)}
    candidates = [c for c in candidates if c.name.lower() not in existing]
    if not candidates:
        return result
    try:
        picked = await agent.tasks.pick_links(
            page, text, [(c.name, c.summary) for c in candidates], await agent.rules()
        )
    except LLMError as exc:
        log.warning("no link suggestions: %s", exc)
        return result
    mentioned = [p for p in picked if len(p.rsplit("/", 1)[-1]) >= 3]
    linked = md.link_mentions(text, mentioned)
    result.text, result.linked = linked.text, linked.linked
    if related_section:
        result.related = [p for p in picked if p not in linked.linked][:5]
        result.text = md.append_related(result.text, result.related)
    return result


async def enrich(
    agent: Agent, page: str, text: str, *, tags: bool, links: bool, related_section: bool = False
) -> Enriched:
    out = Enriched(text)
    if tags:
        out.text, out.tags = await add_tags(agent, out.text)
    if links:
        linked = await add_links(agent, page, out.text, related_section=related_section)
        out.text, out.linked, out.related = linked.text, linked.linked, linked.related
    return out
