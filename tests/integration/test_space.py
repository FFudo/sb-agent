import pytest

from sbagent.sb.client import SBClient, ToolResult
from sbagent.sb.space import MCPSpace, PageConflictError, lua_result, lua_str
from tests.fakes.fake_sb import make_fake_sb
from tests.fakes.fake_space import make_cfg


def test_lua_str_and_result_parsing():
    assert lua_str('a "b"\nc') == '"a \\"b\\"\\nc"'
    # Formats captured from SilverBullet (MCP protocol 2026-07-28).
    rows = ToolResult(text="3 results\n\n[1, 2, 3]", structured={"count": 3, "result": [1, 2, 3]})
    assert lua_result(rows) == [1, 2, 3]
    assert lua_result(ToolResult(text='"a\\nb"', structured={"result": "a\nb"})) == "a\nb"
    assert lua_result(ToolResult(text="false", structured={"result": False})) is False
    assert lua_result(ToolResult(text="{}", structured={"result": {}})) == {}
    # Text-only fallback.
    assert lua_result(ToolResult(text="2 results\n\n[1, 2]\nconsole line")) == [1, 2]
    assert lua_result(ToolResult(text='"text"')) == "text"
    assert lua_result(ToolResult(text="")) is None


async def test_mcp_space_roundtrip(tmp_path):
    srv, store = make_fake_sb({"index": "# Home\n", "Test/A": "---\nagent: fix\n---\nbody\n"})
    async with SBClient(make_cfg(tmp_path), server=srv) as sb:
        space = MCPSpace(sb)
        pages = {p.name: p for p in await space.list_pages()}
        assert set(pages) == {"index", "Test/A"}
        assert pages["Test/A"].flag == "fix" and pages["index"].flag == ""
        assert space._source == "index.pages()"
        assert await space.read("Test/A") == store["Test/A"]
        assert await space.exists("index") and not await space.exists("nope")

        await space.create("Test/B", "new\n")
        with pytest.raises(PageConflictError):
            await space.create("Test/B", "again\n")

        await space.replace("Test/B", "new\n", "newer\n")
        assert store["Test/B"] == "newer\n"
        with pytest.raises(PageConflictError):
            await space.replace("Test/B", "stale\n", "x\n")

        await space.delete("Test/B")
        assert "Test/B" not in store

    empty_srv, _ = make_fake_sb({})
    async with SBClient(make_cfg(tmp_path), server=empty_srv) as sb:
        assert await MCPSpace(sb).list_pages() == []
