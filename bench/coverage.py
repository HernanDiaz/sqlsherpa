"""Cobertura de find sin modelo: ¿muestra find todas las tablas que usa la consulta de referencia?

La intención es la pregunta más la pista de BIRD, como haría un agente.

    python -m bench.coverage bench/tasks/bird_sample150.jsonl [-v] [--db=bird]
"""
import json
import re
import sys
from collections import Counter

from sqlsherpa import values
from sqlsherpa.catalog import Catalog
from sqlsherpa.render import render_find
from .config import dsn, load_env


def gold_tables(catalog: Catalog, sql: str) -> set[str]:
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)
    names = re.findall(r'(?:FROM|JOIN)\s+("[^"]+"|[A-Za-z_]\w*)', sql, re.I)
    lower = {t.lower(): t for t in catalog.tables}
    return {lower[n.strip('"').lower()] for n in names if n.strip('"').lower() in lower}


def shown_tables(text: str) -> set[str]:
    return {m.strip('"') for m in re.findall(r'^(?:table|view|materialized view|foreign table) ("[^"]+"|\S+)', text, re.M)}


def main() -> None:
    load_env()
    path, verbose = sys.argv[1], "-v" in sys.argv
    d = dsn(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--db=")), "bird"))
    catalog = Catalog.load(d)
    tasks = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    full, by_n, chars = 0, Counter(), []
    for t in tasks:
        intent = t["question"] + (" " + t["evidence"] if t.get("evidence") else "")
        lits = values.literals(intent)
        hits = None
        if lits:
            cands = list(dict.fromkeys(catalog.select(intent) + [n for n, _ in catalog.search(intent)[:3]]))
            hits = values.locate(d, catalog, cands, lits)
        text = render_find(catalog, intent, 600, hits)
        chars.append(len(text))
        gold, shown = gold_tables(catalog, t["SQL"]), shown_tables(text)
        ok = gold <= shown
        full += ok
        by_n[(len(gold), ok)] += 1
        if verbose and not ok:
            print(f"{t['question_id']:5} faltan {sorted(gold - shown)} | mostradas {sorted(shown)} | {intent[:140]}")
    n = len(tasks)
    print(f"cobertura completa: {full}/{n} = {full / n:.0%} | caracteres medios de find: {sum(chars) // n}")
    for k in sorted({k for k, _ in by_n}):
        print(f"  {k} tablas: {by_n[(k, True)]}/{by_n[(k, True)] + by_n[(k, False)]}")


if __name__ == "__main__":
    main()
