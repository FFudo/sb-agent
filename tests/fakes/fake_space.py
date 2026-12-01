"""In-memory SpaceBackend and scripted LLM tasks for operation tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sbagent import markdown as md
from sbagent.agent import Agent
from sbagent.config import Config, load_config
from sbagent.mapdb import MapDB
from sbagent.sb.space import PageConflictError, PageInfo
from sbagent.writer import Writer


class FakeSpace:
    def __init__(self, pages: dict[str, str] | None = None, flag_key: str = "agent"):
        self.pages: dict[str, str] = dict(pages or {})
        self.versions: dict[str, int] = dict.fromkeys(self.pages, 1)
        self.flag_key = flag_key
        self.calls: list[tuple[str, str]] = []

    def touch(self, name: str) -> None:
        self.versions[name] = self.versions.get(name, 0) + 1

    async def list_pages(self) -> list[PageInfo]:
        out = []
        for name, text in sorted(self.pages.items()):
            out.append(
                PageInfo(
                    name,
                    f"v{self.versions[name]}",
                    md.all_tags(text),
                    md.flag_value(text, self.flag_key),
                )
            )
        return out

    async def read(self, page: str) -> str:
        if page not in self.pages:
            raise KeyError(page)
        return self.pages[page]

    async def exists(self, page: str) -> bool:
        return page in self.pages

    async def create(self, page: str, content: str) -> None:
        self.calls.append(("create", page))
        if page in self.pages:
            raise PageConflictError(page)
        self.pages[page] = content
        self.touch(page)

    async def replace(self, page: str, old: str, new: str) -> None:
        self.calls.append(("replace", page))
        if self.pages.get(page) != old:
            raise PageConflictError(page)
        self.pages[page] = new
        self.touch(page)

    async def delete(self, page: str) -> None:
        self.calls.append(("delete", page))
        del self.pages[page]
        self.versions.pop(page, None)


class FakeTasks:
    """Scripted stand-in for ``llm.tasks.Tasks``."""

    def __init__(self, **handlers: Callable[..., Any]):
        self.h = handlers
        self.calls: list[str] = []

    async def summarize(self, page: str, content: str) -> str:
        self.calls.append("summarize")
        return self.h.get("summarize", lambda p, c: f"About {p}")(page, content)

    async def suggest_tags(self, content, current, vocabulary, rules) -> list[str]:
        self.calls.append("tags")
        return self.h.get("tags", lambda *a: [])(content, current, vocabulary, rules)

    async def pick_links(self, page, content, candidates, rules) -> list[str]:
        self.calls.append("links")
        return self.h.get("links", lambda *a: [])(page, content, candidates, rules)

    async def place(self, title, content, folders, rules) -> tuple[str, str]:
        self.calls.append("place")
        return self.h.get("place", lambda t, c, f, r: ("", t))(title, content, folders, rules)

    async def fix(self, chunk: str) -> str:
        self.calls.append("fix")
        return self.h.get("fix", lambda c: c)(chunk)


def make_cfg(tmp_path, **env: str) -> Config:
    environ = {"SBAGENT__PATHS__DATA_DIR": str(tmp_path)}
    environ.update({f"SBAGENT__{k}": v for k, v in env.items()})
    empty = tmp_path / "test-config.yaml"  # never pick up a developer's ./config.yaml
    empty.write_text("{}\n")
    return load_config(empty, environ=environ)


def make_agent(
    tmp_path, pages: dict[str, str] | None = None, tasks: FakeTasks | None = None, **env: str
) -> tuple[Agent, FakeSpace, list[str]]:
    cfg = make_cfg(tmp_path, **env)
    space = FakeSpace(pages, cfg.fix.flag_key)
    printed: list[str] = []
    writer = Writer(cfg, space, out=printed.append)
    db = MapDB(cfg.db_path, cfg.fix.flag_key)
    return Agent(cfg, space, writer, db, tasks), space, printed  # type: ignore[arg-type]
