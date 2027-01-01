"""Servidor MCP de SQLSherpa.

    SQLSHERPA_DSN=postgresql://... python -m sqlsherpa.server

Las notas viven en memoria del proceso salvo que se defina SQLSHERPA_NOTES con
la ruta de un fichero JSON donde persistirlas. SQLSHERPA_TOOLS (p. ej. "find,query,note")
limita las herramientas expuestas.
"""
import difflib
import json
import os
import sys
import re
from pathlib import Path

import psycopg
from psycopg import sql as psql
from mcp.server.mcpserver import MCPServer

from .catalog import Catalog, quote_ident, quote_table, table_ident
from .render import fmt_value, render_find, render_result
from .results import MAX_ROWS, ResultStore
from . import values

DSN = os.environ.get("SQLSHERPA_DSN") or sys.exit("Define SQLSHERPA_DSN con la conexión de solo lectura (postgresql://usuario:clave@host:5432/base).")
NOTES_FILE = os.environ.get("SQLSHERPA_NOTES")
TIMEOUT_MS = int(os.environ.get("SQLSHERPA_TIMEOUT_MS", "30000"))
# "stats" (estadísticas en todas las columnas detalladas) o "rows" (solo en las pedidas, más filas de ejemplo).
FIND_STYLE = os.environ.get("SQLSHERPA_FIND_STYLE", "stats")
# Formato de los resultados de query:
#   "json" (por defecto): filas completas en JSON si caben en JSON_MAX_CHARS; si no, resumen + rN.
#   "compact": siempre tabla compacta con presupuesto, resumen y rN.
#   "table": tabla Markdown completa hasta 50 filas (variante de diagnóstico).
# Con Sonnet, el formato compacto hacía que el agente reinterpretara la respuesta (-3 puntos).
RESULT_FORMAT = os.environ.get("SQLSHERPA_RESULT_FORMAT", "json")
JSON_MAX_CHARS = 4000
# Filas leídas como mucho para el resumen de un resultado grande (sin rN).
FETCH_ROWS = 10_000
# Resultados guardados (rN, consultables en SQLite). Desactivados por defecto: en 1.609
# consultas medidas, el agente recibió 153 resúmenes con rN y nunca volvió a consultarlos.
SAVED_RESULTS = os.environ.get("SQLSHERPA_SAVED_RESULTS", "0") == "1"

mcp = MCPServer("sqlsherpa")
SCHEMAS = [x.strip() for x in os.environ.get("SQLSHERPA_SCHEMAS", "").split(",") if x.strip()] or None
catalog = Catalog.load(DSN, SCHEMAS)
store = ResultStore()

if NOTES_FILE and Path(NOTES_FILE).exists():
    for item in json.loads(Path(NOTES_FILE).read_text(encoding="utf-8")):
        catalog.add_note(item["about"], item["text"])


# ---------- errores accionables ----------

def _suggest(missing: str) -> str:
    """Identificadores reales parecidos a uno que no existe."""
    missing = missing.strip('"').split(".")[-1]
    candidates = {}
    for table, columns in catalog.all_identifiers().items():
        candidates[table.lower()] = quote_table(table)
        for c in columns:
            candidates.setdefault(c.lower(), f"{quote_table(table)}.{quote_ident(c)}")
            candidates[f"{table}.{c}".lower()] = f"{quote_table(table)}.{quote_ident(c)}"
    exact = [v for k, v in candidates.items() if k == missing.lower() or k.endswith("." + missing.lower())]
    close = difflib.get_close_matches(missing.lower(), list(candidates), n=4, cutoff=0.6)
    found = list(dict.fromkeys(exact + [candidates[k] for k in close]))[:4]
    return f" Similar: {', '.join(found)}." if found else ""


def _error_text(e: Exception, sql: str = "") -> str:
    msg = str(e).strip().splitlines()[0]
    m = re.search(r'(?:column|relation) "?([^"\s]+(?:"\."[^"]+)?)"? does not exist', msg)
    if m:
        msg += _suggest(m.group(1))
        if re.search(r"[A-Z ()-]", m.group(1)):
            msg += " Mixed-case or spaced names need double quotes."
    elif "syntax error" in msg:
        msg += _quote_hint(sql)
    return "Error: " + msg


def _quote_hint(sql: str) -> str:
    """Nombres con espacios o mayúsculas escritos sin comillas."""
    low = sql.lower()
    hits = []
    for table, columns in catalog.all_identifiers().items():
        for c in columns:
            if quote_ident(c) == c:
                continue
            words = c.split()
            probe = " ".join(words[:2]).lower() if len(words) > 1 else c.lower()
            i = low.find(probe)
            if i >= 0 and (i == 0 or sql[i - 1] != '"'):
                hits.append(quote_ident(c))
    hits = list(dict.fromkeys(hits))[:4]
    return f" Names with spaces need double quotes, e.g. {', '.join(hits)}." if hits else ""


# ---------- herramientas ----------

def find(intent: str, budget: int = 600) -> str:
    """Call first. Returns relevant tables/columns as exact SQL identifiers, keys, joins, frequent values and where literal values from the intent appear. Name a table to see all its columns. budget = max tokens."""
    lits = values.literals(intent)
    hits = None
    if lits:
        candidates = list(dict.fromkeys(catalog.select(intent) + [n for n, _ in catalog.search(intent)[:3]]))
        hits = values.locate(DSN, catalog, candidates, lits)
    return render_find(catalog, intent, max(200, budget), hits, style=FIND_STYLE, sampler=_sample_rows)


def _sample_rows(table: str, columns: list[str]) -> list[tuple]:
    stmt = psql.SQL("SELECT {} FROM {} LIMIT 3").format(
        psql.SQL(", ").join(psql.Identifier(c) for c in columns), table_ident(table))
    options = "-c statement_timeout=2000 -c default_transaction_read_only=on"
    try:
        with psycopg.connect(DSN, autocommit=True, options=options) as conn:
            return conn.execute(stmt).fetchall()
    except psycopg.Error:
        return []


def _fetch(conn, sql: str, limit: int):
    """Como mucho limit filas. Con un cursor en el servidor, Postgres deja de producir
    filas cuando se alcanza el límite, en vez de enviar el resultado entero."""
    try:
        with conn.transaction():
            with conn.cursor(name="sqlsherpa_q") as cur:
                cur.execute(sql)
                if not cur.description:
                    return None, [], False
                names = [d.name for d in cur.description]
                rows = cur.fetchmany(limit)
                return names, rows, cur.fetchone() is not None
    except psycopg.errors.SyntaxError:
        # DECLARE solo admite SELECT/VALUES (no SHOW, EXPLAIN...): sin cursor en el servidor.
        cur = conn.execute(sql)
        if not cur.description:
            return None, [], False
        names = [d.name for d in cur.description]
        rows = cur.fetchmany(limit)
        return names, rows, cur.fetchone() is not None


def query(sql: str, budget: int = 300, dry_run: bool = False) -> str:
    """Run read-only PostgreSQL. Big results are summarized and kept as rN (query with SELECT ... FROM rN, SQLite). dry_run validates only."""
    budget = max(100, budget)
    if SAVED_RESULTS and store.refers_to_saved(sql):
        try:
            names, rows = store.query(sql)
        except Exception as e:
            return "Error: " + str(e)
        return render_result(store.save(names, rows), names, rows, budget, capped=False)

    options = f"-c statement_timeout={TIMEOUT_MS} -c default_transaction_read_only=on"
    try:
        with psycopg.connect(DSN, autocommit=True, options=options) as conn:
            if dry_run:
                plan = conn.execute("EXPLAIN (FORMAT JSON) " + sql).fetchone()[0][0]["Plan"]
                return f"Valid. Estimated rows: {int(plan.get('Plan Rows', 0))}, cost {plan.get('Total Cost')}."
            names, rows, capped = _fetch(conn, sql, MAX_ROWS if SAVED_RESULTS else FETCH_ROWS)
            if names is None:
                return "OK (no rows returned)."
    except psycopg.Error as e:
        return _error_text(e, sql)
    if RESULT_FORMAT == "table" and not capped and len(rows) <= 50:
        # Tabla Markdown con todas las filas, sin cabecera rN: el resultado es la respuesta tal cual.
        head = "| " + " | ".join(names) + " |"
        body = "\n".join("| " + " | ".join(fmt_value(v) for v in r) + " |" for r in rows)
        return f"{len(rows)} rows\n{head}\n{body}" if rows else "0 rows"
    if RESULT_FORMAT == "json" and not capped:
        text = json.dumps({"rows": [dict(zip(names, r)) for r in rows], "count": len(rows)},
                          ensure_ascii=False, default=str, indent=2)
        if len(text) <= JSON_MAX_CHARS:
            return text
    return render_result(store.save(names, rows) if SAVED_RESULTS else None, names, rows, budget, capped)


if not SAVED_RESULTS:
    query.__doc__ = ("Run read-only PostgreSQL. Small results come back in full as JSON; big ones as "
                     "sample rows plus a summary of the first 10,000 rows. The database still runs the whole "
                     "query: add LIMIT when you only need to look at rows. dry_run validates only.")


def note(about: str, text: str) -> str:
    """Save a fact about a table or column (about='orders.status', text="'X' = cancelled"); shown in later find results."""
    table = catalog.add_note(about, text)
    if not table:
        return "Error: unknown table." + _suggest(about.split(".", 1)[0])
    if NOTES_FILE:
        path = Path(NOTES_FILE)
        items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if {"about": about, "text": text} not in items:
            items.append({"about": about, "text": text})
        path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return "Noted."


if NOTES_FILE:
    # Con notas persistentes, las sesiones siguientes las ven en find: merece la pena
    # guardar lo que costó descubrir. Sin fichero se pierden al terminar el proceso.
    note.__doc__ = (
        "Save a fact for future sessions (shown in find for that table). Before answering, save anything "
        "you had to discover that find did not show: a code's meaning, a stale or duplicate table, a "
        "non-obvious join or filter. One short fact per call, about='table' or 'table.column'.")

# SQLSHERPA_TOOLS elige las herramientas expuestas (cada una cuesta contexto en cada
# petición del agente). Por defecto find y query: en 162 tareas Sonnet nunca llamó a
# note, que costaba unos 120 tokens por petición. Las notas del fichero SQLSHERPA_NOTES
# se muestran en find aunque la herramienta no esté expuesta.
ENABLED = [t.strip() for t in os.environ.get("SQLSHERPA_TOOLS", "find,query").split(",") if t.strip()]
for _fn in (find, query, note):
    if _fn.__name__ in ENABLED:
        mcp.add_tool(_fn, structured_output=False)

def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
