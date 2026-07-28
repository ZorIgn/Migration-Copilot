CREATE SCHEMA IF NOT EXISTS legacy;

CREATE TABLE legacy.accounts (
    account_id bigint PRIMARY KEY,
    external_key text NOT NULL UNIQUE,
    display_name text NOT NULL
);
