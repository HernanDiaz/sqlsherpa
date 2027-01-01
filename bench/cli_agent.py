"""Agente alternativo: el CLI de Claude Code en modo headless (`claude -p`).

Usa la sesión con la que el CLI tiene iniciada sesión (p. ej. una suscripción),
sin clave de API. Claude Code arranca el servidor MCP del brazo; se le quitan
sus herramientas propias, sus ajustes y su prompt de sistema para que el
contexto extra sea pequeño e igual en todos los brazos.

Diferencia con el modo API: el agente entrega la consulta final en un bloque
```sql al final de su respuesta, en vez de con la herramienta submit_sql.
"""
import asyncio
import glob
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from .agent import build_prompt
from .config import ROOT

SYSTEM = (
    "You answer questions about a PostgreSQL database by writing one SQL query. "
    "The query must return only the columns the question asks for, in that order. "
    "Use the available tools to explore the database as needed; do not guess table or column names. "
    "When you are done, end your reply with the final query in a single ```sql code block."
)

SERVER_NAME = "arm"
SQL_BLOCK = re.compile(r"```sql\s*(.*?)```", re.S | re.I)
# Variables que la app de escritorio pasa a sus sesiones; el proceso hijo usa su propio inicio de sesión.
HOST_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_AGENT_SDK_", "ANTHROPIC_BASE_URL")


def find_cli() -> str:
    if os.environ.get("CLAUDE_CLI"):
        return os.environ["CLAUDE_CLI"]
    found = shutil.which("claude")
    if found:
        return found
    pattern = os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude-code", "*", "*", "claude.exe")
    candidates = sorted(glob.glob(pattern), key=os.path.getmtime)
    if not candidates:
        raise SystemExit("No encuentro el CLI de Claude Code. Define CLAUDE_CLI con su ruta.")
    return candidates[-1]


def write_mcp_config(arm: dict) -> Path:
    command = arm["command"]
    if command == "python":
        command = sys.executable
    else:
        command = shutil.which(command) or command
    env = dict(arm["env"])
    env["PYTHONPATH"] = str(ROOT)
    config = {"mcpServers": {SERVER_NAME: {"command": command, "args": arm["args"], "env": env}}}
    fd, path = tempfile.mkstemp(prefix="sqlsherpa-mcp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(config, f)
    return Path(path)


def extract_sql(text: str) -> str | None:
    blocks = SQL_BLOCK.findall(text or "")
    if blocks:
        return blocks[-1].strip().rstrip(";").strip() or None
    stripped = (text or "").strip()
    if re.match(r"(?is)^(select|with)\b", stripped):
        return stripped.rstrip(";")
    return None


_WORKDIR: str | None = None


def _workdir() -> str:
    """Carpeta vacía desde la que se lanza el CLI.

    Python antepone el directorio actual a sys.path, así que lanzar desde una
    carpeta compartida (p. ej. %TEMP%) puede cargar un `bench.py` ajeno en lugar
    del paquete del benchmark.
    """
    global _WORKDIR
    if _WORKDIR is None:
        _WORKDIR = tempfile.mkdtemp(prefix="sqlsherpa-cli-")
    return _WORKDIR


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if not k.startswith(HOST_ENV_PREFIXES)}


def _tool_result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


async def run_task(cli: str, mcp_config: Path, task: dict, model: str, effort: str, max_steps: int,
                   timeout_s: int = 600) -> dict:
    out = {
        "status": "no_submit", "sql": None, "steps": 0, "tool_calls": 0, "tool_errors": 0,
        "truncated_results": 0, "input_tokens": 0, "output_tokens": 0, "tool_result_chars": 0,
        "cost_usd": None, "trace": [],
    }
    cmd = [
        cli, "-p", build_prompt(task),
        "--output-format", "stream-json", "--verbose",
        "--model", model, "--effort", effort,
        "--system-prompt", SYSTEM,
        "--tools", "",
        "--mcp-config", str(mcp_config), "--strict-mcp-config",
        "--allowedTools", f"mcp__{SERVER_NAME}",
        "--setting-sources", "",
        "--no-session-persistence",
        "--max-turns", str(max_steps),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=_child_env(), cwd=_workdir(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        out.update(status="timeout")
        return out

    final = None
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        content = (event.get("message") or {}).get("content") or []
        if kind == "system" and event.get("subtype") == "init":
            servers = {m.get("name"): m.get("status") for m in event.get("mcp_servers") or []}
            out["mcp_status"] = servers.get(SERVER_NAME, "missing")
        elif kind == "assistant":
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    out["tool_calls"] += 1
                    # Traza compacta para analizar fallos: herramienta, argumentos y comienzo del resultado.
                    out["trace"].append({"tool": b.get("name", "").split("__")[-1],
                                         "args": json.dumps(b.get("input"), ensure_ascii=False)[:600]})
        elif kind == "user":
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out["tool_errors"] += int(bool(b.get("is_error")))
                    text = _tool_result_text(b)
                    out["tool_result_chars"] += len(text)
                    if out["trace"] and "result" not in out["trace"][-1]:
                        out["trace"][-1]["result"] = text[:600]
        elif kind == "result":
            final = event

    if final is None:
        out.update(status="cli_error", error=stderr.decode("utf-8", errors="replace")[-500:])
        return out

    # Suma de todos los modelos que intervinieron, igual que en el modo API:
    # entrada sin caché + escrita en caché + leída de caché, y salida.
    for usage in (final.get("modelUsage") or {}).values():
        out["input_tokens"] += (usage.get("inputTokens", 0) + usage.get("cacheReadInputTokens", 0)
                                + usage.get("cacheCreationInputTokens", 0))
        out["output_tokens"] += usage.get("outputTokens", 0)
    out["steps"] = final.get("num_turns", 0)
    out["cost_usd"] = final.get("total_cost_usd")

    if out.get("mcp_status") != "connected":
        # Sin herramientas la tarea no mide el brazo: se marca para poder excluirla o repetirla.
        out["status"] = "mcp_failed"
    elif final.get("is_error") or final.get("subtype") != "success":
        out.update(status=final.get("subtype") or "cli_error",
                   error=str(final.get("result") or final.get("api_error_status"))[:300])
        if final.get("subtype") == "error_max_turns":
            out["status"] = "max_steps"
    out["sql"] = extract_sql(final.get("result", ""))
    if out["sql"] and out["status"] == "no_submit":
        out["status"] = "submitted"
    return out
