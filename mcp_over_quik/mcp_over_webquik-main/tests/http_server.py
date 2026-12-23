"""Запускает настоящий MCP-сервер по HTTP, но с имитацией webQUIK вместо Сбера."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mcp_over_quik import client, server

client.WebQuikClient.ws_url = property(lambda _self: os.environ["FAKE_WEBQUIK_URL"])
client.build_ssl_context = lambda: None
server.main()
