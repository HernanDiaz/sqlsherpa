"""Valida las consultas de referencia de BIRD y extrae una muestra estratificada.

Descarta las tareas cuya referencia falla, tarda demasiado o devuelve un
resultado vacío (cualquier consulta vacía la daría por buena).

    python -m bench.prepare_tasks
"""
import json
import random
import time
from collections import Counter

from . import db
from .config import ROOT, dsn, load_env

SOURCE = ROOT / "bench" / "tasks" / "bird_minidev_pg.jsonl"
VALID = ROOT / "bench" / "tasks" / "bird_valid.jsonl"
SAMPLE = ROOT / "bench" / "tasks" / "bird_sample150.jsonl"
HOLDOUT = ROOT / "bench" / "tasks" / "bird_holdout150.jsonl"
# Conjunto C: referencias con resultados grandes (todas las válidas, puede solaparse con las muestras).
LARGE = ROOT / "bench" / "tasks" / "bird_large.jsonl"
LARGE_ROWS = 100
SAMPLE_SIZE = 150
SLOW_SECONDS = 10
SEED = 20261222


def main() -> None:
    load_env()
    ro = dsn("bird")
    tasks = [json.loads(l) for l in SOURCE.read_text(encoding="utf-8").splitlines() if l.strip()]
    valid, rejected = [], Counter()
    for task in tasks:
        started = time.monotonic()
        try:
            rows = db.run_sql(ro, task["SQL"], timeout_s=SLOW_SECONDS)
        except Exception as e:
            reason = "lenta" if "statement timeout" in str(e) else "error"
            rejected[reason] += 1
            print(f"  {reason:6} tarea {task['question_id']}: {str(e).splitlines()[0][:110]}")
            continue
        if not rows or all(all(v is None for v in r) for r in rows):
            rejected["vacía"] += 1
            continue
        task["gold_seconds"] = round(time.monotonic() - started, 2)
        task["gold_row_count"] = len(rows)
        valid.append(task)

    VALID.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in valid), encoding="utf-8")

    # Muestra proporcional por dificultad, con semilla fija para que sea reproducible.
    rng = random.Random(SEED)
    by_difficulty: dict[str, list] = {}
    for t in valid:
        by_difficulty.setdefault(t["difficulty"], []).append(t)
    sample = []
    for difficulty, group in sorted(by_difficulty.items()):
        k = round(SAMPLE_SIZE * len(group) / len(valid))
        sample += rng.sample(group, min(k, len(group)))
    sample.sort(key=lambda t: t["question_id"])
    SAMPLE.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in sample), encoding="utf-8")

    # Segunda muestra, disjunta de la primera, para medir sin sesgo lo que se haya
    # ajustado mirando la primera. No se debe usar para ajustar nada.
    # El fichero de BIRD repite las preguntas 137 y 138; aquí se cuentan una vez.
    taken = {t["question_id"] for t in sample}
    rest_by_difficulty: dict[str, list] = {}
    for t in valid:
        if t["question_id"] not in taken:
            taken.add(t["question_id"])
            rest_by_difficulty.setdefault(t["difficulty"], []).append(t)
    rest_total = sum(len(g) for g in rest_by_difficulty.values())
    rng_holdout = random.Random(SEED + 1)
    holdout = []
    for difficulty, group in sorted(rest_by_difficulty.items()):
        k = round(SAMPLE_SIZE * len(group) / rest_total)
        holdout += rng_holdout.sample(group, min(k, len(group)))
    holdout.sort(key=lambda t: t["question_id"])
    HOLDOUT.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in holdout), encoding="utf-8")
    print(f"Muestra no vista: {len(holdout)} -> {dict(Counter(t['difficulty'] for t in holdout))}")

    print(f"Tareas: {len(tasks)} | válidas: {len(valid)} | descartadas: {dict(rejected)}")
    print(f"Muestra: {len(sample)} -> {dict(Counter(t['difficulty'] for t in sample))}")
    print(f"Bases de datos en la muestra: {dict(Counter(t['db_id'] for t in sample))}")
    write_large(valid)


def write_large(valid: list[dict]) -> None:
    large = [t for t in valid if t["gold_row_count"] >= LARGE_ROWS]
    LARGE.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in large), encoding="utf-8")
    print(f"Conjunto C (>= {LARGE_ROWS} filas de referencia): {len(large)} tareas")


if __name__ == "__main__":
    main()
