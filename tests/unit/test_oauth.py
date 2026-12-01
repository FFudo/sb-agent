import stat
import time

import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from sbagent.config import load_config
from sbagent.sb.oauth import OAuthCallbackError, build_provider, parse_redirect
from sbagent.sb.tokens import FileTokenStorage

URL = "https://sb.example/.mcp"


def test_parse_full_redirect_url():
    r = parse_redirect(
        "http://localhost:8765/callback?code=abc&state=xyz&iss=https%3A%2F%2Fsb.example"
    )
    assert (r.code, r.state, r.iss) == ("abc", "xyz", "https://sb.example")


def test_parse_query_and_bare_code():
    assert parse_redirect("?code=c1&state=s1").code == "c1"
    assert parse_redirect("code=c2&state=s2").state == "s2"
    assert parse_redirect("  'rawcode'  ").code == "rawcode"


def test_parse_error_redirect():
    with pytest.raises(OAuthCallbackError, match="access_denied"):
        parse_redirect("http://localhost/callback?error=access_denied&error_description=nope")


def test_parse_missing_code():
    with pytest.raises(ValueError):
        parse_redirect("http://localhost/callback?state=only")


async def test_token_file_roundtrip_and_permissions(tmp_path):
    path = tmp_path / "sub" / "tokens.json"
    st = FileTokenStorage(path, URL)
    assert await st.get_tokens() is None
    await st.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
    await st.set_client_info(
        OAuthClientInformationFull(client_id="cid", redirect_uris=["http://localhost/cb"])
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    tok = await st.get_tokens()
    assert tok.access_token == "a" and tok.refresh_token == "r"
    assert (await st.get_client_info()).client_id == "cid"
    assert abs(st.expires_at() - (time.time() + 3600)) < 5
    st.clear_tokens()
    assert await st.get_tokens() is None
    assert (await st.get_client_info()).client_id == "cid"  # registration kept


async def test_token_file_for_other_server_ignored(tmp_path):
    path = tmp_path / "t.json"
    await FileTokenStorage(path, URL).set_tokens(OAuthToken(access_token="a"))
    assert await FileTokenStorage(path, "https://other/.mcp").get_tokens() is None


async def test_provider_restores_expiry_so_it_refreshes(tmp_path):
    cfg = load_config(
        None,
        environ={
            "SBAGENT__PATHS__DATA_DIR": str(tmp_path),
            "SBAGENT__SILVERBULLET__URL": "https://sb.example",
        },
    )
    provider, storage = build_provider(cfg, interactive=False)
    await storage.set_tokens(OAuthToken(access_token="old", refresh_token="r", expires_in=10))
    await storage.set_client_info(OAuthClientInformationFull(client_id="cid"))
    await provider._initialize()
    # 10s lifetime minus 60s skew -> already considered expired -> SDK will refresh, not re-login
    assert not provider.context.is_token_valid()
    assert provider.context.can_refresh_token()
