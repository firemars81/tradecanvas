"""Доступ к MCP-серверу по HTTP: у каждого пользователя свой токен."""

from __future__ import annotations

import hmac
import os

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

MIN_TOKEN_LENGTH = 32


def parse_tokens(raw: str) -> dict[str, str]:
    """Разбирает строку вида ``ivan:токен1,olga:токен2`` в {имя: токен}."""
    users: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        name, _, token = (part.strip() for part in item.partition(":"))
        if not name or len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"MCP_AUTH_TOKENS: нужен вид имя:токен, токен не короче {MIN_TOKEN_LENGTH} символов"
            )
        if name in users or token in users.values():
            raise ValueError("MCP_AUTH_TOKENS: имена и токены не должны повторяться")
        users[name] = token
    return users


class StaticTokenVerifier:
    def __init__(self, users: dict[str, str]) -> None:
        self._users = users

    async def verify_token(self, token: str) -> AccessToken | None:
        found = None
        for name, known in self._users.items():
            if hmac.compare_digest(token.encode(), known.encode()):
                found = name
        return AccessToken(token=token, client_id=found, scopes=[]) if found else None


def http_auth_options() -> dict[str, object]:
    """Параметры авторизации для MCPServer. Пусто, если токены не заданы."""
    users = parse_tokens(os.environ.get("MCP_AUTH_TOKENS", ""))
    if not users:
        return {}
    public_url = os.environ.get("MCP_PUBLIC_URL", "http://localhost:3001").rstrip("/")
    return {
        "token_verifier": StaticTokenVerifier(users),
        "auth": AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}/mcp",
            validate_token_resource=False,  # токены выданы только для этого сервера
        ),
    }
