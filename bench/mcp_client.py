"""Arranca un servidor MCP por stdio y lo expone como herramientas para el agente."""
import os
import shutil
import sys
from contextlib import asynccontextmanager

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


class McpTools:
    def __init__(self, session: ClientSession, tools: list):
        self._session = session
        # Formato de herramientas de la Messages API.
        self.anthropic_tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
            for t in tools
        ]

    async def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Devuelve (texto, es_error)."""
        result = await self._session.call_tool(name, arguments)
        text = "\n".join(b.text for b in result.content if getattr(b, "type", "") == "text")
        return text, bool(result.is_error)


@asynccontextmanager
async def open_server(command: str, args: list[str], env: dict[str, str] | None = None):
    if command == "python":
        command = sys.executable
    else:
        # En Windows, `npx` es `npx.cmd`; which() resuelve la ruta real.
        command = shutil.which(command) or command
    params = StdioServerParameters(command=command, args=args, env={**os.environ, **(env or {})})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            yield McpTools(session, listed.tools)
