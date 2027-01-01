"""Resultados guardados en el servidor (r1, r2, ...), consultables sin volver a la BD.

Se guardan en un SQLite en memoria por proceso: no hace falta ninguna
dependencia ni permisos en la base de datos del cliente.
"""
import re
import sqlite3
from datetime import date, datetime
from decimal import Decimal

MAX_ROWS = 1_000_000
REF = re.compile(r"\b(?:from|join)\s+(r\d+)\b", re.I)


def _sqlite_value(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v)
    if v is None or isinstance(v, (int, float, str)):
        return v
    return str(v)


class ResultStore:
    def __init__(self):
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        self._count = 0
        self.names: set[str] = set()

    def save(self, columns: list[str], rows: list[tuple]) -> str:
        self._count += 1
        ref = f"r{self._count}"
        # Nombres de columna únicos: dos columnas "count" en Postgres son válidas.
        seen, cols = {}, []
        for c in columns:
            n = seen.get(c, 0)
            seen[c] = n + 1
            cols.append(c if n == 0 else f"{c}_{n + 1}")
        quoted = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
        self._db.execute(f"CREATE TABLE {ref} ({quoted})")
        if rows:
            marks = ", ".join("?" for _ in cols)
            self._db.executemany(f"INSERT INTO {ref} VALUES ({marks})",
                                 ([_sqlite_value(v) for v in r] for r in rows))
        self.names.add(ref)
        return ref

    def refers_to_saved(self, sql: str) -> bool:
        return any(m.lower() in self.names for m in REF.findall(sql))

    def query(self, sql: str) -> tuple[list[str], list[tuple]]:
        cur = self._db.execute(sql)
        names = [d[0] for d in cur.description] if cur.description else []
        return names, cur.fetchmany(MAX_ROWS)
