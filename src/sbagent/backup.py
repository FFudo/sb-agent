"""Local page backups: ``<data_dir>/backups/<url-quoted page>/<id>.md`` (+ ``<id>.json`` meta)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, unquote


@dataclass
class Backup:
    page: str
    id: str
    path: Path
    reason: str
    created: str

    def read(self) -> str:
        return self.path.read_text(encoding="utf-8")


class BackupStore:
    def __init__(self, root: Path):
        self.root = root

    def _dir(self, page: str) -> Path:
        return self.root / quote(page, safe="")

    def save(self, page: str, content: str, reason: str) -> Backup:
        d = self._dir(page)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        now = datetime.now(UTC)
        bid = now.strftime("%Y%m%dT%H%M%S%fZ")
        while (d / f"{bid}.md").exists():  # same microsecond: very unlikely, but never overwrite
            bid += "x"
        path = d / f"{bid}.md"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
        meta = {"page": page, "reason": reason, "created": now.isoformat(timespec="seconds")}
        (d / f"{bid}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return Backup(page, bid, path, reason, meta["created"])

    def pages(self) -> list[tuple[str, int]]:
        """``(page, number_of_backups)``, sorted by page name."""
        if not self.root.is_dir():
            return []
        out = []
        for d in self.root.iterdir():
            if d.is_dir():
                n = sum(1 for _ in d.glob("*.md"))
                if n:
                    out.append((unquote(d.name), n))
        return sorted(out)

    def list(self, page: str) -> list[Backup]:
        """Backups of one page, newest first."""
        d = self._dir(page)
        if not d.is_dir():
            return []
        out = []
        for p in d.glob("*.md"):
            meta: dict = {}
            mp = p.with_suffix(".json")
            if mp.is_file():
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8"))
                except ValueError:
                    meta = {}
            out.append(Backup(page, p.stem, p, meta.get("reason", ""), meta.get("created", "")))
        return sorted(out, key=lambda b: b.id, reverse=True)

    def get(self, page: str, bid: str | None = None) -> Backup | None:
        items = self.list(page)
        if bid is None:
            return items[0] if items else None
        return next((b for b in items if b.id == bid or b.id.startswith(bid)), None)
