CREATE SCHEMA IF NOT EXISTS legacy;

CREATE TABLE legacy.orders (
    id bigint PRIMARY KEY,
    customer_id bigint NOT NULL,
    total numeric(12, 2) NOT NULL,
    status text NOT NULL,
    created_at timestamp without time zone NOT NULL
);
