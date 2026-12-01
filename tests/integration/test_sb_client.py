import pytest

from sbagent.config import load_config
from sbagent.sb.client import MCPToolError, SBClient, find_exception
from sbagent.sb.oauth import LoginRequiredError
from tests.fakes.fake_sb import make_fake_sb


@pytest.fixture
def cfg(tmp_path):
    return load_config(None, environ={"SBAGENT__PATHS__DATA_DIR": str(tmp_path)})


async def test_list_and_call_tools_in_process(cfg):
    srv, store = make_fake_sb({"Test/A": "# A"})
    async with SBClient(cfg, server=srv) as sb:
        names = {t["name"] for t in await sb.list_tools()}
        assert {"help", "read", "write"} <= names
        assert (await sb.call("read", {"page": "Test/A"})).text == "# A"
        await sb.call("write", {"page": "Test/B", "content": "b"})
        with pytest.raises(MCPToolError):
            await sb.call("read", {"page": "missing"})
    assert store["Test/B"] == "b"


async def test_noninteractive_without_tokens_fails_fast(cfg):
    with pytest.raises(LoginRequiredError, match="agent login"):
        async with SBClient(cfg):
            pass


def test_find_exception_in_groups():
    inner = LoginRequiredError("x")
    grp = ExceptionGroup("outer", [ValueError("a"), ExceptionGroup("in", [inner])])
    assert find_exception(grp, LoginRequiredError) is inner
    try:
        try:
            raise inner
        except LoginRequiredError as e:
            raise RuntimeError("wrapped") from e
    except RuntimeError as wrapped:
        assert find_exception(wrapped, LoginRequiredError) is inner


async def test_unreachable_server_gives_clear_error(cfg):
    from sbagent.sb.client import SBUnavailableError

    cfg.silverbullet.url = "http://127.0.0.1:9"  # discard port: connection refused
    with pytest.raises(SBUnavailableError, match="Cannot reach SilverBullet"):
        async with SBClient(cfg, interactive=True):
            pass


HELP_TEXT = """# Spaces

| Space | id | Runtime |
| --- | --- | --- |
| Notes | `07c1-aa` | yes |
| Work | `99-bb` | no |

Pass a space's name (or id) as `space`.

# Skills
| not | a | space |
"""


def test_parse_and_pick_space():
    from sbagent.sb.client import Space, SpaceError, parse_spaces, pick_space

    spaces = parse_spaces(HELP_TEXT)
    assert spaces == [Space("Notes", "07c1-aa", True), Space("Work", "99-bb", False)]
    assert pick_space(spaces, "Work").id == "99-bb"
    assert pick_space(spaces, "07c1-aa").name == "Notes"
    with pytest.raises(SpaceError, match="available: Notes, Work"):
        pick_space(spaces, "")
    with pytest.raises(SpaceError):
        pick_space(spaces, "Nope")
    assert pick_space(spaces[:1], "").name == "Notes"
