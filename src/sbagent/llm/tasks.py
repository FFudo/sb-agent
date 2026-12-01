"""The narrow, schema-validated jobs the LLM does. The program decides everything else."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..config import Config
from .client import LLMBadOutputError, LLMClient

log = logging.getLogger(__name__)

BUNDLED = Path(__file__).resolve().parent.parent / "prompts"
USER_MARK = "### USER"


def load_prompt(name: str, prompts_dir: Path | None = None) -> tuple[str, str]:
    for d in (prompts_dir, BUNDLED):
        if d is not None and (d / f"{name}.md").is_file():
            text = (d / f"{name}.md").read_text(encoding="utf-8")
            system, sep, user = text.partition(USER_MARK)
            if not sep:
                return "", text.strip()
            return system.strip(), user.strip()
    raise FileNotFoundError(f"prompt template {name}.md not found")


def render(template: str, values: dict[str, Any]) -> str:
    out = template
    for k, v in values.items():
        out = out.replace("{{" + k + "}}", str(v))
    return out


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


class Tasks:
    def __init__(self, cfg: Config, llm: LLMClient):
        self.cfg = cfg
        self.llm = llm

    # Rough budget: ~3 characters per token, keep room for the prompt and the answer.
    @property
    def content_budget(self) -> int:
        ctx = self.cfg.llm.context_size or 8192
        tokens = max(1000, ctx - self.cfg.llm.max_output_tokens - 1200)
        return min(tokens * 3, 24000)

    def clip(self, text: str, budget: int | None = None) -> str:
        b = budget or self.content_budget
        return text if len(text) <= b else text[:b] + "\n[…truncated]"

    async def _ask(self, name: str, values: dict[str, Any], schema: dict[str, Any], **kw) -> Any:
        system, user = load_prompt(name, self.cfg.prompts_dir)
        msgs = []
        if system:
            msgs.append({"role": "system", "content": render(system, values)})
        msgs.append({"role": "user", "content": render(user, values)})
        return await self.llm.chat_json(msgs, schema, **kw)

    async def summarize(self, page: str, content: str) -> str:
        value = await self._ask(
            "summarize",
            {"page": page, "content": self.clip(content, 8000)},
            _obj({"summary": {"type": "string"}}),
            max_tokens=1024,
        )
        return " ".join(str(value.get("summary", "")).split())[:300]

    async def suggest_tags(
        self, content: str, current: list[str], vocabulary: dict[str, int], rules: str
    ) -> list[str]:
        vocab = "\n".join(f"{t}: {n}" for t, n in list(vocabulary.items())[:150]) or "(none yet)"
        value = await self._ask(
            "tags",
            {
                "content": self.clip(content, 8000),
                "current": ", ".join(current) or "(none)",
                "vocabulary": vocab,
                "max_new": self.cfg.tags.max_new_per_note,
                "rules": rules or "(none)",
            },
            _obj({"tags": {"type": "array", "items": {"type": "string"}, "maxItems": 5}}),
            max_tokens=1024,
        )
        return [str(t) for t in value.get("tags", []) if isinstance(t, str)]

    async def pick_links(
        self, page: str, content: str, candidates: list[tuple[str, str]], rules: str
    ) -> list[str]:
        if not candidates:
            return []
        names = [n for n, _ in candidates]
        listing = "\n".join(f"- {n} — {s or '(no summary)'}" for n, s in candidates)
        value = await self._ask(
            "links",
            {
                "page": page,
                "content": self.clip(content, 8000),
                "candidates": listing,
                "rules": rules or "(none)",
            },
            _obj(
                {
                    "links": {
                        "type": "array",
                        "items": {"type": "string", "enum": names},
                        "maxItems": 5,
                    }
                }
            ),
            max_tokens=1024,
        )
        valid = set(names)
        return [n for n in value.get("links", []) if n in valid]

    async def place(
        self, title: str, content: str, folders: dict[str, int], rules: str
    ) -> tuple[str, str]:
        options = [""] + list(folders)
        listing = "\n".join(f"{f}: {n}" for f, n in folders.items()) or "(no folders yet)"
        value = await self._ask(
            "place",
            {
                "title": title,
                "content": self.clip(content, 6000),
                "folders": listing,
                "rules": rules or "(none)",
            },
            _obj({"folder": {"type": "string", "enum": options}, "title": {"type": "string"}}),
            max_tokens=1024,
        )
        folder = value.get("folder", "")
        new_title = str(value.get("title") or title).strip() or title
        return (folder if folder in options else ""), new_title

    async def fix(self, chunk: str) -> str:
        # The answer is about as long as the input; leave room for a reasoning model's thoughts.
        tokens = max(self.cfg.llm.max_output_tokens, len(chunk) // 2 + 1024)
        value = await self._ask(
            "fix", {"content": chunk}, _obj({"text": {"type": "string"}}), max_tokens=tokens
        )
        text = value.get("text")
        if not isinstance(text, str):
            raise LLMBadOutputError("fix answer has no text")
        return text
