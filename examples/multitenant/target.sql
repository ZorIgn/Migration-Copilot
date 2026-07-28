CREATE TABLE public.accounts (
    account_id bigint NOT NULL,
    tenant_id bigint NOT NULL,
    external_key text NOT NULL,
    display_name text NOT NULL,
    PRIMARY KEY (tenant_id, account_id),
    UNIQUE (tenant_id, external_key)
);
