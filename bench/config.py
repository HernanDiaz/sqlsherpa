"""Configuración compartida del harness."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTAINER = "sqlsherpa-bench-pg"

# Credenciales de prueba del contenedor local (ver docker-compose.yml).
ADMIN_USER, ADMIN_PASSWORD = "bench", "bench"
RO_USER, RO_PASSWORD = "agent_ro", "agent_ro"


def load_env() -> None:
    """Carga .env si existe, sin pisar variables ya definidas."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if value.strip():
            os.environ.setdefault(key.strip(), value.strip())


def dsn(database: str, admin: bool = False) -> str:
    host = os.environ.get("BENCH_PG_HOST", "127.0.0.1")
    port = os.environ.get("BENCH_PG_PORT", "5544")
    user, password = (ADMIN_USER, ADMIN_PASSWORD) if admin else (RO_USER, RO_PASSWORD)
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"
