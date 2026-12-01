from pathlib import Path

import pytest
from pydantic import ValidationError

from sbagent.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def test_example_config_is_valid():
    cfg = load_config(ROOT / "config.example.yaml", environ={})
    assert cfg.silverbullet.mcp_url == "https://silverbullet.example.lan/.mcp"
    assert cfg.fix.similarity_threshold == 0.9
    assert cfg.tags.max_new_per_note == 1
    assert cfg.import_.inbox_folder == "Inbox/"
    assert cfg.map.publish_page is False


def test_env_overrides(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("llm:\n  base_url: http://a/v1/\n")
    cfg = load_config(
        p,
        environ={
            "SBAGENT__LLM__BASE_URL": "http://llm-vm:11434/v1",
            "SBAGENT__LLM__EXTRA_PARAMS": "{options: {num_ctx: 16384}}",
            "SBAGENT__WEB__TOKEN": "s3cret",
            "SBAGENT__SILVERBULLET__WRITE_PREFIXES": "[Test/, Agent/]",
            "SBAGENT__DRY_RUN": "true",
            "OTHER": "ignored",
        },
    )
    assert cfg.llm.base_url == "http://llm-vm:11434/v1"
    assert cfg.llm.extra_params == {"options": {"num_ctx": 16384}}
    assert cfg.web.token == "s3cret"
    assert cfg.silverbullet.write_prefixes == ["Test/", "Agent/"]
    assert cfg.dry_run is True


def test_unknown_key_rejected(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("llm:\n  base_ulr: typo\n")
    with pytest.raises(ValidationError):
        load_config(p, environ={})


def test_derived_paths(tmp_path):
    cfg = load_config(None, environ={"SBAGENT__PATHS__DATA_DIR": str(tmp_path)})
    assert cfg.token_file == tmp_path / "oauth_tokens.json"
    assert cfg.db_path == tmp_path / "map.sqlite"
    assert cfg.backup_dir == tmp_path / "backups"


def test_llm_token_optional_and_from_env(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("llm:\n  base_url: http://x/v1\n")
    assert load_config(p, environ={}).llm.token.get_secret_value() == ""
    cfg = load_config(p, environ={"SBAGENT__LLM__TOKEN": "fromenv"})
    assert cfg.llm.token.get_secret_value() == "fromenv"
    p.write_text("llm:\n  token: infile\n")
    assert load_config(p, environ={}).llm.token.get_secret_value() == "infile"
