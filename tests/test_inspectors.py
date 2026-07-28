from __future__ import annotations

from pathlib import Path

from semigrate.inspectors.csv import CSVOptions, inspect_csv, profile_csv
from semigrate.inspectors.ddl import inspect_ddl

ROOT = Path(__file__).resolve().parents[1]


def test_ddl_detects_unsupported_objects(tmp_path: Path) -> None:
    ddl = tmp_path / "blocked.sql"
    ddl.write_text(
        "CREATE TABLE public.ok (id bigint PRIMARY KEY);\n"
        "CREATE VIEW public.nope AS SELECT id FROM public.ok;\n",
        encoding="utf-8",
    )
    schema = inspect_ddl(ddl, postgres_major=17)
    assert schema.tables[0].name == "ok"
    assert schema.blocked_objects[0].reason_code == "DDL_VIEW_UNSUPPORTED"


def test_ddl_parses_inline_foreign_key_and_index(tmp_path: Path) -> None:
    ddl = tmp_path / "relations.sql"
    ddl.write_text(
        "CREATE TABLE public.parents (id bigint PRIMARY KEY);\n"
        "CREATE TABLE public.children ("
        "id bigint PRIMARY KEY, parent_id bigint NOT NULL "
        "REFERENCES public.parents(id) ON DELETE CASCADE);\n"
        "CREATE INDEX children_parent_idx ON public.children(parent_id);\n",
        encoding="utf-8",
    )
    schema = inspect_ddl(ddl, postgres_major=17)
    children = schema.table("public.children")
    assert children.foreign_keys[0].referred_table == "parents"
    assert children.foreign_keys[0].on_delete == "CASCADE"
    index = next(item for item in children.constraints if item.kind == "index")
    assert index.name == "children_parent_idx"
    assert index.columns == ["parent_id"]


def test_ddl_blocks_alter_table_instead_of_ignoring_it(tmp_path: Path) -> None:
    ddl = tmp_path / "alter.sql"
    ddl.write_text(
        "CREATE TABLE public.items (id bigint PRIMARY KEY);\n"
        "ALTER TABLE public.items ADD COLUMN label text;\n",
        encoding="utf-8",
    )
    schema = inspect_ddl(ddl, postgres_major=17)
    assert any(
        item.reason_code == "DDL_ALTER_TABLE_UNSUPPORTED"
        for item in schema.blocked_objects
    )


def test_csv_inspection_and_bounded_profile() -> None:
    path = ROOT / "examples/crm_import/customers.csv"
    schema = inspect_csv(path, CSVOptions(sample_rows=2))
    table = schema.tables[0]
    assert schema.source_kind == "csv"
    assert table.identity_columns == ["_semigrate_row_number"]
    profile = profile_csv(path, schema, CSVOptions(sample_rows=2))
    assert profile.coverage == "sample"
    assert profile.rows_scanned == 2
    assert any(column.pii_suspected for column in profile.columns)
