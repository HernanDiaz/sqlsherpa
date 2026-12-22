-- Base de datos mínima para probar el harness. No es parte del benchmark.
DROP TABLE IF EXISTS order_items, orders, products, customers;

CREATE TABLE customers (
    id integer PRIMARY KEY,
    name text NOT NULL,
    country char(2) NOT NULL
);

CREATE TABLE products (
    id integer PRIMARY KEY,
    name text NOT NULL,
    price numeric(10, 2) NOT NULL
);

CREATE TABLE orders (
    id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers (id),
    status text NOT NULL,
    created_at date NOT NULL
);

CREATE TABLE order_items (
    order_id integer NOT NULL REFERENCES orders (id),
    product_id integer NOT NULL REFERENCES products (id),
    quantity integer NOT NULL
);

INSERT INTO customers VALUES
    (1, 'Acme', 'ES'), (2, 'Globex', 'FR'), (3, 'Initech', 'ES'), (4, 'Umbrella', 'DE'), (5, 'Hooli', 'FR');

INSERT INTO products VALUES
    (1, 'Teclado', 45.00), (2, 'Monitor', 210.50), (3, 'Ratón', 19.90), (4, 'Portátil', 980.00);

INSERT INTO orders VALUES
    (1, 1, 'P', '2026-01-10'), (2, 1, 'C', '2026-02-03'), (3, 2, 'P', '2026-02-11'),
    (4, 3, 'X', '2026-03-01'), (5, 3, 'P', '2026-03-15'), (6, 4, 'P', '2026-04-02'),
    (7, 5, 'C', '2026-04-20'), (8, 2, 'P', '2026-05-05');

INSERT INTO order_items VALUES
    (1, 1, 2), (1, 3, 1), (2, 4, 1), (3, 2, 2), (4, 1, 1), (5, 2, 1), (5, 3, 3),
    (6, 4, 2), (7, 3, 5), (8, 1, 1), (8, 2, 1);
