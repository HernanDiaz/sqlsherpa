"""Vuelve a ejecutar las consultas de un informe y añade el criterio `lenient`
(acepta columnas de más). Escribe rescored.jsonl en el mismo directorio.

    python -m bench.rescore bench/reports/<dir> [<dir> ...]
"""
import json
import sys
from pathlib import Path

from . import db, evaluate
from .config import dsn, load_env


def main() -> None:
    load_env()
    gold_cache: dict[tuple, list] = {}
    for d in sys.argv[1:]:
        summary = json.loads((Path(d) / "summary.json").read_text(encoding="utf-8"))
        ro = dsn(summary["db"])
        tasks = {}
        for line in Path(summary["tasks_file"]).read_text(encoding="utf-8").splitlines():
            if line.strip():
                t = json.loads(line)
                tasks[t["question_id"]] = t
        rows = [json.loads(l) for l in open(Path(d) / "results.jsonl", encoding="utf-8")]
        out = []
        for r in rows:
            q = (summary["db"], r["question_id"])
            if q not in gold_cache:
                gold_cache[q] = db.run_sql(ro, tasks[q[1]]["SQL"], timeout_s=30)
            ok = False
            if r.get("sql") and r["status"] == "submitted":
                try:
                    ok = evaluate.lenient(db.run_sql(ro, r["sql"], timeout_s=30), gold_cache[q])
                except Exception:
                    ok = False
            r["correct_lenient"] = ok or r["correct"]
            out.append(r)
        (Path(d) / "rescored.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in out),
                                               encoding="utf-8")
        n = len(out)
        print(f"{Path(d).name:42} relaxed {sum(r['correct'] for r in out) / n:.1%}  "
              f"lenient {sum(r['correct_lenient'] for r in out) / n:.1%}  (n={n})")


if __name__ == "__main__":
    main()
