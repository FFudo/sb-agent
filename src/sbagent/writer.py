"""The only path by which the agent changes the space.

Every change is: checked against ``write_prefixes`` / ``protected_prefixes``,
backed up locally, applied atomically, and logged (``<data_dir>/changes.jsonl``
and the monthly ``Agent/Log/YYYY-MM`` page). In dry-run mode it prints a diff
and changes nothing.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .backup import Backup, BackupStore
from .config import Config
from .markdown import unified_diff
from .sb.space import SpaceBackend

log = logging.getLogger(__name__)


class WriteRefusedError(RuntimeError):
    """A safety rule forbids this write."""


@dataclass
class LogEntry:
    time: datetime
    action: str
    page: str
    detail: str
    backup: str = ""

    def markdown(self) -> str:
        b = f" (backup `{self.backup}`)" if self.backup else ""
        return f"- {self.time:%Y-%m-%d %H:%M} **{self.action}** [[{self.page}]]: {self.detail}{b}"


class Writer:
    def __init__(
        self,
        cfg: Config,
        space: SpaceBackend,
        backups: BackupStore | None = None,
        out: Callable[[str], None] | None = None,
    ):
        self.cfg = cfg
        self.space = space
        self.backups = backups or BackupStore(cfg.backup_dir)
        self.out = out or (lambda s: print(s, file=sys.stdout))
        self.pending: list[LogEntry] = []

    @property
    def dry_run(self) -> bool:
        return self.cfg.dry_run

    def is_agent_page(self, page: str) -> bool:
        p = self.cfg.pages
        return (
            page in (p.rules, p.commands, self.cfg.map.page)
            or page.startswith(p.log.rstrip("/") + "/")
            or page == p.log
        )

    def is_protected(self, page: str) -> bool:
        return any(page.startswith(x) for x in self.cfg.silverbullet.protected_prefixes)

    def writable(self, page: str, *, agent_owned: bool = False) -> bool:
        try:
            self.check(page, agent_owned=agent_owned)
            return True
        except WriteRefusedError:
            return False

    def check(self, page: str, *, agent_owned: bool = False) -> None:
        prefixes = self.cfg.silverbullet.write_prefixes
        if prefixes and not any(page.startswith(x) for x in prefixes):
            raise WriteRefusedError(
                f"{page!r} is outside silverbullet.write_prefixes ({', '.join(prefixes)})"
            )
        if not agent_owned and self.is_protected(page) and not self.is_agent_page(page):
            raise WriteRefusedError(f"{page!r} is protected (silverbullet.protected_prefixes)")

    async def replace(
        self,
        page: str,
        old: str,
        new: str,
        *,
        action: str,
        detail: str,
        agent_owned: bool = False,
        record: bool = True,
    ) -> Backup | None:
        if old == new:
            return None
        self.check(page, agent_owned=agent_owned)
        if self.dry_run:
            self.out(f"--- dry run: {action} {page}: {detail}\n{unified_diff(old, new, page)}")
            return None
        backup = self.backups.save(page, old, f"{action}: {detail}")
        await self.space.replace(page, old, new)
        if record:
            self._record(action, page, detail, backup.id)
        return backup

    async def create(
        self, page: str, content: str, *, action: str, detail: str, agent_owned: bool = False
    ) -> None:
        self.check(page, agent_owned=agent_owned)
        if self.dry_run:
            self.out(f"--- dry run: {action} {page} (new page): {detail}\n{content}")
            return
        await self.space.create(page, content)
        self._record(action, page, detail)

    async def delete(self, page: str, old: str, *, action: str, detail: str) -> Backup | None:
        self.check(page)
        if self.dry_run:
            self.out(f"--- dry run: {action} {page} (delete): {detail}")
            return None
        backup = self.backups.save(page, old, f"{action}: {detail}")
        await self.space.delete(page)
        self._record(action, page, detail, backup.id)
        return backup

    def _record(self, action: str, page: str, detail: str, backup: str = "") -> None:
        entry = LogEntry(datetime.now().astimezone(), action, page, detail, backup)
        log.info("%s %s: %s%s", action, page, detail, f" (backup {backup})" if backup else "")
        try:
            self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
            with (self.cfg.data_dir / "changes.jsonl").open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "time": entry.time.isoformat(timespec="seconds"),
                            "action": action,
                            "page": page,
                            "detail": detail,
                            "backup": backup,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError as exc:
            log.warning("cannot write changes.jsonl: %s", exc)
        self.pending.append(entry)

    async def flush_log(self) -> None:
        """Append pending entries to the monthly log page (best effort)."""
        if not self.pending or self.dry_run:
            self.pending.clear()
            return
        entries, self.pending = self.pending, []
        by_month: dict[str, list[LogEntry]] = {}
        for e in entries:
            by_month.setdefault(f"{e.time:%Y-%m}", []).append(e)
        for month, items in by_month.items():
            page = f"{self.cfg.pages.log.rstrip('/')}/{month}"
            lines = "\n".join(e.markdown() for e in items) + "\n"
            try:
                self.check(page, agent_owned=True)
                if await self.space.exists(page):
                    old = await self.space.read(page)
                    sep = "" if old.endswith("\n") or not old else "\n"
                    await self.space.replace(page, old, old + sep + lines)
                else:
                    await self.space.create(page, f"# Agent log {month}\n\n{lines}")
            except Exception as exc:  # noqa: BLE001 - the local log already has it
                log.warning("could not update %s: %s", page, exc)
