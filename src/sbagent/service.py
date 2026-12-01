"""``agent serve``: the long-lived service.

One loop does all the work, one step at a time (the LLM serves one request at
a time anyway, and it keeps writes strictly ordered):

* every cycle: sync the map (only changed pages are read), handle uploads;
* every ``fix.poll_interval_seconds``: fix pages flagged ``agent: fix``;
* every ``import.poll_interval_seconds``: import settled pages from ``Inbox/``;
* every ``map.poll_interval_seconds``: summaries and the published map page.

Connection or login problems are logged and retried; the service never exits
because SilverBullet or the LLM is down.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from .agent import Agent, open_agent
from .config import Config
from .llm.client import LLMUnavailableError
from .ops import fixer, importer, mapping, setup
from .sb.client import SBUnavailableError, SpaceError
from .sb.oauth import LoginRequiredError

log = logging.getLogger(__name__)


@dataclass
class Job:
    id: int
    filename: str
    content: str = field(repr=False)
    status: str = "queued"  # queued | done | failed
    page: str = ""
    message: str = ""
    created: datetime = field(default_factory=lambda: datetime.now().astimezone())


class Service:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.queue: asyncio.Queue[Job] = asyncio.Queue()
        self.jobs: deque[Job] = deque(maxlen=50)
        self._ids = itertools.count(1)
        self.wake = asyncio.Event()
        self.started = time.time()
        self.heartbeat = time.time()
        self.state: dict[str, object] = {
            "silverbullet": "unknown",
            "last_cycle": None,
            "last_error": "",
        }
        self._installed = False
        self._intervals = {
            "fix": cfg.fix.poll_interval_seconds,
            "inbox": cfg.import_.poll_interval_seconds,
            "map": cfg.map.poll_interval_seconds,
        }

    def submit(self, filename: str, content: str) -> Job:
        job = Job(next(self._ids), filename, content)
        self.jobs.appendleft(job)
        self.queue.put_nowait(job)
        self.wake.set()
        return job

    def health(self) -> tuple[bool, dict[str, object]]:
        stall_limit = max(300.0, 3 * max(self._intervals.values()))
        # A long LLM job keeps the loop busy; it only counts as stuck after a generous limit.
        alive = time.time() - self.heartbeat < max(stall_limit, self.cfg.llm.timeout_seconds * 4)
        info = {
            "status": "ok" if alive else "stalled",
            **self.state,
            "queued_uploads": self.queue.qsize(),
            "uptime_seconds": int(time.time() - self.started),
        }
        return alive, info

    def _beat(self) -> None:
        """Heartbeat, also as a file so a Docker healthcheck works without the web page."""
        self.heartbeat = time.time()
        _, info = self.health()
        try:
            path = self.cfg.data_dir / "heartbeat.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"time": self.heartbeat, **info}, default=str), "utf-8")
        except OSError:
            pass

    async def run(self) -> None:
        web_task = None
        if self.cfg.web.enabled:
            if not self.cfg.web.token:
                log.error("web.enabled is true but web.token is empty: upload page NOT started")
            else:
                from .web import serve_web

                web_task = asyncio.create_task(serve_web(self), name="web")
        log.info(
            "service started (dry_run=%s, write_prefixes=%s)",
            self.cfg.dry_run,
            self.cfg.silverbullet.write_prefixes or "any",
        )
        next_due = dict.fromkeys(self._intervals, 0.0)
        try:
            while True:
                now = time.monotonic()
                due = {k for k, t in next_due.items() if t <= now}
                # Uploads start a cycle at once, unless the last one failed (then wait for the
                # next scheduled one instead of hammering an unreachable server).
                if due or (not self.queue.empty() and not self.state["last_error"]):
                    await self.cycle(due)
                    for k in due:
                        next_due[k] = time.monotonic() + self._intervals[k]
                self._beat()
                if web_task is not None and web_task.done() and not web_task.cancelled():
                    exc = web_task.exception()
                    log.error("upload page stopped: %s", exc)
                    web_task = None
                wait = max(1.0, min(next_due.values()) - time.monotonic())
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=wait)
                except TimeoutError:
                    pass
        finally:
            if web_task is not None:
                web_task.cancel()

    async def cycle(self, due: set[str]) -> None:
        try:
            async with open_agent(self.cfg) as agent:
                self.state["silverbullet"] = "ok"
                await self._work(agent, due)
            self.state["last_error"] = ""
        except LoginRequiredError as exc:
            if self.state["silverbullet"] != "login required":
                log.error("SilverBullet login required: %s", exc)
            self.state["silverbullet"] = "login required"
            self.state["last_error"] = str(exc)
        except SBUnavailableError as exc:
            log.warning("%s; retrying later", exc)
            self.state["silverbullet"] = "unreachable"
            self.state["last_error"] = str(exc)
        except SpaceError as exc:
            log.error("%s", exc)
            self.state["silverbullet"] = "space error"
            self.state["last_error"] = str(exc)
        except LLMUnavailableError as exc:
            log.warning("LLM unavailable: %s; retrying later", exc)
            self.state["last_error"] = f"LLM unavailable: {exc}"
        except Exception as exc:
            log.exception("cycle failed")
            self.state["last_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            self.state["last_cycle"] = datetime.now().astimezone().isoformat(timespec="seconds")

    async def _work(self, agent: Agent, due: set[str]) -> None:
        if not self._installed:
            await setup.install_pages(agent)
            self._installed = True
        stats = await mapping.sync(agent, summaries=False)

        while not self.queue.empty():
            job = self.queue.get_nowait()
            try:
                res = await importer.import_note(agent, job.filename, job.content)
                job.status = "done" if res.ok else "failed"
                job.page, job.message = res.page, res.message
            except LLMUnavailableError:
                self.queue.put_nowait(job)  # keep it for the next cycle
                raise
            except Exception as exc:  # noqa: BLE001
                job.status, job.message = "failed", str(exc)
                log.warning("upload %s failed: %s", job.filename, exc)
            finally:
                job.content = job.content if job.status == "queued" else ""
            await agent.writer.flush_log()

        if "fix" in due:
            flagged = [i.name for i in stats.infos if i.flag in ("fix", "fixing")]
            if flagged:
                await fixer.process_flagged(agent, flagged)
                await agent.writer.flush_log()
        if "inbox" in due:
            await importer.process_inbox(agent, stats.infos)
            await agent.writer.flush_log()
        if "map" in due:
            n = await mapping.summarize_pending(agent) if self.cfg.map.summaries else 0
            if self.cfg.map.publish_page and (n or stats.changed or stats.removed):
                await mapping.publish(agent)


async def serve(cfg: Config) -> None:
    await Service(cfg).run()
