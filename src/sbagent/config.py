"""Configuration: one YAML file, overridable by environment variables.

Env override format: ``SBAGENT__<SECTION>__<KEY>=value`` (case-insensitive).
Values are parsed as YAML scalars/collections, so ``true``, ``42``,
``[a, b]`` and ``{k: v}`` work as expected.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator

ENV_PREFIX = "SBAGENT__"
DEFAULT_CONFIG_PATHS = ("config.yaml", "/config/config.yaml")
CONFIG_ENV = "SBAGENT_CONFIG"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SilverBulletConfig(_Section):
    url: str = "https://silverbullet.example"
    mcp_path: str = "/.mcp"
    space: str = ""
    verify_tls: bool = True
    ca_bundle: str = ""
    timeout_seconds: float = 60
    write_prefixes: list[str] = Field(default_factory=list)
    protected_prefixes: list[str] = Field(default_factory=lambda: ["Library/", "Agent/"])

    @field_validator("url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @property
    def mcp_url(self) -> str:
        return self.url + self.mcp_path


class OAuthConfig(_Section):
    token_file: str = ""
    client_name: str = "SilverBullet Note Agent"
    redirect_uri: str = "http://localhost:8765/callback"
    callback_listen_host: str = "0.0.0.0"
    callback_listen_port: int = 8765


class LLMConfig(_Section):
    base_url: str = "http://localhost:8080/v1"
    model: str = "local"
    # Optional bearer token (e.g. Traefik in front of Ollama). Empty = no Authorization header.
    # `api_key` is accepted as an alias. SecretStr keeps it out of logs/reprs.
    token: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("token", "api_key")
    )
    context_size: int = 16384
    max_output_tokens: int = 2048
    temperature: float = 0.2
    timeout_seconds: float = 300
    structured_output: Literal["json_schema", "json_object", "none"] = "json_schema"
    strip_think: bool = True
    extra_params: dict[str, Any] = Field(default_factory=dict)
    max_retries: int = 4
    retry_base_seconds: float = 2.0
    verify_tls: bool = True
    ca_bundle: str = ""

    @field_validator("base_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("token", mode="before")
    @classmethod
    def _token_to_str(cls, v: Any) -> Any:
        # YAML/env may parse an all-digit token as int; null means "no token".
        if v is None:
            return ""
        return str(v) if isinstance(v, int | float) else v


class PathsConfig(_Section):
    data_dir: str = "./data"
    prompts_dir: str = ""


class MapConfig(_Section):
    poll_interval_seconds: float = 60
    summaries: bool = True
    publish_page: bool = False
    page: str = "Agent/Map"


class TagsConfig(_Section):
    max_new_per_note: int = 1
    synonyms: list[list[str]] = Field(default_factory=list)


class LinkingConfig(_Section):
    on_import: bool = True
    on_fix: bool = True
    related_section: bool = False


class ImportConfig(_Section):
    inbox_enabled: bool = True
    inbox_folder: str = "Inbox/"
    poll_interval_seconds: float = 60
    marker_source: str = "import"


class FixConfig(_Section):
    poll_interval_seconds: float = 30
    similarity_threshold: float = Field(0.9, ge=0, le=1)
    flag_key: str = "agent"


class WebConfig(_Section):
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 8090
    token: str = ""


class PagesConfig(_Section):
    rules: str = "Agent/Rules"
    log: str = "Agent/Log"
    commands: str = "Library/Agent/Commands"


class LoggingConfig(_Section):
    level: str = "INFO"


class Config(_Section):
    silverbullet: SilverBulletConfig = Field(default_factory=SilverBulletConfig)
    oauth: OAuthConfig = Field(default_factory=OAuthConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    map: MapConfig = Field(default_factory=MapConfig)
    tags: TagsConfig = Field(default_factory=TagsConfig)
    linking: LinkingConfig = Field(default_factory=LinkingConfig)
    import_: ImportConfig = Field(default_factory=ImportConfig, alias="import")
    fix: FixConfig = Field(default_factory=FixConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    pages: PagesConfig = Field(default_factory=PagesConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    dry_run: bool = False

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @property
    def data_dir(self) -> Path:
        return Path(self.paths.data_dir).expanduser()

    @property
    def token_file(self) -> Path:
        if self.oauth.token_file:
            return Path(self.oauth.token_file).expanduser()
        return self.data_dir / "oauth_tokens.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "map.sqlite"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def prompts_dir(self) -> Path:
        if self.paths.prompts_dir:
            return Path(self.paths.prompts_dir).expanduser()
        return Path(__file__).resolve().parent / "prompts"


def _apply_env(data: dict[str, Any], environ: dict[str, str]) -> dict[str, Any]:
    for key, raw in environ.items():
        if not key.upper().startswith(ENV_PREFIX):
            continue
        parts = [p.lower() for p in key[len(ENV_PREFIX) :].split("__") if p]
        if not parts:
            continue
        try:
            value = yaml.safe_load(raw) if raw != "" else ""
        except yaml.YAMLError:
            value = raw
        node = data
        for p in parts[:-1]:
            if not isinstance(node.get(p), dict):
                node[p] = {}
            node = node[p]
        node[parts[-1]] = value
    return data


def find_config_path(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    env = os.environ.get(CONFIG_ENV)
    if env:
        return Path(env)
    for candidate in DEFAULT_CONFIG_PATHS:
        p = Path(candidate)
        if p.is_file():
            return p
    return None


def load_config(path: str | Path | None = None, environ: dict[str, str] | None = None) -> Config:
    """Load YAML (if any) and apply env overrides."""
    cfg_path = find_config_path(str(path) if path else None)
    data: dict[str, Any] = {}
    if cfg_path is not None:
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Config file not found: {cfg_path}")
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Config file {cfg_path} must contain a mapping")
        data = loaded
    data = _apply_env(data, dict(os.environ if environ is None else environ))
    return Config.model_validate(data)
