"""The note-base map: a local SQLite index of every page (tags, links, summary).

It is rebuilt incrementally from ``lastModified``; only changed pages are read,
and only pages whose content hash changed are summarised again.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import markdown as md

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    name TEXT PRIMARY KEY,
    last_modified TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    links TEXT NOT NULL DEFAULT '[]',
    flag TEXT NOT NULL DEFAULT '',
    words INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    summary_hash TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass
class PageRow:
    name: str
    last_modified: str = ""
    hash: str = ""
    title: str = ""
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    flag: str = ""
    words: int = 0
    summary: str = ""
    summary_hash: str = ""

    @property
    def folder(self) -> str:
        return self.name.rsplit("/", 1)[0] + "/" if "/" in self.name else ""


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


class MapDB:
    def __init__(self, path: Path, flag_key: str = "agent"):
        self.flag_key = flag_key
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _row(r: sqlite3.Row) -> PageRow:
        return PageRow(
            name=r["name"],
            last_modified=r["last_modified"],
            hash=r["hash"],
            title=r["title"],
            tags=json.loads(r["tags"]),
            links=json.loads(r["links"]),
            flag=r["flag"],
            words=r["words"],
            summary=r["summary"],
            summary_hash=r["summary_hash"],
        )

    def get(self, name: str) -> PageRow | None:
        r = self.conn.execute("SELECT * FROM pages WHERE name = ?", (name,)).fetchone()
        return self._row(r) if r else None

    def all(self) -> list[PageRow]:
        return [self._row(r) for r in self.conn.execute("SELECT * FROM pages ORDER BY name")]

    def names(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT name FROM pages")}

    def upsert_content(self, name: str, last_modified: str, content: str) -> PageRow:
        """Store what we learn from a page's content (keeps the summary)."""
        h = content_hash(content)
        row = self.get(name) or PageRow(name=name)
        row.last_modified = last_modified
        row.hash = h
        row.title = md.title_of(content, name.rsplit("/", 1)[-1])
        row.tags = md.all_tags(content)
        row.links = md.wiki_links(content)
        row.flag = md.flag_value(content, self.flag_key)
        row.words = md.word_count(content)
        self.conn.execute(
            """INSERT INTO pages (name, last_modified, hash, title, tags, links, flag, words,
                                  summary, summary_hash, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET last_modified=excluded.last_modified,
                 hash=excluded.hash, title=excluded.title, tags=excluded.tags,
                 links=excluded.links, flag=excluded.flag, words=excluded.words,
                 updated_at=excluded.updated_at""",
            (
                name,
                last_modified,
                h,
                row.title,
                json.dumps(row.tags),
                json.dumps(row.links),
                row.flag,
                row.words,
                row.summary,
                row.summary_hash,
                _now(),
            ),
        )
        self.conn.commit()
        return row

    def set_summary(self, name: str, summary: str, for_hash: str) -> None:
        self.conn.execute(
            "UPDATE pages SET summary = ?, summary_hash = ? WHERE name = ?",
            (summary, for_hash, name),
        )
        self.conn.commit()

    def remove(self, names: Iterable[str]) -> None:
        self.conn.executemany("DELETE FROM pages WHERE name = ?", [(n,) for n in names])
        self.conn.commit()

    def needs_summary(self) -> list[PageRow]:
        return [r for r in self.all() if r.hash and r.summary_hash != r.hash]

    def meta(self, key: str, default: str = "") -> str:
        r = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def tag_counts(self, include: Callable[[str], bool] | None = None) -> Counter[str]:
        """Tag usage, optionally only over pages whose name passes ``include``."""
        c: Counter[str] = Counter()
        for r in self.all():
            if include is None or include(r.name):
                c.update(set(r.tags))
        return c

    def folders(self) -> Counter[str]:
        return Counter(r.folder for r in self.all() if r.folder)

    def backlinks(self) -> dict[str, set[str]]:
        names = {n.lower(): n for n in self.names()}
        back: dict[str, set[str]] = {}
        for r in self.all():
            for target in r.links:
                real = names.get(target.lower())
                if real:
                    back.setdefault(real, set()).add(r.name)
        return back

    def candidates(
        self, text: str, *, exclude: Iterable[str] = (), limit: int = 15
    ) -> list[PageRow]:
        """Pages most likely related to ``text`` (title mention first, then word overlap)."""
        excluded = set(exclude)
        words = _words(text)
        scored = []
        for r in self.all():
            if r.name in excluded or any(r.name.startswith(x) for x in excluded if x.endswith("/")):
                continue
            title = r.name.rsplit("/", 1)[-1]
            score = 0.0
            if len(title) >= 3 and md.mentions(text, title):
                score += 10
            own = _words(f"{title} {r.title} {r.summary} {' '.join(r.tags)}")
            if own:
                score += 5 * len(words & own) / len(own) ** 0.5
            if score > 0:
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], x[1].name))
        return [r for _, r in scored[:limit]]


_STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "are",
    "was",
    "were",
    "has",
    "have",
    "not",
    "but",
    "you",
    "your",
    "about",
    "into",
    "over",
    "der",
    "die",
    "das",
    "und",
    "mit",
    "den",
    "dem",
    "des",
    "ein",
    "eine",
    "einer",
    "eines",
    "ist",
    "sind",
    "für",
    "auf",
    "von",
    "zu",
    "im",
    "in",
    "an",
    "als",
    "auch",
    "nicht",
    "oder",
    "wie",
    "bei",
    "aus",
    "nach",
}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W\d_]{3,}", text.lower()) if w not in _STOP}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
