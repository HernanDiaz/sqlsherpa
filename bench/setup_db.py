"""Prepara las bases de datos del benchmark en el contenedor local.

    python -m bench.setup_db fixture
    python -m bench.setup_db bird ruta/a/BIRD_dev.sql
"""
import subprocess
import sys
from pathlib import Path

import psycopg

from .config import ADMIN_USER, CONTAINER, RO_PASSWORD, RO_USER, ROOT, dsn, load_env


def _ensure_database(name: str) -> None:
    with psycopg.connect(dsn("postgres", admin=True), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{name}"')


def _grant_read_only(name: str) -> None:
    """Rol de solo lectura con el que se conectan los conectores MCP y el evaluador."""
    with psycopg.connect(dsn(name, admin=True), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (RO_USER,)).fetchone():
            conn.execute(f"CREATE ROLE {RO_USER} LOGIN PASSWORD '{RO_PASSWORD}'")
        conn.execute(f"ALTER ROLE {RO_USER} SET default_transaction_read_only = on")
        conn.execute(f'GRANT CONNECT ON DATABASE "{name}" TO {RO_USER}')
        conn.execute(f"GRANT USAGE ON SCHEMA public TO {RO_USER}")
        conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {RO_USER}")


def _create_dump_owners(sql_file: Path) -> None:
    """Un volcado de pg_dump asigna las tablas a su rol de origen; se crea vacío para que cargue."""
    owners = set()
    with sql_file.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("ALTER ") and " OWNER TO " in line:
                owners.add(line.rsplit(" OWNER TO ", 1)[1].strip().rstrip(";").strip('"'))
    with psycopg.connect(dsn("postgres", admin=True), autocommit=True) as conn:
        for owner in owners:
            if not owner.replace("_", "").isalnum():
                sys.exit(f"Nombre de rol inesperado en el volcado: {owner!r}")
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (owner,)).fetchone():
                conn.execute(f'CREATE ROLE "{owner}" NOLOGIN')


def _load_with_psql(name: str, sql_file: Path) -> None:
    """Carga con psql dentro del contenedor (los volcados usan COPY ... FROM stdin)."""
    target = f"/tmp/{sql_file.name}"
    subprocess.run(["docker", "cp", str(sql_file), f"{CONTAINER}:{target}"], check=True)
    subprocess.run(
        ["docker", "exec", CONTAINER, "psql", "-q", "-v", "ON_ERROR_STOP=1",
         "-U", ADMIN_USER, "-d", name, "-f", target],
        check=True,
    )
    subprocess.run(["docker", "exec", "-u", "root", CONTAINER, "rm", "-f", target], check=True)


def main() -> None:
    load_env()
    if len(sys.argv) < 2 or sys.argv[1] not in ("fixture", "bird"):
        sys.exit(__doc__)
    name = sys.argv[1]
    if name == "fixture":
        sql_file = ROOT / "bench" / "fixtures" / "fixture.sql"
    else:
        if len(sys.argv) < 3:
            sys.exit("Falta la ruta a BIRD_dev.sql")
        sql_file = Path(sys.argv[2]).resolve()
    if not sql_file.exists():
        sys.exit(f"No existe {sql_file}")
    _ensure_database(name)
    _create_dump_owners(sql_file)
    _load_with_psql(name, sql_file)
    _grant_read_only(name)
    with psycopg.connect(dsn(name), autocommit=True) as conn:
        n = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchone()[0]
    print(f"Base de datos '{name}' lista: {n} tablas, accesible como {RO_USER} (solo lectura).")


if __name__ == "__main__":
    main()
