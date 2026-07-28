CREATE TABLE public.customers (
    customer_id bigint PRIMARY KEY,
    full_name text NOT NULL,
    mobile text NOT NULL,
    customer_tier text NOT NULL,
    annual_spend numeric(14, 2) NOT NULL
);
