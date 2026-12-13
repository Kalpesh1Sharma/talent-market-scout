from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

import aiosqlite

from talent_market_scout.settings import Settings


@asynccontextmanager
async def sqlite_connection(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(path, timeout=10) as connection:
        yield connection


class BudgetStatus(NamedTuple):
    allowance: int
    historical: int
    attempted: int
    remaining: int
    run_attempted: int
    run_remaining: int
    rate_limited: bool


class Reservation(StrEnum):
    ACCEPTED = "accepted"
    EXHAUSTED = "exhausted"
    RATE_LIMITED = "rate_limited"
    ALREADY_ATTEMPTED = "already_attempted"


class RequestLedger:
    """Atomic, account-wide reservations shared by the API and the smoke command."""

    def __init__(self, path: Path, allowance: int, historical: int, per_run: int) -> None:
        self.path = path
        self.allowance = allowance
        self.historical = historical
        self.per_run = per_run

    @classmethod
    def from_settings(cls, settings: Settings) -> "RequestLedger":
        return cls(
            settings.scout_budget_path, settings.adzuna_request_budget,
            settings.adzuna_historical_requests, settings.adzuna_run_request_budget,
        )

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with sqlite_connection(self.path) as db:
            await db.executescript("""
                CREATE TABLE IF NOT EXISTS budget (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    historical INTEGER NOT NULL,
                    rate_limited INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS requests (
                    run_id TEXT NOT NULL,
                    query_key TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    reserved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (run_id, query_key, page)
                );
            """)
            await db.execute("INSERT OR IGNORE INTO budget (id, historical) VALUES (1, ?)", (self.historical,))
            await db.commit()

    async def _status(self, db: aiosqlite.Connection, run_id: str | None) -> BudgetStatus:
        async with db.execute(
            """SELECT historical, rate_limited,
                      (SELECT count(*) FROM requests),
                      (SELECT count(*) FROM requests WHERE run_id = ?)
               FROM budget WHERE id = 1""",
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("Request ledger is uninitialized")
        historical, blocked, attempted, run_attempted = row
        return BudgetStatus(
            self.allowance, historical, attempted, max(0, self.allowance - historical - attempted),
            run_attempted, max(0, self.per_run - run_attempted), bool(blocked),
        )

    async def status(self, run_id: str | None = None) -> BudgetStatus:
        async with sqlite_connection(self.path) as db:
            return await self._status(db, run_id)

    async def reserve(self, run_id: str, query_key: str, page: int) -> Reservation:
        async with sqlite_connection(self.path) as db:
            await db.execute("BEGIN IMMEDIATE")
            status = await self._status(db, run_id)
            if status.rate_limited:
                return Reservation.RATE_LIMITED
            if not status.remaining or not status.run_remaining:
                return Reservation.EXHAUSTED
            async with db.execute(
                "INSERT OR IGNORE INTO requests (run_id, query_key, page) VALUES (?, ?, ?)",
                (run_id, query_key, page),
            ) as cursor:
                accepted = cursor.rowcount == 1
            await db.commit()
        return Reservation.ACCEPTED if accepted else Reservation.ALREADY_ATTEMPTED

    async def set_rate_limit(self, blocked: bool) -> None:
        async with sqlite_connection(self.path) as db:
            await db.execute("UPDATE budget SET rate_limited = ? WHERE id = 1", (int(blocked),))
            await db.commit()


class RunBusyError(RuntimeError):
    pass


class RunClaims:
    """Single writer per thread, including across application processes."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def initialize(self) -> None:
        async with sqlite_connection(self.path) as db:
            await db.execute("CREATE TABLE IF NOT EXISTS run_claims (run_id TEXT PRIMARY KEY)")
            await db.commit()

    @asynccontextmanager
    async def claim(self, run_id: str) -> AsyncIterator[None]:
        async with sqlite_connection(self.path) as db:
            async with db.execute("INSERT OR IGNORE INTO run_claims VALUES (?)", (run_id,)) as cursor:
                if cursor.rowcount != 1:
                    raise RunBusyError("An operation is already in progress for this run.")
            await db.commit()
        try:
            yield
        finally:
            async with sqlite_connection(self.path) as db:
                await db.execute("DELETE FROM run_claims WHERE run_id = ?", (run_id,))
                await db.commit()
