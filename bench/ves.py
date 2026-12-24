"""R-VES de BIRD Mini-Dev: eficiencia de las consultas finales correctas.

Reproduce evaluation/evaluation_ves.py del repositorio bird-bench/mini_dev:

- Correcta = el conjunto de filas coincide exactamente con el de la referencia.
- Para las correctas se ejecutan la consulta y la referencia `iterations` veces
  (conexión, ejecución, fetchall, cierre) y se promedia tiempo_ref / tiempo_pred,
  quitando los valores a más de 3 desviaciones.
- Recompensa por tramos: >= 2 -> 1,25; [1, 2) -> 1; [0,5, 1) -> 0,75;
  [0,25, 0,5) -> 0,5; < 0,25 -> 0,25; incorrecta o error -> 0.
- R-VES = media de sqrt(recompensa) x 100.

Diferencia con el original: por defecto 10 repeticiones en vez de 100, y en
serie (sin procesos en paralelo), para que no se estorben las mediciones.

    python -m bench.ves bench/reports/<dir> [<dir> ...] [--iterations 10]
"""
import argparse
import json
import math
import statistics
import time
from pathlib import Path

import psycopg

from .config import dsn, load_env
from .evaluate import _hashable

TIMEOUT_S = 30


def run(conn_str: str, sql: str) -> tuple[list, float]:
    start = time.perf_counter()
    with psycopg.connect(conn_str, autocommit=True, options=f"-c statement_timeout={TIMEOUT_S * 1000}") as conn:
        rows = conn.execute(sql).fetchall()
    return rows, time.perf_counter() - start


def clean_abnormal(values: list[float]) -> list[float]:
    mean, std = statistics.fmean(values), statistics.pstdev(values)
    kept = [x for x in values if mean - 3 * std < x < mean + 3 * std]
    return kept or values


def reward_for(ratio: float) -> float:
    if ratio == 0:
        return 0.0
    if ratio >= 2:
        return 1.25
    if ratio >= 1:
        return 1.0
    if ratio >= 0.5:
        return 0.75
    if ratio >= 0.25:
        return 0.5
    return 0.25


def task_reward(conn_str: str, pred: str, gold: str, iterations: int) -> tuple[float, float]:
    """(recompensa, ratio de tiempos)."""
    try:
        p, _ = run(conn_str, pred)
        g, _ = run(conn_str, gold)
    except Exception:
        return 0.0, 0.0
    if {tuple(map(_hashable, r)) for r in p} != {tuple(map(_hashable, r)) for r in g}:
        return 0.0, 0.0
    ratios = []
    try:
        for _ in range(iterations):
            _, tp = run(conn_str, pred)
            _, tg = run(conn_str, gold)
            ratios.append(tg / tp)
    except Exception:
        return 0.0, 0.0
    ratio = statistics.fmean(clean_abnormal(ratios))
    return reward_for(ratio), ratio


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("reports", nargs="+")
    p.add_argument("--iterations", type=int, default=10)
    args = p.parse_args()
    load_env()
    for d in map(Path, args.reports):
        summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        conn_str = dsn(summary["db"])
        gold = {}
        for line in Path(summary["tasks_file"]).read_text(encoding="utf-8").splitlines():
            if line.strip():
                t = json.loads(line)
                gold[t["question_id"]] = (t["SQL"], t.get("difficulty", ""))
        out, by_diff = [], {}
        for line in open(d / "results.jsonl", encoding="utf-8"):
            r = json.loads(line)
            sql = r.get("sql") if r.get("status") == "submitted" else None
            g, diff = gold[r["question_id"]]
            reward, ratio = task_reward(conn_str, sql, g, args.iterations) if sql else (0.0, 0.0)
            out.append({"question_id": r["question_id"], "rep": r.get("rep", 0), "reward": reward, "time_ratio": ratio})
            by_diff.setdefault(diff, []).append(reward)
        (d / "ves.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
        score = lambda rs: sum(math.sqrt(x) * 100 for x in rs) / len(rs)
        rewards = [o["reward"] for o in out]
        ratios = [o["time_ratio"] for o in out if o["reward"]]
        parts = " | ".join(f"{k} {score(v):.1f}" for k, v in sorted(by_diff.items()))
        print(f"{d.name:34} {summary['arm']:8} R-VES {score(rewards):5.1f} | EX estricta "
              f"{sum(1 for x in rewards if x) / len(rewards):.1%} | ratio mediano de tiempo (ref/pred) en las correctas "
              f"{statistics.median(ratios) if ratios else 0:.2f} | {parts}")


if __name__ == "__main__":
    main()
