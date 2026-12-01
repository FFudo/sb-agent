import json

import httpx2
import pytest

from sbagent.config import LLMConfig
from sbagent.llm.client import (
    LLMBadOutputError,
    LLMClient,
    LLMUnavailableError,
    extract_json,
    strip_reasoning,
)


@pytest.mark.parametrize(
    "raw, answer",
    [
        ('<think>hmm</think>\n{"a":1}', '{"a":1}'),
        ("<THINK>x\ny</THINK>Hallo", "Hallo"),
        ("reasoning without open tag</think>final", "final"),
        ("answer<think>truncated reasoning", "answer"),
        (
            "<|channel|>analysis<|message|>think<|end|><|start|>assistant<|channel|>final<|message|>Done<|return|>",
            "Done",
        ),
        ("plain", "plain"),
    ],
)
def test_strip_reasoning(raw, answer):
    assert strip_reasoning(raw)[0] == answer


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Sure! {"a": 3} hope that helps') == {"a": 3}
    assert extract_json("[1,2]") == [1, 2]
    with pytest.raises(LLMBadOutputError):
        extract_json("no json here")


def _cfg(**kw) -> LLMConfig:
    base = {"base_url": "http://llm/v1", "model": "m", "max_retries": 2, "retry_base_seconds": 0.0}
    base.update(kw)
    return LLMConfig(**base)


def _reply(content: str, **msg) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "choices": [{"message": {"content": content, **msg}, "finish_reason": "stop"}],
            "usage": {},
        },
    )


async def test_chat_sends_schema_and_extra_params():
    seen = {}

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.update(json.loads(req.content))
        return _reply('{"ok": true}', reasoning_content="thinking...")

    cfg = _cfg(
        extra_params={"chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.5}
    )
    async with LLMClient(cfg, transport=httpx2.MockTransport(handler)) as llm:
        r = await llm.chat([{"role": "user", "content": "hi"}], schema={"type": "object"})
    assert seen["response_format"]["type"] == "json_schema"
    assert seen["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["temperature"] == 0.5  # extra_params win
    assert r.content == '{"ok": true}' and r.reasoning == "thinking..."


async def test_retry_on_503_then_success():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx2.Response(503, text="loading") if calls["n"] == 1 else _reply("hi")

    async with LLMClient(_cfg(), transport=httpx2.MockTransport(handler)) as llm:
        assert (await llm.chat([{"role": "user", "content": "x"}])).content == "hi"
    assert calls["n"] == 2


async def test_gives_up_after_retries():
    async with LLMClient(
        _cfg(), transport=httpx2.MockTransport(lambda r: httpx2.Response(503))
    ) as llm:
        with pytest.raises(LLMUnavailableError):
            await llm.chat([{"role": "user", "content": "x"}])


async def test_falls_back_to_json_object_when_schema_rejected():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if body.get("response_format", {}).get("type") == "json_schema":
            return httpx2.Response(400, text="unsupported response_format json_schema")
        return _reply('{"x": 1}')

    async with LLMClient(_cfg(), transport=httpx2.MockTransport(handler)) as llm:
        value = await llm.chat_json([{"role": "user", "content": "q"}], {"type": "object"})
    assert value == {"x": 1}
    assert bodies[-1]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in bodies[-1]["messages"][-1]["content"]


async def test_chat_json_corrective_retry_and_validation():
    answers = iter(["not json", '{"n": 5}'])

    def handler(req):
        return _reply(next(answers))

    def validate(v):
        assert v["n"] == 5
        return v["n"]

    async with LLMClient(_cfg(), transport=httpx2.MockTransport(handler)) as llm:
        assert (
            await llm.chat_json(
                [{"role": "user", "content": "q"}], {"type": "object"}, validate=validate
            )
            == 5
        )


async def _auth_header(cfg: LLMConfig) -> str | None:
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization")
        return _reply("ok")

    async with LLMClient(cfg, transport=httpx2.MockTransport(handler)) as llm:
        await llm.chat([{"role": "user", "content": "x"}])
    return seen["auth"]


async def test_bearer_token_sent_when_configured():
    assert await _auth_header(_cfg(token="s3cret")) == "Bearer s3cret"


async def test_no_auth_header_without_token():
    assert await _auth_header(_cfg()) is None
    assert await _auth_header(_cfg(token="  ")) is None
    assert await _auth_header(_cfg(token=None)) is None


async def test_api_key_alias_and_numeric_token():
    assert await _auth_header(_cfg(api_key="old")) == "Bearer old"
    assert await _auth_header(_cfg(token=123456)) == "Bearer 123456"


def test_token_never_in_repr():
    cfg = _cfg(token="s3cret")
    assert "s3cret" not in repr(cfg) and "s3cret" not in str(cfg.model_dump())
