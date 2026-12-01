"""``agent map|import|fix|restore|setup|serve``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from ..agent import open_agent
from ..backup import BackupStore
from ..config import Config
from ..ops import fixer, importer, mapping, setup


def _run(coro) -> int:
    return asyncio.run(coro)


async def _map(cfg: Config, summaries: bool, publish: bool) -> int:
    async with open_agent(cfg, llm=summaries) as agent:
        print("Syncing the map …", file=sys.stderr)
        stats = await mapping.sync(agent, summaries=summaries, max_summaries=10_000)
        print(
            f"{stats.pages} pages, {stats.changed} read, {stats.removed} removed, "
            f"{stats.summarized} summarised",
            file=sys.stderr,
        )
        if publish and not cfg.map.publish_page:
            await mapping.publish(agent)
        print(mapping.report(agent))
    return 0


def cmd_map(cfg: Config, args: argparse.Namespace) -> int:
    summaries = cfg.map.summaries and not args.no_llm
    return _run(_map(cfg, summaries, args.publish))


async def _import(cfg: Config, files: list[Path], folder: str | None) -> int:
    failed = 0
    async with open_agent(cfg) as agent:
        await mapping.sync(agent, summaries=False)
        for path in files:
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                print(f"[FAIL] {path}: {exc}")
                failed += 1
                continue
            res = await importer.import_note(agent, path.name, content, folder=folder)
            if res.ok:
                verb = "would create" if cfg.dry_run else "created"
                print(f"[OK  ] {path} → {verb} {res.page}: {res.message}")
            else:
                print(f"[FAIL] {path}: {res.message}")
                failed += 1
            await agent.writer.flush_log()
    return 1 if failed else 0


def cmd_import(cfg: Config, args: argparse.Namespace) -> int:
    files = []
    for f in args.files:
        p = Path(f)
        if p.is_dir():
            files += sorted(x for x in p.rglob("*") if x.suffix.lower() in (".md", ".markdown"))
        else:
            files.append(p)
    if not files:
        print("No Markdown files found.", file=sys.stderr)
        return 1
    return _run(_import(cfg, files, args.folder))


async def _fix(cfg: Config, page: str) -> int:
    async with open_agent(cfg) as agent:
        await mapping.sync(agent, summaries=False)
        try:
            res = await fixer.fix_page(agent, page, explicit=True)
        except fixer.FixRefusedError as exc:
            print(f"Not fixed: {exc}", file=sys.stderr)
            return 1
        if cfg.dry_run:
            print(f"(dry run) {res.describe()}")
        else:
            print(f"{page}: {res.describe()}" + ("" if res.written else " (nothing to change)"))
    return 0


def cmd_fix(cfg: Config, args: argparse.Namespace) -> int:
    return _run(_fix(cfg, args.page))


async def _restore(cfg: Config, page: str, version: str | None) -> int:
    store = BackupStore(cfg.backup_dir)
    backup = store.get(page, version)
    if backup is None:
        print(f"No backup {version or ''} for {page!r}.", file=sys.stderr)
        return 1
    async with open_agent(cfg, llm=False) as agent:
        print(f"{page}: {await setup.restore(agent, page, backup)}")
    return 0


def cmd_restore(cfg: Config, args: argparse.Namespace) -> int:
    store = BackupStore(cfg.backup_dir)
    if not args.page:
        pages = store.pages()
        if not pages:
            print(f"No backups in {cfg.backup_dir}.")
        for name, n in pages:
            print(f"{n:4d}  {name}")
        return 0
    if args.list:
        items = store.list(args.page)
        if not items:
            print(f"No backups for {args.page!r}.")
        for b in items:
            print(f"{b.id}  {b.created}  {b.reason}")
        return 0
    return _run(_restore(cfg, args.page, args.version_id))


async def _setup(cfg: Config, force: bool) -> int:
    async with open_agent(cfg, llm=False) as agent:
        done = await setup.install_pages(agent, force=force)
    print("Installed: " + ", ".join(done) if done else "Agent pages already present.")
    return 0


def cmd_setup(cfg: Config, args: argparse.Namespace) -> int:
    return _run(_setup(cfg, args.force))


def cmd_serve(cfg: Config, args: argparse.Namespace) -> int:
    from ..service import serve

    asyncio.run(serve(cfg))
    return 0
