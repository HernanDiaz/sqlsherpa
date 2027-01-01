"""Localiza en qué columnas aparecen los valores literales de una intención.

A diferencia del catálogo, esto sí lee filas: un recorrido por tabla candidata,
solo en tablas de tamaño moderado y con un presupuesto total de celdas
(filas x columnas de texto x literales). El presupuesto depende de los datos y no
del reloj, así que la misma intención da siempre el mismo resultado; el tiempo
límite por sentencia queda solo como protección ante una base lenta.
"""
import re

import psycopg
from psycopg import sql as q

from .catalog import Catalog, table_ident

TEXT_TYPES = {"text", "varchar", "char"}
MAX_ROWS = 300_000
TIMEOUT_MS = 5000        # por sentencia, solo como protección ante una base lenta o cargada
# Total de celdas leídas por llamada a find. Medido en el Postgres del benchmark:
# unas 1.400 celdas por milisegundo, así que ~1 s de lectura como mucho.
BUDGET_CELLS = 1_500_000
MAX_LITERALS = 5
MAX_COLUMNS = 40

QUOTED = re.compile(r"'([^']{1,40})'|\"([^\"]{1,40})\"")
# Secuencias de palabras con mayúscula inicial (nombres propios): "Los Angeles", "Fresno".
PROPER = re.compile(r"\b([A-Z][\w'.&-]*(?:\s+(?:de|del|la|of|and|&)?\s*[A-Z][\w'.&-]*)*)")
# Códigos con letras y cifras: "K-9", "A11", "2013-14".
CODE = re.compile(r"\b([A-Za-z]+-?\d[\w-]*|\d+-[A-Za-z][\w-]*)\b")
SKIP = {"What", "Which", "Who", "How", "List", "Give", "Show", "Find", "Name", "Please", "Among", "For",
        "In", "Of", "The", "Is", "Are", "Calculate", "Indicate", "State", "Tell", "When", "Where",
        "Provide", "Identify", "Count", "Mention", "Write", "Describe", "Consider", "Rank", "Compare",
        "There", "This", "That", "Also", "Lists", "Indicates", "Percentage", "Under", "Total"}
# Palabras de SQL que aparecen en las pistas ("DIVIDE(SUM(...))", "IS NULL"): no son valores.
SQL_WORDS = {"AND", "OR", "NOT", "NULL", "IS", "IN", "AS", "ON", "BY", "ORDER", "GROUP", "IS NULL", "IS NOT NULL", "SUM", "AVG", "COUNT", "MAX", "MIN",
             "DIVIDE", "CAST", "CASE", "WHEN", "THEN", "ELSE", "END", "WHERE", "SELECT", "FROM", "LIKE",
             "BETWEEN", "DISTINCT", "SUBSTR", "STRFTIME", "IIF", "REAL", "INTEGER", "ORDER BY", "GROUP BY",
             "LIMIT", "DESC", "ASC", "TRUE", "FALSE"}


def literals(intent: str) -> list[str]:
    out = []
    for a, b in QUOTED.findall(intent or ""):
        out.append(a or b)
    unquoted = QUOTED.sub(" ", intent or "")
    for m in PROPER.findall(unquoted):
        words = m.split()
        while words and words[0] in SKIP:
            words = words[1:]
        if words and len(" ".join(words)) >= 3:
            out.append(" ".join(words))
    out += CODE.findall(unquoted)
    seen, result = set(), []
    for lit in out:
        key = lit.strip().lower()
        if key and key not in seen and not key.isdigit() and not all(w.upper() in SQL_WORDS for w in lit.split()):
            seen.add(key)
            result.append(lit.strip())
    return result[:MAX_LITERALS]


def locate(dsn: str, catalog: Catalog, tables: list[str], lits: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    """Por literal: lista de (tabla, columna, 'exact'|'partial')."""
    found: dict[str, list[tuple[str, str, str]]] = {lit: [] for lit in lits}
    if not lits:
        return found
    # Primero, sin leer filas: los valores frecuentes de pg_stats.
    for tname in tables:
        table = catalog.tables.get(tname)
        for c in (table.columns if table else []):
            if c.type in TEXT_TYPES and c.common:
                common = {v.lower() for v, _ in c.common}
                for lit in lits:
                    if lit.lower() in common:
                        found[lit].append((tname, c.name, "exact"))
    pending = [lit for lit in lits if not found[lit]]
    if not pending:
        return _trim(found)
    lits = pending
    left = BUDGET_CELLS
    options = f"-c statement_timeout={TIMEOUT_MS} -c default_transaction_read_only=on"
    try:
        conn = psycopg.connect(dsn, autocommit=True, options=options)
    except psycopg.Error:
        return found
    with conn:
        for tname in tables:
            table = catalog.tables.get(tname)
            if not table or table.kind == "view" or table.rows > MAX_ROWS:
                continue
            cols = [c.name for c in table.columns if c.type in TEXT_TYPES][:MAX_COLUMNS]
            cells = max(table.rows, 1) * len(cols) * len(lits)
            if not cols or cells > left:
                continue     # una tabla que no cabe se salta, pero las siguientes más pequeñas sí se leen
            left -= cells
            exprs, keys, params = [], [], []
            for col in cols:
                for lit in lits:
                    ident = q.Identifier(col)
                    exprs.append(q.SQL("bool_or(lower({}) = %s)").format(ident))
                    params.append(lit.lower())
                    exprs.append(q.SQL("bool_or({} ILIKE %s)").format(ident))
                    params.append(f"%{lit}%")
                    keys.append((col, lit))
            stmt = q.SQL("SELECT {} FROM {}").format(q.SQL(", ").join(exprs), table_ident(tname))
            try:
                row = conn.execute(stmt, params).fetchone()
            except psycopg.Error:
                continue
            for i, (col, lit) in enumerate(keys):
                exact, partial = row[2 * i], row[2 * i + 1]
                if exact:
                    found[lit].append((tname, col, "exact"))
                elif partial:
                    found[lit].append((tname, col, "partial"))
    return _trim(found)


def _trim(found: dict) -> dict:
    # Si hay coincidencias exactas, las parciales sobran.
    for lit, hits in found.items():
        if any(k == "exact" for _, _, k in hits):
            found[lit] = [h for h in hits if h[2] == "exact"]
        found[lit] = found[lit][:4]
    return found
