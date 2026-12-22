"""Compara dos ejecuciones del benchmark sobre las tareas que tienen en común.

    python -m bench.compare bench/reports/<dir_a> bench/reports/<dir_b>
"""
import json
import sys
from pathlib import Path


def load(path: Path) -> tuple[dict, dict]:
    summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
    rows = {}
    for line in (path / "results.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        rows[(r["question_id"], r["rep"])] = r
    return summary, rows


def stats(rows: list[dict]) -> dict:
    n = len(rows)
    solved = sum(r["correct"] for r in rows)
    tokens = sum(r["input_tokens"] + r["output_tokens"] for r in rows)
    return {
        "tareas": n,
        "resueltas": solved,
        "acierto": f"{solved / n:.0%}" if n else "-",
        "tokens totales": tokens,
        "tokens por tarea": round(tokens / n) if n else None,
        "tokens por tarea resuelta": round(tokens / solved) if solved else None,
        "pasos medios": round(sum(r["steps"] for r in rows) / n, 1) if n else None,
        "llamadas a herramientas": sum(r["tool_calls"] for r in rows),
        "caracteres devueltos por herramientas": sum(r["tool_result_chars"] for r in rows),
        "coste (USD)": round(sum(r.get("cost_usd") or 0 for r in rows), 4),
        "tareas sin MCP": sum(r["status"] == "mcp_failed" for r in rows),
    }


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    (sa, ra), (sb, rb) = (load(Path(p)) for p in sys.argv[1:])
    common = sorted(set(ra) & set(rb))
    a, b = stats([ra[k] for k in common]), stats([rb[k] for k in common])
    name_a, name_b = sa["arm"], sb["arm"]
    print(f"Tareas en común: {len(common)} | modelo: {sa['model']} / {sb['model']} | modo: {sa.get('runner')} / {sb.get('runner')}\n")
    print(f"{'métrica':40} {name_a:>14} {name_b:>14}")
    for key in a:
        print(f"{key:40} {str(a[key]):>14} {str(b[key]):>14}")
    ta, tb = a["tokens por tarea"], b["tokens por tarea"]
    if ta and tb:
        print(f"\nTokens por tarea: {name_b} / {name_a} = {tb / ta:.2f}")
    both = sum(ra[k]["correct"] and rb[k]["correct"] for k in common)
    only_a = sum(ra[k]["correct"] and not rb[k]["correct"] for k in common)
    only_b = sum(rb[k]["correct"] and not ra[k]["correct"] for k in common)
    print(f"Resueltas por ambos: {both} | solo {name_a}: {only_a} | solo {name_b}: {only_b}")


if __name__ == "__main__":
    main()
