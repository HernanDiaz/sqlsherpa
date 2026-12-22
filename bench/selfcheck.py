"""Prueba el harness de extremo a extremo sin llamar a ningún modelo.

Un cliente simulado hace de modelo: pide el esquema, ejecuta la consulta de
referencia y la envía. En la tarea 3 envía una consulta equivocada a propósito,
para comprobar que el evaluador la marca como fallo.

    python -m bench.selfcheck
"""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

from . import run as bench_run
from .config import ROOT, load_env

TASKS = ROOT / "bench" / "fixtures" / "tasks.jsonl"
WRONG_TASK_ID = 3


class FakeMessages:
    def __init__(self):
        self.gold = {}
        for line in TASKS.read_text(encoding="utf-8").splitlines():
            t = json.loads(line)
            self.gold[t["question"]] = t

    async def create(self, *, messages, **_):
        question = messages[0]["content"].split("\n")[0].removeprefix("Question: ")
        task = self.gold[question]
        turn = sum(1 for m in messages if m["role"] == "assistant")
        if turn == 0:
            call = ("list_schema", {})
        elif turn == 1:
            call = ("run_sql", {"sql": task["SQL"]})
        else:
            wrong = task["question_id"] == WRONG_TASK_ID
            call = ("submit_sql", {"sql": "SELECT 'nadie'" if wrong else task["SQL"]})
        return NS(
            content=[NS(type="tool_use", id=f"tu_{turn}", name=call[0], input=call[1])],
            stop_reason="tool_use",
            usage=NS(input_tokens=100, output_tokens=10,
                     cache_creation_input_tokens=0, cache_read_input_tokens=0),
        )

    async def count_tokens(self, *, tools=None, **_):
        return NS(input_tokens=1 + 50 * len(tools or []))


def main() -> None:
    load_env()
    args = argparse.Namespace(
        arm="naive", runner="api", db="fixture", tasks=str(TASKS), model="fake", effort="medium",
        reps=1, limit=None, concurrency=2, max_steps=15,
    )
    summary = asyncio.run(bench_run.run(args, client=NS(messages=FakeMessages())))
    print(json.dumps(summary, indent=2, ensure_ascii=False))

    rows = [json.loads(l) for l in (Path(summary["report_dir"]) / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    wrong = [r["question_id"] for r in rows if not r["correct"]]
    checks = {
        "4 tareas ejecutadas": summary["runs"] == 4,
        "3 correctas": summary["solved"] == 3,
        "la consulta equivocada se detecta": wrong == [WRONG_TASK_ID],
        "8 llamadas MCP sin errores": summary["tool_calls"] == 8 and summary["tool_errors"] == 0,
        "tokens contabilizados": summary["input_tokens"] == 1200 and summary["output_tokens"] == 120,
        "tokens por tarea resuelta": summary["tokens_per_solved_task"] == 440,
        "tokens de definición de herramientas": summary["tool_definition_tokens"] == 100,
    }
    for name, ok in checks.items():
        print(("OK    " if ok else "FALLO ") + name)
    raise SystemExit(0 if all(checks.values()) else 1)


if __name__ == "__main__":
    main()
