"""``agent login``, ``agent check`` and ``agent tools``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from ..config import Config
from ..llm.client import LLMClient, LLMError
from ..sb.client import MCPToolError, SBClient, SpaceError
from ..sb.oauth import LoginRequiredError, build_provider, describe_token_state

log = logging.getLogger(__name__)

OK, FAIL, WARN = "OK  ", "FAIL", "WARN"


def _line(status: str, label: str, detail: str = "") -> None:
    print(f"[{status}] {label}{(': ' + detail) if detail else ''}")


async def _login(cfg: Config, force: bool) -> int:
    _, storage = build_provider(cfg, interactive=True)
    if force and storage.has_tokens():
        storage.clear_tokens()
        print("Old tokens removed.", file=sys.stderr)
    print(f"Connecting to {cfg.silverbullet.mcp_url} ...", file=sys.stderr)
    async with SBClient(cfg, interactive=True) as sb:
        tools = await sb.list_tools()
    print(f"\nLogged in. {describe_token_state(storage)}.")
    print(
        f"Tokens stored in {cfg.token_file} (mode 0600). MCP tools: {', '.join(t['name'] for t in tools)}"
    )
    return 0


def cmd_login(cfg: Config, args: argparse.Namespace) -> int:
    try:
        return asyncio.run(_login(cfg, args.force))
    except LoginRequiredError as exc:
        print(f"Login failed: {exc}", file=sys.stderr)
        return 1


async def _check_mcp(cfg: Config) -> bool:
    _, storage = build_provider(cfg, interactive=False)
    _line(OK if storage.has_tokens() else FAIL, "OAuth", describe_token_state(storage))
    try:
        async with SBClient(cfg) as sb:
            info = sb.server_info
            srv = info.get("server") or {"name": "SilverBullet"}
            _line(
                OK,
                "MCP connect",
                f"{srv.get('name')} {srv.get('version', '')}".strip()
                + f" (protocol {info.get('protocol_version')})",
            )
            try:
                space = await sb.resolve_space()
                _line(OK, "Space", f"{space.name} ({space.id})")
                _line(
                    OK if space.runtime else FAIL,
                    "Space runtime (lua tool)",
                    "available" if space.runtime else "missing: enable the Runtime API",
                )
            except SpaceError as exc:
                _line(FAIL, "Space", str(exc))
                return False
            tools = {t["name"] for t in await sb.list_tools()}
            _line(OK, "MCP tools", ", ".join(sorted(tools)))
            expected = {"help", "read", "write", "edit", "search", "lua"}
            missing = expected - tools
            if missing:
                _line(FAIL, "MCP tools missing", ", ".join(sorted(missing)))
            if "help" in tools:
                try:
                    res = await sb.call("help", {}, with_space=False)
                    first = (res.text or json.dumps(res.structured))[:300].replace("\n", " ")
                    _line(OK, "MCP help", first + ("…" if len(first) == 300 else ""))
                except MCPToolError as exc:
                    _line(WARN, "MCP help", str(exc))
            return not missing and await _check_space_api(cfg, sb)
    except LoginRequiredError as exc:
        _line(FAIL, "MCP connect", str(exc))
    except Exception as exc:
        log.debug("MCP check failed", exc_info=True)
        _line(FAIL, "MCP connect", f"{type(exc).__name__}: {exc}")
    return False


async def _check_space_api(cfg: Config, sb: SBClient) -> bool:
    """Read-only test of the Lua calls the agent's page operations rely on."""
    from ..sb.space import MCPSpace

    space = MCPSpace(sb, cfg.fix.flag_key)
    try:
        pages = await space.list_pages()
        flagged = sum(1 for p in pages if p.flag)
        _line(
            OK, "Page listing (lua)", f"{len(pages)} pages via {space._source}, {flagged} flagged"
        )
        if pages:
            sample = next((p for p in pages if p.name == "index"), pages[0])
            text = await space.read(sample.name)
            _line(OK, "Page read (lua)", f"{sample.name}: {len(text)} characters")
            _line(
                OK if await space.exists(sample.name) else FAIL,
                "Page exists (lua)",
                sample.name,
            )
        return True
    except MCPToolError as exc:
        _line(FAIL, "Page access (lua)", str(exc))
        return False


def _report_context(cfg: Config, ctx: int | None, server: str | None) -> None:
    want = cfg.llm.context_size
    if ctx and want and ctx < want:
        hint = (
            "set OLLAMA_CONTEXT_LENGTH on the Ollama server"
            if server and server.startswith("ollama")
            else "start llama-server with a larger -c"
        )
        _line(
            WARN,
            "LLM context",
            f"server uses {ctx} tokens but config says {want}: long prompts would be cut. "
            f"Either {hint}, or lower llm.context_size to {ctx}",
        )
    elif ctx:
        _line(OK, "LLM context", f"server {ctx}, config {want}")
    else:
        _line(WARN, "LLM context", f"could not read from server; assuming config {want}")


async def _check_llm(cfg: Config) -> bool:
    async with LLMClient(cfg.llm) as llm:
        info = await llm.probe()
        if not info.get("reachable"):
            _line(FAIL, "LLM reachable", f"no answer from {cfg.llm.base_url}/models")
            return False
        _line(
            OK,
            "LLM reachable",
            f"{info.get('server', 'OpenAI-compatible server')} at {cfg.llm.base_url}",
        )
        if info.get("model_available"):
            _line(OK, "LLM model", cfg.llm.model)
        else:
            _line(FAIL, "LLM model", f"{cfg.llm.model!r} not in {info.get('models')}")
            return False
        schema = {
            "type": "object",
            "properties": {
                "language": {"type": "string", "enum": ["de", "en"]},
                "ok": {"type": "boolean"},
            },
            "required": ["language", "ok"],
            "additionalProperties": False,
        }
        try:
            reply = await llm.chat(
                [
                    {
                        "role": "user",
                        "content": 'Which language is "Guten Morgen, wie geht es dir?" '
                        'Answer as JSON {"language": "de"|"en", "ok": true}.',
                    }
                ],
                schema=schema,
                max_tokens=512,
            )
        except LLMError as exc:
            _line(FAIL, "LLM structured output", str(exc))
            return False
        try:
            from ..llm.client import extract_json

            value = extract_json(reply.content)
            good = value.get("language") == "de"
            _line(
                OK if good else WARN,
                "LLM structured output",
                f"{value} in {reply.seconds:.1f}s, mode={llm._structured_mode}"
                + (f", reasoning {len(reply.reasoning)} chars stripped" if reply.reasoning else ""),
            )
            # Ollama only reports the context of a *loaded* model, so ask again now.
            _report_context(cfg, (await llm.probe()).get("server_context"), info.get("server"))
            return True
        except LLMError as exc:
            _line(FAIL, "LLM structured output", f"{exc}")
            return False


async def _check(cfg: Config, which: str) -> int:
    ok = True
    if which in ("all", "mcp"):
        ok &= await _check_mcp(cfg)
    if which in ("all", "llm"):
        ok &= await _check_llm(cfg)
    print("\nAll checks passed." if ok else "\nSome checks failed.")
    return 0 if ok else 1


def cmd_check(cfg: Config, args: argparse.Namespace) -> int:
    return asyncio.run(_check(cfg, args.only))


async def _tools(cfg: Config, out: Path | None, help_out: Path) -> int:
    async with SBClient(cfg) as sb:
        tools = await sb.list_tools()
        info = sb.server_info
        help_text: str | None = None
        try:
            res = await sb.call("help", {}, with_space=False)
            help_text = res.text or json.dumps(res.structured, indent=2, ensure_ascii=False)
        except MCPToolError as exc:
            help_text = f"(help failed: {exc})"
    dump: dict[str, Any] = {"server": info, "tools": tools}
    text = json.dumps(dump, indent=2, ensure_ascii=False)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"Tool schemas written to {out}", file=sys.stderr)
    else:
        print(text)
    # `help` lists your spaces and skill pages: personal, so it goes to the data dir, not git.
    help_out.parent.mkdir(parents=True, exist_ok=True)
    help_out.write_text(help_text or "", encoding="utf-8")
    print(f"`help` output written to {help_out}", file=sys.stderr)
    for t in tools:
        props = (t.get("inputSchema") or {}).get("properties", {})
        req = set((t.get("inputSchema") or {}).get("required", []))
        args = ", ".join(f"{k}{'' if k in req else '?'}" for k in props)
        print(f"  {t['name']}({args})", file=sys.stderr)
    return 0


def cmd_tools(cfg: Config, args: argparse.Namespace) -> int:
    try:
        return asyncio.run(
            _tools(cfg, Path(args.out) if args.out else None, cfg.data_dir / "mcp-help.txt")
        )
    except LoginRequiredError as exc:
        print(str(exc), file=sys.stderr)
        return 1


READ_ONLY_TOOLS = {"help", "read", "search", "screenshot"}


async def _call(cfg: Config, tool: str, raw_args: str, allow_write: bool) -> int:
    try:
        arguments = json.loads(raw_args) if raw_args else {}
    except ValueError as exc:
        print(f"Arguments must be JSON: {exc}", file=sys.stderr)
        return 2
    if tool not in READ_ONLY_TOOLS and not allow_write:
        print(f"'{tool}' can change the space; add --allow-write to run it.", file=sys.stderr)
        return 2
    async with SBClient(cfg) as sb:
        res = await sb.call(tool, arguments, with_space=tool != "help")
    if res.text:
        print(res.text)
    if res.structured is not None:
        print("\n--- structuredContent ---")
        print(json.dumps(res.structured, indent=2, ensure_ascii=False))
    if res.images:
        print(f"\n({len(res.images)} image(s) returned, not shown)")
    return 0


def cmd_call(cfg: Config, args: argparse.Namespace) -> int:
    return asyncio.run(_call(cfg, args.tool, args.arguments, args.allow_write))
