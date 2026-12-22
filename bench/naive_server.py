"""Conector MCP ingenuo: vuelca el esquema entero y devuelve todas las filas en JSON.

Sirve como línea base controlada y para probar el harness sin depender de un
conector externo. Imita lo que hacen los conectores genéricos de Postgres.
"""
import json
import os

import psycopg
from mcp.server.mcpserver import MCPServer

DSN = os.environ["NAIVE_DSN"]
mcp = MCPServer("naive-postgres")


@mcp.tool()
def list_schema() -> str:
    """Return every table in the database with its columns and types."""
    with psycopg.connect(DSN, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' ORDER BY table_name, ordinal_position"
        ).fetchall()
    tables: dict[str, list[str]] = {}
    for table, column, dtype in rows:
        tables.setdefault(table, []).append(f"  {column} {dtype}")
    return "\n\n".join(f"CREATE TABLE {t} (\n" + ",\n".join(cols) + "\n);" for t, cols in tables.items())


@mcp.tool()
def run_sql(sql: str) -> str:
    """Execute a read-only SQL query and return all rows as JSON."""
    with psycopg.connect(DSN, autocommit=True, options="-c statement_timeout=30000") as conn:
        cur = conn.execute(sql)
        if not cur.description:
            return "[]"
        names = [d.name for d in cur.description]
        return json.dumps([dict(zip(names, row)) for row in cur.fetchall()], default=str)


if __name__ == "__main__":
    mcp.run()
