"""OpenAI-compatible chat client for a local LLM.

Handles:
* structured output via ``response_format`` (json_schema → json_object → plain fallback),
* "thinking" models: ``<think>`` blocks, ``reasoning_content`` / ``reasoning`` fields,
  gpt-oss harmony channel markers,
* retries with exponential backoff on connection errors, 5xx and 429,
* one request at a time (a lock), since a 16 GB card serves a single slot well.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
import time
from dataclasses import dataclass
from typing import Any, Self

import httpx2

from ..config import LLMConfig
from ..util import deep_merge, retry_async

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLMUnavailableError(LLMError):
    """Server unreachable / overloaded (retryable)."""


class LLMBadOutputError(LLMError):
    """The model's answer could not be parsed / validated."""


@dataclass
class LLMReply:
    content: str
    reasoning: str
    finish_reason: str | None
    usage: dict[str, Any]
    seconds: float


_THINK_BLOCK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE)
_THINK_CLOSE = re.compile(r"</(think|thinking|reasoning)>", re.IGNORECASE)
_HARMONY_FINAL = "<|channel|>final<|message|>"  # gpt-oss raw output marker


def strip_reasoning(text: str) -> tuple[str, str]:
    """Return ``(answer, removed_reasoning)``."""
    if not text:
        return "", ""
    thoughts: list[str] = []
    if _HARMONY_FINAL in text:
        before, _, text = text.rpartition(_HARMONY_FINAL)
        thoughts.append(before)
        text = re.sub(r"<\|(end|return)\|>.*$", "", text, flags=re.DOTALL)

    def _grab(m: re.Match) -> str:
        thoughts.append(m.group(0))
        return ""

    text = _THINK_BLOCK.sub(_grab, text)
    # Unbalanced: template opened <think> in the prompt, model only emits the close tag.
    m = None
    for m in _THINK_CLOSE.finditer(text):
        pass
    if m is not None:
        thoughts.append(text[: m.end()])
        text = text[m.end() :]
    # Unterminated opening tag (truncated output): everything after it is reasoning.
    open_m = re.search(r"<(think|thinking|reasoning)>", text, re.IGNORECASE)
    if open_m:
        thoughts.append(text[open_m.start() :])
        text = text[: open_m.start()]
    return text.strip(), "\n".join(t.strip() for t in thoughts if t.strip())


_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


def extract_json(text: str) -> Any:
    """Parse a JSON value from a model answer (tolerates code fences / surrounding prose)."""
    s = text.strip()
    m = _FENCE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        return json.loads(s)
    except ValueError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start, end = s.find(open_c), s.rfind(close_c)
        if 0 <= start < end:
            try:
                return json.loads(s[start : end + 1])
            except ValueError:
                continue
    raise LLMBadOutputError(f"no valid JSON in model output: {text[:200]!r}")


def _retryable(exc: BaseException) -> bool:
    return isinstance(exc, (LLMUnavailableError, httpx2.TransportError))


def _tls_verify(cfg: LLMConfig) -> ssl.SSLContext | bool:
    if not cfg.verify_tls:
        return False
    if cfg.ca_bundle:
        return ssl.create_default_context(cafile=cfg.ca_bundle)
    return True


class LLMClient:
    def __init__(self, cfg: LLMConfig, *, transport: httpx2.AsyncBaseTransport | None = None):
        self.cfg = cfg
        headers = {"Content-Type": "application/json"}
        token = cfg.token.get_secret_value().strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx2.AsyncClient(
            headers=headers,
            timeout=httpx2.Timeout(30.0, read=cfg.timeout_seconds),
            verify=_tls_verify(cfg),
            transport=transport,
        )
        self._lock = asyncio.Lock()
        # Downgraded at runtime if the server rejects json_schema.
        self._structured_mode = cfg.structured_output

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    @property
    def root_url(self) -> str:
        """Server root without the ``/v1`` suffix (for /props, /api/version...)."""
        return re.sub(r"/v1/?$", "", self.cfg.base_url)

    def _response_format(self, schema: dict[str, Any] | None, mode: str) -> dict[str, Any] | None:
        if schema is None or mode == "none":
            return None
        if mode == "json_schema":
            return {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        return {"type": "json_object"}

    async def _post_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.cfg.base_url}/chat/completions"
        try:
            r = await self._http.post(url, json=body)
        except httpx2.TransportError as exc:
            raise LLMUnavailableError(f"cannot reach LLM at {url}: {exc}") from exc
        if r.status_code in (429, 502, 503, 504) or r.status_code >= 500:
            raise LLMUnavailableError(f"LLM server returned {r.status_code}: {r.text[:200]}")
        if r.status_code >= 400:
            raise LLMError(f"LLM request rejected ({r.status_code}): {r.text[:500]}")
        try:
            return r.json()
        except ValueError as exc:
            raise LLMUnavailableError(f"LLM returned non-JSON body: {r.text[:200]}") from exc

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LLMReply:
        """One chat completion (serialised, with retries)."""
        async with self._lock:
            return await retry_async(
                lambda: self._chat_once(messages, schema, max_tokens, temperature),
                retry_on=_retryable,
                attempts=self.cfg.max_retries,
                base_delay=self.cfg.retry_base_seconds,
                what="LLM request",
            )

    async def _chat_once(self, messages, schema, max_tokens, temperature) -> LLMReply:
        mode = self._structured_mode
        msgs = list(messages)
        if schema is not None and mode != "json_schema":
            # Without schema enforcement, spell the schema out for the model.
            msgs = msgs[:-1] + [
                {
                    **msgs[-1],
                    "content": msgs[-1]["content"]
                    + "\n\nAnswer with JSON only, matching this JSON schema:\n"
                    + json.dumps(schema, ensure_ascii=False),
                }
            ]
        body: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": msgs,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.cfg.max_output_tokens,
            "stream": False,
        }
        rf = self._response_format(schema, mode)
        if rf:
            body["response_format"] = rf
        body = deep_merge(body, self.cfg.extra_params)

        t0 = time.monotonic()
        try:
            data = await self._post_chat(body)
        except LLMError as exc:
            err = str(exc).lower()
            if (
                schema is not None
                and mode == "json_schema"
                and not isinstance(exc, LLMUnavailableError)
                and any(k in err for k in ("response_format", "json_schema", "schema", "grammar"))
            ):
                log.warning(
                    "LLM server rejected json_schema output (%s); falling back to json_object", exc
                )
                self._structured_mode = "json_object"
                return await self._chat_once(messages, schema, max_tokens, temperature)
            raise
        elapsed = time.monotonic() - t0

        try:
            choice = data["choices"][0]
            msg = choice.get("message") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMBadOutputError(f"unexpected LLM response shape: {str(data)[:300]}") from exc
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        if self.cfg.strip_think:
            content, stripped = strip_reasoning(content)
            reasoning = "\n".join(x for x in (reasoning, stripped) if x)
        return LLMReply(
            content=content,
            reasoning=reasoning,
            finish_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
            seconds=elapsed,
        )

    async def chat_json(
        self,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
        *,
        max_tokens: int | None = None,
        validate: Any = None,
    ) -> Any:
        """Chat and parse/validate a JSON answer; one corrective retry on bad output.

        ``validate`` is an optional callable (e.g. a pydantic ``model_validate``)
        that raises on invalid data and returns the validated value.
        """
        last_err: Exception | None = None
        convo = list(messages)
        for _ in range(2):
            reply = await self.chat(convo, schema=schema, max_tokens=max_tokens, temperature=0)
            try:
                value = extract_json(reply.content)
                return validate(value) if validate else value
            except Exception as exc:  # noqa: BLE001 - parse or validation error
                last_err = exc
                if reply.finish_reason == "length":
                    log.warning("LLM output truncated (max_tokens reached)")
                convo = convo + [
                    {"role": "assistant", "content": reply.content[:2000]},
                    {
                        "role": "user",
                        "content": f"That was not valid ({exc}). Reply with valid JSON only.",
                    },
                ]
        raise LLMBadOutputError(f"invalid structured answer after retry: {last_err}")

    async def probe(self) -> dict[str, Any]:
        """Collect server facts for `agent check` (best effort, never raises)."""
        info: dict[str, Any] = {"base_url": self.cfg.base_url, "model": self.cfg.model}

        async def get(url: str) -> Any:
            try:
                r = await self._http.get(url, timeout=10)
                return r.json() if r.status_code == 200 else None
            except Exception:  # noqa: BLE001
                return None

        models = await get(f"{self.cfg.base_url}/models")
        if models is None:
            info["reachable"] = False
            return info
        info["reachable"] = True
        ids = [m.get("id") for m in (models.get("data") or []) if isinstance(m, dict)]
        info["models"] = ids
        info["model_available"] = self.cfg.model in ids or len(ids) == 1

        ollama = await get(f"{self.root_url}/api/version")
        if isinstance(ollama, dict) and "version" in ollama:
            info["server"] = f"ollama {ollama['version']}"
            ps = await get(f"{self.root_url}/api/ps")
            for m in (ps or {}).get("models", []) if isinstance(ps, dict) else []:
                is_ours = self.cfg.model in (m.get("name"), m.get("model"))
                if is_ours and m.get("context_length"):
                    info["server_context"] = m["context_length"]
        else:
            props = await get(f"{self.root_url}/props")
            if isinstance(props, dict):
                info["server"] = "llama.cpp"
                dgs = props.get("default_generation_settings") or {}
                if dgs.get("n_ctx"):
                    info["server_context"] = dgs["n_ctx"]
                info["slots"] = props.get("total_slots")
        return info

    async def effective_context(self) -> int:
        """Configured context size, or the server's if configured as 0."""
        if self.cfg.context_size > 0:
            return self.cfg.context_size
        return int((await self.probe()).get("server_context") or 8192)
