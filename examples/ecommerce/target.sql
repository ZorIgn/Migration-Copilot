CREATE TABLE public.orders (
    id bigint PRIMARY KEY,
    customer_id bigint NOT NULL,
    amount_cents bigint NOT NULL,
    status text NOT NULL,
    created_at timestamp without time zone NOT NULL
);
