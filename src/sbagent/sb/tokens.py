"""OAuth token + client registration storage in a single 0600 JSON file.

Besides what the MCP SDK hands us, we record the absolute expiry time of the
access token. The SDK only keeps ``expires_in`` (relative), so after a restart it
would otherwise treat an expired token as valid, get a 401 and fall back to a
full interactive login instead of a silent refresh.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

log = logging.getLogger(__name__)

# Refresh a bit early so a token never expires mid-request.
EXPIRY_SKEW_SECONDS = 60


class FileTokenStorage:
    """Implements the MCP SDK ``TokenStorage`` protocol."""

    def __init__(self, path: Path, server_url: str):
        self.path = Path(path)
        self.server_url = server_url

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Token file %s unreadable (%s); treating as logged out", self.path, exc)
            return {}
        if data.get("server_url") not in (None, self.server_url):
            log.warning(
                "Token file belongs to %s, not %s; ignoring it",
                data.get("server_url"),
                self.server_url,
            )
            return {}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        data["server_url"] = self.server_url
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass  # e.g. a bind-mounted dir we don't own; the file itself is still 0600
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def has_tokens(self) -> bool:
        return bool(self._load().get("tokens"))

    def expires_at(self) -> float | None:
        return self._load().get("expires_at")

    def clear_tokens(self) -> None:
        data = self._load()
        data.pop("tokens", None)
        data.pop("expires_at", None)
        self._save(data)

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._load().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        data = self._load()
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        data["expires_at"] = (time.time() + tokens.expires_in) if tokens.expires_in else None
        data["obtained_at"] = time.time()
        self._save(data)
        log.debug("Stored OAuth tokens (expires_in=%s)", tokens.expires_in)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._load().get("client_info")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        data = self._load()
        data["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        self._save(data)
