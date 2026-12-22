"""Acceso directo a Postgres para el evaluador (no pasa por MCP)."""
import psycopg


def run_sql(dsn: str, sql: str, timeout_s: int = 30) -> list[tuple]:
    """Ejecuta una consulta y devuelve todas las filas."""
    options = f"-c statement_timeout={timeout_s * 1000}"
    with psycopg.connect(dsn, autocommit=True, options=options) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if cur.description else []
