"""Agente alternativo: OpenAI Codex CLI en modo headless (`codex exec --json`).

Usa la sesión con la que Codex tiene iniciada sesión (p. ej. ChatGPT), sin
clave de API. Igual que con Claude Code, se le quitan el shell y el resto de
herramientas propias, se ignora la configuración del usuario y se sustituyen
sus instrucciones base por el mismo prompt de sistema corto, para que el único
contexto variable entre brazos sea el servidor MCP.

Diferencias con el runner de Claude Code:
- Codex no tiene límite de turnos: se corta por tiempo.
- `steps` = llamadas a herramientas + 1 (Codex no informa de las peticiones al modelo).
- Tokens: `input_tokens` de OpenAI ya incluye los leídos de caché; `output_tokens`
  incluye el razonamiento.
- Sin coste: con una sesión de ChatGPT no hay precio por llamada.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from .agent import build_prompt
from .cli_agent import SYSTEM, _child_env, _workdir, extract_sql
from .config import ROOT

SERVER_NAME = "arm"
DISABLED_FEATURES = [
    "shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use", "image_generation",
    "multi_agent", "view_image", "goals", "personality", "skill_search", "tool_suggest", "memories", "hooks",
]
# Codex lanza los servidores MCP con un entorno mínimo; npx necesita estas variables en Windows.
PASS_ENV = ["PATH", "PATHEXT", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC",
            "ProgramFiles", "HOMEDRIVE", "HOMEPATH"]


def find_cli() -> str:
    found = os.environ.get("CODEX_CLI") or shutil.which("codex")
    if not found:
        raise SystemExit("No encuentro el CLI de Codex. Define CODEX_CLI con su ruta.")
    return found


def _toml(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # cadenas y listas JSON son TOML válido


def server_overrides(arm: dict) -> list[str]:
    command = arm["command"]
    if command == "python":
        venv = ROOT / ".venv" / "Scripts" / "python.exe"
        command = str(venv if venv.exists() else sys.executable)
    else:
        command = shutil.which(command) or command
    env = dict(arm["env"])
    env["PYTHONPATH"] = str(ROOT)
    env_toml = "{" + ", ".join(f"{k} = {_toml(v)}" for k, v in env.items()) + "}"
    prefix = f"mcp_servers.{SERVER_NAME}"
    return [
        f"{prefix}.command={_toml(command.replace(os.sep, '/'))}",
        f"{prefix}.args={_toml(arm['args'])}",
        f"{prefix}.env={env_toml}",
        f"{prefix}.env_vars={_toml(PASS_ENV)}",
        f"{prefix}.startup_timeout_sec=120",
        f"{prefix}.tool_timeout_sec=120",
        f"{prefix}.required=true",
        f'{prefix}.default_tools_approval_mode="approve"',
    ]


_INSTRUCTIONS: Path | None = None


def _instructions_file() -> Path:
    global _INSTRUCTIONS
    if _INSTRUCTIONS is None:
        fd, path = tempfile.mkstemp(prefix="sqlsherpa-codex-", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(SYSTEM + "\n")
        _INSTRUCTIONS = Path(path)
    return _INSTRUCTIONS


def _result_text(result) -> str:
    if not isinstance(result, dict):
        return ""
    return "".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict))


async def run_task(cli: str, arm: dict, task: dict, model: str | None, effort: str, max_steps: int,
                   timeout_s: int = 600, retries: int = 6) -> dict:
    """Con una sesión de ChatGPT el límite por minuto se alcanza enseguida: ante un 429 se espera y se repite."""
    for attempt in range(retries + 1):
        out = await _run_once(cli, arm, task, model, effort, max_steps, timeout_s)
        if out["status"] != "cli_error" or "429" not in str(out.get("error")) or attempt == retries:
            out["rate_limit_retries"] = attempt
            return out
        await asyncio.sleep(60 * (attempt + 1))


async def _run_once(cli: str, arm: dict, task: dict, model: str | None, effort: str, max_steps: int,
                    timeout_s: int) -> dict:
    out = {
        "status": "no_submit", "sql": None, "steps": 0, "tool_calls": 0, "tool_errors": 0,
        "truncated_results": 0, "input_tokens": 0, "output_tokens": 0, "tool_result_chars": 0,
        "cached_input_tokens": 0, "reasoning_tokens": 0, "cost_usd": None, "trace": [],
    }
    cmd = [cli, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
           "--sandbox", "read-only"]
    for feat in DISABLED_FEATURES:
        cmd += ["--disable", feat]
    for override in server_overrides(arm) + [
        f"model_instructions_file={_toml(str(_instructions_file()).replace(os.sep, '/'))}",
        'web_search="disabled"',
        f'model_reasoning_effort="{"xhigh" if effort == "max" else effort}"',
    ]:
        cmd += ["-c", override]
    if model:
        cmd += ["-m", model]
    cmd.append("-")  # el prompt va por stdin: evita límites de la línea de órdenes en Windows
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=_child_env(), cwd=_workdir(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(build_prompt(task).encode("utf-8")), timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        out.update(status="timeout")
        return out

    last_message, completed, failed = "", False, None
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        item = event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "mcp_tool_call":
            out["tool_calls"] += 1
            if item.get("server") != SERVER_NAME:
                out["tool_errors"] += 1
                continue
            text = _result_text(item.get("result"))
            if item.get("error"):
                out["tool_errors"] += 1
                text = str(item["error"].get("message", ""))
            out["tool_result_chars"] += len(text)
            out["trace"].append({"tool": item.get("tool"),
                                 "args": json.dumps(item.get("arguments"), ensure_ascii=False)[:600],
                                 "result": text[:600]})
        elif kind == "item.completed" and item.get("type") == "agent_message":
            last_message = item.get("text") or ""
        elif kind == "turn.completed":
            completed = True
            usage = event.get("usage") or {}
            out["input_tokens"] += usage.get("input_tokens", 0)
            out["cached_input_tokens"] += usage.get("cached_input_tokens", 0)
            out["output_tokens"] += usage.get("output_tokens", 0)
            out["reasoning_tokens"] += usage.get("reasoning_output_tokens", 0)
        elif kind in ("turn.failed", "error"):
            failed = event.get("error") or event.get("message")

    out["steps"] = out["tool_calls"] + 1
    if not completed:
        out.update(status="cli_error",
                   error=str(failed or stderr.decode("utf-8", errors="replace")[-500:])[:500])
        if "MCP" in out["error"]:
            out["status"] = "mcp_failed"
        return out
    out["mcp_status"] = "connected"
    out["sql"] = extract_sql(last_message)
    if out["sql"]:
        out["status"] = "submitted"
    if out["tool_calls"] >= max_steps * 3:
        out["status_note"] = "many_tool_calls"
    return out
