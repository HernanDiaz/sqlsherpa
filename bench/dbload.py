"""Carga que cada conector pone sobre la base de datos.

Repite contra la base, una a una y en orden, las llamadas a herramientas que
los agentes hicieron en una ejecución del benchmark (la traza de
results.jsonl). Así cada conector recibe exactamente el trabajo que le pidió el
agente. Mide:

- el arranque del servidor (catálogo, joins deducidos...);
- por herramienta: latencia vista por el agente y, desde pg_stat_statements,
  sentencias, tiempo de ejecución en Postgres, filas y bloques leídos.

Solo cuenta lo que hace el usuario de solo lectura de los conectores en esa
base. Requiere pg_stat_statements en el contenedor (docker-compose.yml) y la
extensión creada en la base `postgres`.

    python -m bench.dbload bench/reports/<dir> [<dir> ...]
"""
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

import psycopg

from .config import RO_USER, dsn, load_env
from .mcp_client import open_server
from .run import arms_raw, load_arm

STATS = """
SELECT coalesce(sum(s.calls), 0), coalesce(sum(s.total_exec_time), 0), coalesce(sum(s.rows), 0),
       coalesce(sum(s.shared_blks_hit + s.shared_blks_read), 0), coalesce(sum(s.shared_blks_read), 0),
       coalesce(sum(s.temp_blks_read + s.temp_blks_written), 0)
FROM pg_stat_statements s
JOIN pg_roles r ON r.oid = s.userid
JOIN pg_database d ON d.oid = s.dbid
WHERE r.rolname = %s AND d.datname = %s
"""
FIELDS = ("statements", "exec_ms", "rows", "blocks", "blocks_from_disk", "temp_blocks")


def snapshot(admin, db: str) -> tuple:
    return tuple(float(v) for v in admin.execute(STATS, (RO_USER, db)).fetchone())


def delta(a: tuple, b: tuple) -> dict:
    return {k: y - x for k, x, y in zip(FIELDS, a, b)}


def calls_from(report: Path) -> tuple[list[tuple[str, dict]], int, int]:
    """Llamadas de la traza en orden: (herramienta, argumentos). Las trazas cortan los
    argumentos a 600 caracteres; las que no se pueden leer se cuentan y se omiten."""
    calls, skipped, tasks = [], 0, 0
    for line in open(report / "results.jsonl", encoding="utf-8"):
        r = json.loads(line)
        tasks += 1
        for t in r.get("trace", []):
            try:
                args = json.loads(t["args"])
            except (json.JSONDecodeError, KeyError):
                skipped += 1
                continue
            calls.append((t["tool"].split("__")[-1], args))
    return calls, skipped, tasks


async def measure(report: Path) -> dict:
    summary = json.loads((report / "summary.json").read_text(encoding="utf-8"))
    db, arm_name = summary["db"], summary["arm"]
    if "${NOTES}" in json.dumps(arms_raw(arm_name)):
        raise SystemExit(f"{arm_name}: los brazos con notas no se pueden repetir así")
    arm = load_arm(arm_name, dsn(db))
    calls, skipped, tasks = calls_from(report)
    with psycopg.connect(dsn("postgres", admin=True), autocommit=True) as admin:
        admin.execute("SELECT pg_stat_statements_reset()")
        s0, t0 = snapshot(admin, db), time.perf_counter()
        async with open_server(arm["command"], arm["args"], arm["env"]) as mcp:
            startup = {"wall_ms": (time.perf_counter() - t0) * 1000, **delta(s0, snapshot(admin, db))}
            per_tool: dict[str, dict] = {}
            for name, args in calls:
                a = snapshot(admin, db)
                t = time.perf_counter()
                try:
                    await asyncio.wait_for(mcp.call(name, args), timeout=120)
                except Exception:
                    pass
                wall = (time.perf_counter() - t) * 1000
                d = delta(a, snapshot(admin, db))
                agg = per_tool.setdefault(name, {"calls": 0, "wall": [], **{k: 0.0 for k in FIELDS}})
                agg["calls"] += 1
                agg["wall"].append(wall)
                for k in FIELDS:
                    agg[k] += d[k]
    out = {"report": report.name, "arm": arm_name, "db": db, "tasks": tasks, "calls": len(calls),
           "skipped_calls": skipped, "startup": startup, "tools": {}}
    for name, agg in per_tool.items():
        w = sorted(agg.pop("wall"))
        out["tools"][name] = {**agg, "wall_p50_ms": statistics.median(w), "wall_p95_ms": w[int(0.95 * (len(w) - 1))],
                              "wall_total_ms": sum(w)}
    totals = {k: sum(t[k] for t in out["tools"].values()) for k in FIELDS + ("wall_total_ms",)}
    out["per_task"] = {k: v / tasks for k, v in totals.items()}
    return out


def main() -> None:
    load_env()
    for d in sys.argv[1:]:
        r = asyncio.run(measure(Path(d)))
        (Path(d) / "dbload.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
        s, p = r["startup"], r["per_task"]
        print(f"\n{r['report']}  ({r['arm']}, {r['db']}, {r['tasks']} tareas, {r['calls']} llamadas, "
              f"{r['skipped_calls']} omitidas)")
        print(f"  arranque: {s['wall_ms']:.0f} ms, {s['statements']:.0f} sentencias, {s['exec_ms']:.0f} ms en Postgres, "
              f"{s['blocks']:.0f} bloques")
        for name, t in r["tools"].items():
            print(f"  {name:15} {t['calls']:4.0f} llamadas | latencia p50 {t['wall_p50_ms']:.0f} ms, p95 {t['wall_p95_ms']:.0f} ms"
                  f" | {t['statements']:.0f} sentencias, {t['exec_ms']:.0f} ms en Postgres, {t['rows']:.0f} filas, "
                  f"{t['blocks']:.0f} bloques")
        print(f"  por tarea: {p['statements']:.1f} sentencias, {p['exec_ms']:.0f} ms en Postgres, {p['rows']:.0f} filas, "
              f"{p['blocks']:.0f} bloques ({p['blocks_from_disk']:.0f} de disco), latencia total {p['wall_total_ms']:.0f} ms")


if __name__ == "__main__":
    main()
