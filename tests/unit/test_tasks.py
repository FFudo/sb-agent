import json

import httpx2

from sbagent.llm.client import LLMClient
from sbagent.llm.tasks import BUNDLED, Tasks, load_prompt, render
from tests.fakes.fake_space import make_cfg


def test_all_bundled_prompts_load_and_have_no_unknown_placeholders():
    known = {
        "page",
        "content",
        "current",
        "vocabulary",
        "max_new",
        "rules",
        "candidates",
        "title",
        "folders",
    }
    for f in BUNDLED.glob("*.md"):
        if f.name == "README.md":
            continue
        system, user = load_prompt(f.stem)
        assert user
        import re

        assert set(re.findall(r"\{\{(\w+)\}\}", system + user)) <= known, f.name


def test_prompt_override_dir(tmp_path):
    (tmp_path / "fix.md").write_text("SYS\n### USER\nFix: {{content}}")
    system, user = load_prompt("fix", tmp_path)
    assert system == "SYS" and render(user, {"content": "x"}) == "Fix: x"
    assert load_prompt("tags", tmp_path)[1]  # falls back to the bundled file


def _client(answers: list[dict], seen: list[dict], cfg) -> LLMClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        content = json.dumps(answers.pop(0))
        return httpx2.Response(
            200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        )

    return LLMClient(cfg.llm, transport=httpx2.MockTransport(handler))


async def test_tasks_send_schema_and_validate(tmp_path):
    cfg = make_cfg(tmp_path)
    seen: list[dict] = []
    answers = [
        {"folder": "Garten/", "title": "Gurken"},
        {"links": ["A", "not-a-candidate"]},
        {"text": "Fixed."},
        {"summary": "  Ein   Satz. "},
    ]
    async with _client(answers, seen, cfg) as llm:
        t = Tasks(cfg, llm)
        assert await t.place("g", "text", {"Garten/": 3}, "") == ("Garten/", "Gurken")
        assert await t.pick_links("P", "text", [("A", "s"), ("B", "")], "") == ["A"]
        assert await t.fix("Fixd.") == "Fixed."
        assert await t.summarize("P", "x") == "Ein Satz."
    schema = seen[0]["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["folder"]["enum"] == ["", "Garten/"]
    assert seen[0]["messages"][0]["role"] == "system"
    assert "Garten/: 3" in seen[0]["messages"][1]["content"]
