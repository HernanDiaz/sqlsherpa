from sqlsherpa.catalog import Catalog, quote_table


def test_loads_every_schema_the_role_can_use(test_dsn):
    cat = Catalog.load(test_dsn)
    # Esquema por defecto sin prefijo; los demás, cualificados.
    assert "customers" in cat.tables
    assert {"sales.orders", "hr.employees", "hr.customers"} <= set(cat.tables)
    # Sin USAGE en private: no aparece.
    assert not any(t.startswith("private.") for t in cat.tables)


def test_views_and_partitions(test_dsn):
    cat = Catalog.load(test_dsn)
    assert cat.tables["sales.order_totals"].kind == "view"
    assert cat.tables["sales.monthly_sales"].kind == "materialized view"
    # La tabla particionada aparece una vez, con las filas de sus particiones.
    assert "sales.events" in cat.tables
    assert not any("events_20" in t for t in cat.tables)
    assert cat.tables["sales.events"].rows == 2000


def test_schema_filter(test_dsn):
    cat = Catalog.load(test_dsn, ["sales"])
    assert set(cat.tables) >= {"orders", "order_status"}   # único esquema: sin prefijo
    assert not any("employees" in t for t in cat.tables)


def test_cross_schema_foreign_key_and_inferred_join(test_dsn):
    cat = Catalog.load(test_dsn)
    assert cat.tables["sales.orders"].column("customer_id").fk == "customers.id"
    lines = cat.join_lines(["sales.orders", "customers", "sales.shipments"])
    assert "sales.orders.customer_id = customers.id" in lines
    assert "sales.shipments.order_id = sales.orders.order_id (inferred)" in lines


def test_quoting_and_resolution(test_dsn):
    cat = Catalog.load(test_dsn)
    assert quote_table("sales.orders") == "sales.orders"
    assert quote_table("customers") == "customers"
    assert cat.resolve("employees") == "hr.employees"        # única: se resuelve sin esquema
    assert cat.resolve("customers") == "customers"           # nombre exacto del esquema por defecto
    assert cat.resolve("hr.customers") == "hr.customers"
    assert cat.named_tables("describe sales.orders") == ["sales.orders"]


def test_notes_on_qualified_columns(test_dsn):
    cat = Catalog.load(test_dsn)
    assert cat.add_note("sales.orders.status", "'X' = cancelled") == "sales.orders"
    assert cat.add_note("employees.dept_code", "D0 = sales") == "hr.employees"
    assert cat.add_note("nope.column", "x") is None
