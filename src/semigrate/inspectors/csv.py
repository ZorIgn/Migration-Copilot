from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean

from charset_normalizer import from_path

from semigrate.canonical import sha256_file
from semigrate.models import (
    ColumnIR,
    ColumnProfile,
    ConstraintIR,
    DatasetProfile,
    SchemaIR,
    TableIR,
)


@dataclass(frozen=True)
class CSVOptions:
    encoding: str | None = None
    delimiter: str | None = None
    quotechar: str = '"'
    escapechar: str | None = None
    null_tokens: tuple[str, ...] = ("NULL", "\\N")
    sample_rows: int = 100_000
    schema_name: str = "staging"
    table_name: str | None = None


def _encoding(path: Path, configured: str | None) -> str:
    if configured:
        return configured
    best = from_path(path).best()
    detected = best.encoding if best and best.encoding else "utf-8"
    if detected.lower().replace("_", "-") in {"ascii", "us-ascii"}:
        return "utf-8"
    return detected


def _dialect(
    path: Path,
    encoding: str,
    options: CSVOptions,
) -> csv.Dialect | type[csv.Dialect]:
    with path.open("r", encoding=encoding, errors="strict", newline="") as stream:
        sample = stream.read(64 * 1024)
    if options.delimiter:

        class ConfiguredDialect(csv.excel):
            delimiter = options.delimiter
            quotechar = options.quotechar
            escapechar = options.escapechar

        return ConfiguredDialect()
    return csv.Sniffer().sniff(sample, delimiters=",;\t|")


def _infer_type(values: list[str]) -> str:
    nonempty = [value for value in values if value != ""]
    if not nonempty:
        return "text"
    if all(re.fullmatch(r"[+-]?\d+", value) for value in nonempty):
        return "bigint"
    if all(re.fullmatch(r"[+-]?(?:\d+\.\d+|\d+)", value) for value in nonempty):
        return "numeric"
    if all(value.lower() in {"true", "false", "t", "f", "yes", "no"} for value in nonempty):
        return "boolean"
    parsed_dates = 0
    for value in nonempty[:100]:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            parsed_dates += 1
        except ValueError:
            pass
    if parsed_dates == min(len(nonempty), 100):
        has_zone = any(("Z" in value or "+" in value[10:]) for value in nonempty)
        return "timestamptz" if has_zone else "timestamp"
    return "text"


def _is_pii(name: str) -> bool:
    return bool(
        re.search(
            r"(email|e_mail|phone|mobile|ssn|passport|id_card|national_id|address|"
            r"first_name|last_name|full_name)",
            name,
            re.I,
        )
    )


def inspect_csv(path: Path, options: CSVOptions | None = None) -> SchemaIR:
    options = options or CSVOptions()
    encoding = _encoding(path, options.encoding)
    dialect = _dialect(path, encoding, options)
    with path.open("r", encoding=encoding, errors="strict", newline="") as stream:
        reader = csv.reader(stream, dialect)
        try:
            headers = next(reader)
        except StopIteration as exc:
            raise ValueError("CSV file is empty") from exc
        if not headers or any(not header.strip() for header in headers):
            raise ValueError("CSV requires a non-empty header row")
        if len(set(headers)) != len(headers):
            raise ValueError("CSV duplicate headers are BLOCKED; provide unique aliases")
        samples: list[list[str]] = [[] for _ in headers]
        for row_index, row in enumerate(reader):
            if len(row) != len(headers):
                continue
            for index, value in enumerate(row):
                if value not in options.null_tokens:
                    samples[index].append(value)
            if row_index >= 999:
                break
    columns = [
        ColumnIR(
            name="_semigrate_row_number",
            data_type="bigint",
            nullable=False,
            ordinal=0,
        )
    ]
    columns.extend(
        ColumnIR(
            name=header.strip(),
            data_type=_infer_type(samples[index]),
            nullable=True,
            ordinal=index + 1,
        )
        for index, header in enumerate(headers)
    )
    table_name = options.table_name or re.sub(r"\W+", "_", path.stem).strip("_").lower()
    return SchemaIR(
        source_kind="csv",
        encoding=encoding,
        tables=[
            TableIR(
                schema_name=options.schema_name,
                name=table_name,
                columns=columns,
                constraints=[
                    ConstraintIR(
                        name=f"{table_name}_row_number_pk",
                        kind="primary_key",
                        columns=["_semigrate_row_number"],
                    )
                ],
            )
        ],
        input_fingerprint=sha256_file(path),
        source_options={
            "encoding": encoding,
            "delimiter": dialect.delimiter,
            "quotechar": dialect.quotechar,
            "escapechar": dialect.escapechar,
            "null_tokens": list(options.null_tokens),
        },
    )


def profile_csv(path: Path, schema: SchemaIR, options: CSVOptions | None = None) -> DatasetProfile:
    options = options or CSVOptions()
    encoding = _encoding(path, options.encoding or schema.encoding)
    dialect = _dialect(path, encoding, options)
    counters: dict[str, Counter[str]]
    values: dict[str, list[str]]
    null_counts: Counter[str] = Counter()
    patterns: dict[str, Counter[str]]
    rows_scanned = 0
    bad_rows = 0
    with path.open("r", encoding=encoding, errors="strict", newline="") as stream:
        reader = csv.DictReader(stream, dialect=dialect)
        headers = reader.fieldnames or []
        counters = {header: Counter() for header in headers}
        values = {header: [] for header in headers}
        patterns = {header: Counter() for header in headers}
        for row in reader:
            if None in row:
                bad_rows += 1
                continue
            rows_scanned += 1
            for header in headers:
                value = row.get(header)
                if value is None or value in options.null_tokens:
                    null_counts[header] += 1
                    continue
                counters[header][value] += 1
                values[header].append(value)
                if re.fullmatch(r"[+-]?\d+", value):
                    patterns[header]["integer"] += 1
                elif re.fullmatch(r"[+-]?(?:\d+\.\d+|\d+)", value):
                    patterns[header]["decimal"] += 1
                elif "@" in value:
                    patterns[header]["email_like"] += 1
                else:
                    patterns[header]["text"] += 1
            if rows_scanned >= options.sample_rows:
                break
    table = schema.tables[0]
    profiles: list[ColumnProfile] = []
    for column in table.columns:
        if column.name == "_semigrate_row_number":
            continue
        column_values = values[column.name]
        ordered = sorted(column_values)
        profiles.append(
            ColumnProfile(
                name=column.name,
                inferred_type=column.data_type,
                row_count=rows_scanned,
                null_count=null_counts[column.name],
                distinct_count=len(counters[column.name]),
                min_value=ordered[0] if ordered and column.data_type != "text" else None,
                max_value=ordered[-1] if ordered and column.data_type != "text" else None,
                average_length=mean(map(len, column_values)) if column_values else None,
                patterns=dict(patterns[column.name]),
                top_values=counters[column.name].most_common(10),
                pii_suspected=_is_pii(column.name),
            )
        )
    return DatasetProfile(
        source_fingerprint=schema.fingerprint,
        coverage="sample" if rows_scanned >= options.sample_rows else "full",
        rows_scanned=rows_scanned,
        total_rows=rows_scanned if rows_scanned < options.sample_rows else None,
        columns=profiles,
        warnings=[f"{bad_rows} malformed rows were excluded"] if bad_rows else [],
    )
