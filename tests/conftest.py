"""Base de prueba en el Postgres local del benchmark (docker compose up -d).

Crea la base `sherpa_test` con varios esquemas, vistas, una tabla particionada,
una clave foránea entre esquemas y una tabla con el mismo nombre en dos
esquemas. Si Postgres no está disponible, los tests se saltan.
"""
import os

import psycopg
import pytest

from bench.config import RO_PASSWORD, RO_USER, dsn

DB = "sherpa_test"

SCHEMA_SQL = f"""
CREATE SCHEMA sales;
CREATE SCHEMA hr;
CREATE SCHEMA private;

CREATE TABLE public.customers (id int PRIMARY KEY, name text NOT NULL, country text);
CREATE TABLE sales.orders (
    order_id int PRIMARY KEY,
    customer_id int REFERENCES public.customers(id),
    status text NOT NULL,
    total numeric(10, 2),
    created date);
CREATE TABLE sales.order_status (status text PRIMARY KEY, meaning text);
CREATE TABLE sales.events (event_id int, happened date, kind text) PARTITION BY RANGE (happened);
CREATE TABLE sales.events_2025 PARTITION OF sales.events FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE sales.events_2026 PARTITION OF sales.events FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
-- Sin clave foránea: el join se deduce por nombre y se verifica con una muestra.
CREATE TABLE sales.shipments (shp_id int PRIMARY KEY, order_id int, carrier text);
CREATE TABLE hr.employees (emp_id int PRIMARY KEY, full_name text, dept_code text);
-- Mismo nombre que public.customers, otro significado.
CREATE TABLE hr.customers (id int PRIMARY KEY, account_manager text);
CREATE TABLE private.salaries (emp_id int, amount numeric);

CREATE VIEW sales.order_totals AS
    SELECT c.country, sum(o.total) AS revenue FROM sales.orders o JOIN public.customers c ON c.id = o.customer_id
    GROUP BY c.country;
CREATE MATERIALIZED VIEW sales.monthly_sales AS
    SELECT date_trunc('month', created)::date AS month, sum(total) AS revenue FROM sales.orders GROUP BY 1;

INSERT INTO public.customers SELECT g, 'Customer ' || g, (ARRAY['Spain', 'France', 'Italy'])[1 + g % 3]
    FROM generate_series(1, 300) g;
INSERT INTO sales.order_status VALUES ('P', 'pending'), ('S', 'shipped'), ('X', 'cancelled');
INSERT INTO sales.orders SELECT g, 1 + g % 300, (ARRAY['P', 'S', 'X'])[1 + g % 3], g % 500 + 0.5,
    DATE '2025-01-01' + g % 700 FROM generate_series(1, 3000) g;
INSERT INTO sales.events SELECT g, DATE '2025-01-01' + g % 700, 'click' FROM generate_series(1, 2000) g;
INSERT INTO sales.shipments SELECT g, g * 2, (ARRAY['DHL', 'UPS'])[1 + g % 2] FROM generate_series(1, 1000) g;
INSERT INTO hr.employees SELECT g, 'Employee ' || g, 'D' || (g % 5) FROM generate_series(1, 50) g;
INSERT INTO hr.customers SELECT g, 'Employee ' || (g % 50 + 1) FROM generate_series(1, 300) g;
REFRESH MATERIALIZED VIEW sales.monthly_sales;
ANALYZE;

GRANT USAGE ON SCHEMA sales, hr TO {RO_USER};
GRANT SELECT ON ALL TABLES IN SCHEMA public, sales, hr TO {RO_USER};
"""


@pytest.fixture(scope="session")
def test_dsn() -> str:
    try:
        with psycopg.connect(dsn("postgres", admin=True), autocommit=True, connect_timeout=3) as conn:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (RO_USER,)).fetchone():
                conn.execute(f"CREATE ROLE {RO_USER} LOGIN PASSWORD '{RO_PASSWORD}'")
            conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {DB}")
    except psycopg.OperationalError as e:
        pytest.skip(f"Postgres del benchmark no disponible: {e}")
    with psycopg.connect(dsn(DB, admin=True), autocommit=True) as conn:
        conn.execute(SCHEMA_SQL)
    return dsn(DB)


@pytest.fixture(scope="session")
def server(test_dsn):
    """El módulo del servidor MCP cargado contra la base de prueba."""
    import importlib
    import sys

    os.environ["SQLSHERPA_DSN"] = test_dsn
    os.environ.pop("SQLSHERPA_SCHEMAS", None)
    sys.modules.pop("sqlsherpa.server", None)
    return importlib.import_module("sqlsherpa.server")
