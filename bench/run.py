"""Ejecuta un brazo del benchmark sobre un conjunto de tareas.

    python -m bench.run --arm naive --db fixture --tasks bench/fixtures/tasks.jsonl
"""
import argparse
import asyncio
import json
import time
import tomllib
from collections import Counter
from datetime import datetime
from pathlib import Path

import anthropic

from . import agent, cli_agent, codex_agent, db, evaluate
from .config import ROOT, dsn, load_env
from .mcp_client import open_server


def load_tasks(path: Path, limit: int | None) -> list[dict]:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        task = json.loads(line)
        task["gold_sql"] = task.get("SQL") or task.get("sql") or task.get("query")
        tasks.append(task)
    return tasks[:limit] if limit else tasks


def arms_raw(name: str) -> dict:
    return tomllib.loads((ROOT / "bench" / "arms.toml").read_text(encoding="utf-8")).get(name, {})


def load_arm(name: str, ro_dsn: str, notes: str = "") -> dict:
    arms = tomllib.loads((ROOT / "bench" / "arms.toml").read_text(encoding="utf-8"))
    if name not in arms:
        raise SystemExit(f"Brazo desconocido '{name}'. Disponibles: {', '.join(arms)}")
    arm = arms[name]
    sub = lambda s: s.replace("${DSN}", ro_dsn).replace("${NOTES}", notes)
    return {
        "command": arm["command"],
        "args": [sub(a) for a in arm.get("args", [])],
        "env": {k: sub(v) for k, v in arm.get("env", {}).items()},
    }


def gold_results(tasks: list[dict], ro_dsn: str) -> list[dict]:
    """Ejecuta las consultas de referencia. Las que fallan se excluyen y se avisa."""
    try:
        db.run_sql(ro_dsn, "SELECT 1")
    except Exception as e:
        raise SystemExit(f"No hay conexión con el Postgres del benchmark (¿docker compose up -d?): {e}")
    usable = []
    for task in tasks:
        try:
            task["gold_rows"] = db.run_sql(ro_dsn, task["gold_sql"])
            usable.append(task)
        except Exception as e:
            print(f"  AVISO: la referencia de la tarea {task.get('question_id')} falla y se excluye: {e}")
    return usable


async def score(result: dict, task: dict, ro_dsn: str) -> None:
    result.update(correct=False, correct_strict=False)
    if not result["sql"]:
        return
    try:
        rows = await asyncio.to_thread(db.run_sql, ro_dsn, result["sql"])
    except Exception as e:
        result["sql_error"] = str(e).splitlines()[0]
        return
    verdict = evaluate.compare(rows, task["gold_rows"])
    result.update(correct=verdict["relaxed"], correct_strict=verdict["strict"])


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    solved = sum(r["correct"] for r in rows)
    tokens = sum(r["input_tokens"] + r["output_tokens"] for r in rows)
    return {
        "runs": n,
        "solved": solved,
        "solved_strict": sum(r["correct_strict"] for r in rows),
        "accuracy": round(solved / n, 4) if n else 0,
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        # Métrica principal: incluye el gasto de las tareas falladas.
        "tokens_per_solved_task": round(tokens / solved) if solved else None,
        "mean_steps": round(sum(r["steps"] for r in rows) / n, 2) if n else 0,
        "tool_calls": sum(r["tool_calls"] for r in rows),
        "tool_errors": sum(r["tool_errors"] for r in rows),
        "truncated_results": sum(r["truncated_results"] for r in rows),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 4) or None,
    }


async def run(args, client=None) -> dict:
    ro_dsn = dsn(args.db)
    notes = str(Path(args.notes).resolve()) if getattr(args, "notes", None) else ""
    if "${NOTES}" in json.dumps(arms_raw(args.arm)) and not notes:
        raise SystemExit("Este brazo necesita --notes con la ruta del fichero de notas.")
    arm = load_arm(args.arm, ro_dsn, notes)
    tasks = gold_results(load_tasks(Path(args.tasks), args.limit), ro_dsn)
    if args.runner == "api":
        client = client or anthropic.AsyncAnthropic(max_retries=5)
    elif args.runner == "codex":
        codex = codex_agent.find_cli()
    else:
        cli = cli_agent.find_cli()
        mcp_config = cli_agent.write_mcp_config(arm)

    out_dir = ROOT / "bench" / "reports" / f"{datetime.now():%Y%m%d-%H%M%S}_{args.arm}_{args.runner}"
    out_dir.mkdir(parents=True, exist_ok=True)
    queue: asyncio.Queue = asyncio.Queue()
    for rep in range(args.reps):
        for task in tasks:
            queue.put_nowait((task, rep))
    rows: list[dict] = []
    tool_tokens: list[int | None] = []

    async def process(task: dict, rep: int, solve) -> None:
        started = time.monotonic()
        result = await solve(task)
        await score(result, task, ro_dsn)
        result.update(
            question_id=task.get("question_id"), db_id=task.get("db_id"),
            difficulty=task.get("difficulty"), rep=rep,
            seconds=round(time.monotonic() - started, 1),
        )
        rows.append(result)
        with (out_dir / "results.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(result, ensure_ascii=False) + "\n")
        mark = "OK " if result["correct"] else "-- "
        print(f"  {mark}tarea {result['question_id']} rep {rep}: {result['status']}, "
              f"{result['steps']} pasos, {result['input_tokens'] + result['output_tokens']} tokens", flush=True)

    async def worker() -> None:
        if args.runner == "codex":
            solve = lambda t: codex_agent.run_task(codex, arm, t, args.model, args.effort, args.max_steps)
            while not queue.empty():
                await process(*queue.get_nowait(), solve)
            return
        if args.runner == "cli":
            # Claude Code arranca su propio servidor MCP en cada tarea.
            solve = lambda t: cli_agent.run_task(cli, mcp_config, t, args.model, args.effort, args.max_steps)
            while not queue.empty():
                await process(*queue.get_nowait(), solve)
            return
        # Cada trabajador tiene su propio servidor MCP.
        async with open_server(arm["command"], arm["args"], arm["env"]) as mcp:
            if not tool_tokens:
                tool_tokens.append(await agent.tool_definition_tokens(client, mcp, args.model))
            solve = lambda t: agent.run_task(client, mcp, t, args.model, args.effort, args.max_steps)
            while not queue.empty():
                await process(*queue.get_nowait(), solve)

    await asyncio.gather(*(worker() for _ in range(args.concurrency)))

    summary = {
        "arm": args.arm, "runner": args.runner, "db": args.db, "tasks_file": str(args.tasks), "model": args.model,
        "notes_file": notes or None,
        "effort": args.effort, "max_steps": args.max_steps, "reps": args.reps,
        "tool_definition_tokens": tool_tokens[0] if tool_tokens else None,
        **summarize(rows),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.runner == "cli":
        mcp_config.unlink(missing_ok=True)
    summary["report_dir"] = str(out_dir)
    return summary


def main() -> None:
    load_env()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--arm", required=True)
    p.add_argument("--db", required=True, help="base de datos en el Postgres del benchmark")
    p.add_argument("--tasks", required=True, help="fichero JSONL de tareas")
    p.add_argument("--runner", default="api", choices=["api", "cli", "codex"],
                   help="api: Messages API con ANTHROPIC_API_KEY; cli: Claude Code headless con su sesión; codex: OpenAI Codex CLI con su sesión")
    p.add_argument("--model", default=None, help="por defecto claude-opus-5-5; con --runner codex, el modelo por defecto de Codex")
    p.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--max-steps", type=int, default=15)
    p.add_argument("--notes", default=None, help="fichero de notas persistentes para los brazos que usan ${NOTES}")
    args = p.parse_args()
    if args.model is None and args.runner != "codex":
        args.model = "claude-opus-5-5"
    summary = asyncio.run(run(args))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
