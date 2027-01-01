def test_find_shows_qualified_names(server):
    out = server.find("orders by customer country with status")
    assert "table sales.orders" in out
    assert "table customers" in out
    assert "sales.orders.customer_id = customers.id" in out


def test_find_describes_named_view(server):
    out = server.find("sales.order_totals")
    assert out.startswith("view sales.order_totals")
    assert "revenue" in out


def test_find_locates_literal_values(server):
    out = server.find("orders from customers in 'France'")
    assert "'France' in customers.country" in out


def test_query_returns_rows(server):
    out = server.query("SELECT count(*) AS n FROM sales.orders WHERE status = 'X'")
    assert '"n": 1000' in out


def test_query_is_read_only(server):
    out = server.query("INSERT INTO public.customers VALUES (999, 'x', 'y')")
    assert out.startswith("Error:") and "read-only" in out


def test_query_error_suggests_qualified_table(server):
    out = server.query("SELECT * FROM employees")
    assert out.startswith("Error:")
    assert "hr.employees" in out


def test_dry_run(server):
    out = server.query("SELECT * FROM sales.orders", dry_run=True)
    assert out.startswith("Valid.")


def test_same_table_name_in_two_schemas(server):
    # 'customers' existe en public y en hr: manda la columna que pide la intención.
    out = server.find("customers account manager")
    assert "table hr.customers" in out


def test_find_is_deterministic_across_processes(test_dsn):
    """La misma intención da el mismo resultado aunque cambie el orden de los hashes de Python."""
    import os
    import subprocess
    import sys

    code = ("import sqlsherpa.server as s; "
            "print(s.find('revenue of cancelled orders by customer country in France'))")
    outs = set()
    for seed in ("1", "2", "3"):
        env = {**os.environ, "SQLSHERPA_DSN": test_dsn, "PYTHONHASHSEED": seed, "PYTHONIOENCODING": "utf-8"}
        outs.add(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                encoding="utf-8", check=True).stdout)
    assert len(outs) == 1
