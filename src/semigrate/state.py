from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


class ProjectLockedError(RuntimeError):
    pass


class StateStore:
    def __init__(self, project_root: Path):
        self.project_root = project_root.resolve()
        self.state_root = self.project_root / ".semigrate"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.database_path = self.state_root / "state.sqlite"
        self.lock_path = self.state_root / "project.lock"
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_id TEXT,
                    detail TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    subject_id TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        try:
            descriptor = os.open(
                self.lock_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError as exc:
            raise ProjectLockedError("Another semigrate write job owns this project") from exc
        try:
            os.write(descriptor, str(os.getpid()).encode("ascii"))
            os.close(descriptor)
            yield
        finally:
            self.lock_path.unlink(missing_ok=True)

    def upsert_job(
        self,
        job_id: str,
        *,
        kind: str,
        status: str,
        plan_id: str | None = None,
        detail: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs(id, kind, status, plan_id, detail, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status,
                    detail=excluded.detail,
                    updated_at=excluded.updated_at
                """,
                (job_id, kind, status, plan_id, detail, now, now),
            )

    def jobs(self) -> list[dict[str, str | None]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, kind, status, plan_id, detail, created_at, updated_at "
                "FROM jobs ORDER BY created_at DESC"
            )
            return [dict(row) for row in rows]
