"""Base `bird_scale`: BIRD (75 tablas en public) más ~450 tablas de distracción en 10 esquemas.

Mide si find sigue encontrando las tablas correctas cuando la base se parece
más a una real: cientos de tablas, varios esquemas, nombres que se repiten
(`crm.customers`, `support.posts`, `education.schools`...) y tablas históricas,
de staging y de auditoría. Las preguntas y consultas de referencia de BIRD
siguen valiendo sin cambios, porque sus tablas están en el esquema por defecto.

    python -m bench.scale            # crea bird_scale a partir de bird
    python -m bench.coverage bench/tasks/bird_holdout150.jsonl --db=bird_scale

Los datos son deterministas (semilla fija).
"""
import random

import psycopg

from .config import RO_USER, dsn, load_env
from .setup_db import _grant_read_only

SEED = 20270101
DB = "bird_scale"

DOMAINS = {
    "hr": ["employee", "department", "position", "payroll", "payslip", "leave_request", "timesheet", "benefit",
           "training", "candidate", "interview", "contract", "performance_review", "skill", "shift"],
    "finance": ["account", "invoice", "payment", "ledger_entry", "journal", "budget", "expense", "tax_rate",
                "currency", "cost_center", "vendor", "purchase_order", "receipt", "bank_statement", "credit_note"],
    "inventory": ["products", "warehouse", "stock_level", "sku", "supplier", "bin_location", "transfer", "lot",
                  "reorder_rule", "category", "price_list", "uom", "count_sheet", "damage_report", "shipment"],
    "crm": ["customers", "contact", "lead", "opportunity", "campaign", "segment", "activity", "call_log",
            "note", "tags", "users", "territory", "quote", "deal_stage", "churn_score"],
    "marketing": ["campaign", "ad", "click", "impression", "channel", "landing_page", "newsletter", "subscriber",
                  "coupon", "event", "survey", "response", "influencer", "budget", "attribution"],
    "support": ["ticket", "comments", "posts", "votes", "badges", "agent", "sla", "escalation", "kb_article",
                "satisfaction", "queue", "macro", "tags", "status", "channel"],
    "analytics": ["daily_kpi", "session", "pageview", "funnel_step", "cohort", "retention", "experiment",
                  "variant", "metric", "dashboard", "report", "snapshot", "forecast", "anomaly", "segment"],
    "legacy": ["cust_mst", "ord_hdr", "ord_ln", "itm_mst", "emp_mst", "dept_mst", "pay_hist", "inv_hdr",
               "inv_ln", "gl_acct", "vnd_mst", "prc_lst", "shp_hdr", "rtn_hdr", "loc_mst"],
    "sports": ["team", "player", "match", "seasons", "league", "referee", "stadium", "transfer", "injury",
               "fixture", "coach", "standing", "goal", "card", "lineup"],
    "education": ["schools", "student", "teacher", "course", "enrollment", "grade", "examination", "attendance",
                  "district", "classroom", "scholarship", "semester", "assignment", "club", "county"],
}
SUFFIXES = ["", "_hist", "_archive", "_stg", "_daily", "_audit", "_2019", "_map", "_bak", "_v2"]

TEXT_POOLS = {
    "status": ["active", "inactive", "pending", "closed", "cancelled"],
    "type": ["standard", "premium", "internal", "external", "other"],
    "country": ["USA", "Spain", "France", "Germany", "Italy", "Canada", "Mexico", "Japan"],
    "city": ["Fresno", "Los Angeles", "San Diego", "Madrid", "Paris", "Berlin", "Toronto", "Osaka"],
    "currency": ["USD", "EUR", "GBP", "CZK", "JPY"],
    "channel": ["web", "email", "phone", "store", "partner"],
    "code": ["A1", "B2", "C3", "D4", "E5", "F6"],
    "region": ["north", "south", "east", "west", "central"],
    "segment": ["SME", "LAM", "KAM", "retail", "public"],
    "category": ["electronics", "food", "clothing", "tools", "books"],
}
EXTRA_COLUMNS = [
    ("name", "text"), ("description", "text"), ("code", "text"), ("status", "text"), ("type", "text"),
    ("created_at", "timestamp"), ("updated_at", "timestamp"), ("start_date", "date"), ("end_date", "date"),
    ("amount", "numeric(12,2)"), ("price", "numeric(10,2)"), ("qty", "int"), ("score", "int"),
    ("rating", "real"), ("country", "text"), ("city", "text"), ("email", "text"), ("phone", "text"),
    ("title", "text"), ("is_active", "boolean"), ("notes", "text"), ("currency", "text"),
    ("channel", "text"), ("region", "text"), ("segment", "text"), ("category", "text"), ("year", "int"),
]


def _value_expr(col: str, typ: str, rng: random.Random) -> str:
    if col in TEXT_POOLS:
        pool = TEXT_POOLS[col]
        return "(ARRAY[" + ", ".join(f"'{v}'" for v in pool) + f"])[1 + (g * {rng.randint(3, 97)}) % {len(pool)}]"
    if typ == "text":
        return f"'{col} ' || (g * {rng.randint(3, 97)}) % {rng.randint(20, 5000)}"
    if typ in ("timestamp", "date"):
        return f"(TIMESTAMP '2015-01-01' + ((g * {rng.randint(3, 97)}) % 3650) * INTERVAL '1 day')::{typ}"
    if typ.startswith("numeric") or typ == "real":
        return f"((g * {rng.randint(3, 97)}) % 10000) / 100.0"
    if typ == "boolean":
        return f"g % {rng.randint(2, 5)} = 0"
    if col == "year":
        return f"2000 + g % 25"
    return f"(g * {rng.randint(3, 97)}) % {rng.randint(5, 1000)}"


def build_sql(rng: random.Random) -> tuple[list[str], int]:
    stmts, count = [], 0
    for schema, entities in DOMAINS.items():
        stmts.append(f"CREATE SCHEMA {schema}")
        names = []
        for ent in entities:
            names.append(ent)
        # Variantes históricas, de staging, etc. hasta ~45 tablas por esquema.
        for ent in entities:
            for suf in rng.sample(SUFFIXES[1:], 2):
                names.append(ent + suf)
        for name in names:
            base = next(e for e in entities if name.startswith(e))
            key = f"{base.rstrip('s')}_id"
            cols = [(key, "int")]
            refs = [e for e in rng.sample(entities, 3) if e != base][:rng.randint(0, 2)]
            for r in refs:
                cols.append((f"{r.rstrip('s')}_id", "int"))
            cols += rng.sample(EXTRA_COLUMNS, rng.randint(3, 9))
            rows = rng.choice([30, 200, 800, 2000, 5000])
            ddl = ", ".join(f"{c} {t}" for c, t in cols)
            stmts.append(f"CREATE TABLE {schema}.{name} ({ddl}, PRIMARY KEY ({key}))")
            exprs = ["g"] + [f"1 + (g * 7) % 30" for _ in refs] + [_value_expr(c, t, rng) for c, t in cols[1 + len(refs):]]
            stmts.append(f"INSERT INTO {schema}.{name} SELECT {', '.join(exprs)} FROM generate_series(1, {rows}) g")
            count += 1
        # Algunas vistas, como en una base real.
        for ent in rng.sample(entities, 2):
            stmts.append(f"CREATE VIEW {schema}.v_{ent}_summary AS SELECT count(*) AS n FROM {schema}.{ent}")
            count += 1
    return stmts, count


def main() -> None:
    load_env()
    rng = random.Random(SEED)
    with psycopg.connect(dsn("postgres", admin=True), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')
        # Copia física de bird: rápida, y bird no puede tener conexiones abiertas.
        conn.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = \'bird\'')
        conn.execute(f'CREATE DATABASE "{DB}" TEMPLATE bird')
    stmts, count = build_sql(rng)
    with psycopg.connect(dsn(DB, admin=True), autocommit=True) as conn:
        for s in stmts:
            conn.execute(s)
        conn.execute("ANALYZE")
        for schema in DOMAINS:
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO {RO_USER}")
            conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {RO_USER}")
    _grant_read_only(DB)
    with psycopg.connect(dsn(DB)) as conn:
        n = conn.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                         "WHERE c.relkind IN ('r', 'v') AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
                         ).fetchone()[0]
    print(f"{DB}: {count} tablas y vistas añadidas, {n} en total visibles para {RO_USER}")


if __name__ == "__main__":
    main()
