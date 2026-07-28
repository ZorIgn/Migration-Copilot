CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE SCHEMA IF NOT EXISTS legacy;

CREATE TABLE legacy.orders (
    id bigint PRIMARY KEY,
    customer_id bigint NOT NULL,
    total numeric(12, 2) NOT NULL,
    status text NOT NULL,
    created_at timestamp without time zone NOT NULL
);

INSERT INTO legacy.orders (id, customer_id, total, status, created_at) VALUES
    (1, 101, 12.99, 'paid', '2026-01-02 10:30:00'),
    (2, 102, 100.00, 'shipped', '2026-01-03 11:45:00');

CREATE TABLE public.orders (
    id bigint PRIMARY KEY,
    customer_id bigint NOT NULL,
    amount_cents bigint NOT NULL,
    status text NOT NULL,
    created_at timestamp without time zone NOT NULL
);
