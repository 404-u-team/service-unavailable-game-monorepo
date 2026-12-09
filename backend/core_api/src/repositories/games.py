import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import UUID

import asyncpg

from src.simulation.models import Game


class SaveNotFound(LookupError):
    pass


class GameRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def list(self, owner: str) -> list[asyncpg.Record]:
        return await self.pool.fetch(
            """
            SELECT id, state->>'name' AS name, state->>'scenario' AS scenario,
                   COALESCE((state->>'start_minute')::integer, 0) AS start_minute,
                   (state->>'tick')::integer AS tick, (state->>'audience')::float AS audience,
                   (state->>'balance')::float AS balance, saved_at, mode,
                   state->>'start_market' AS start_market
            FROM games WHERE owner = $1 AND generation = 1 ORDER BY saved_at DESC
            """,
            owner,
        )

    async def create(
        self, owner: str, game: Game, elapsed: timedelta = timedelta()
    ) -> datetime | None:
        return await self.pool.fetchval(
            """
            INSERT INTO games (owner, id, state, clock_at, saved_at, mode)
            SELECT $1, $2, $3::jsonb, stamp - $4::interval, stamp, $5
            FROM (SELECT clock_timestamp() AS stamp) AS snapshot
            ON CONFLICT (owner, id) DO NOTHING RETURNING saved_at
            """,
            owner,
            game.id,
            game.model_dump_json(),
            elapsed,
            game.mode,
        )

    async def delete(self, owner: str, game_id: UUID) -> bool:
        deleted = await self.pool.fetchval(
            "DELETE FROM games WHERE owner = $1 AND id = $2 AND generation = 1 RETURNING id",
            owner,
            game_id,
        )
        return deleted is not None

    @asynccontextmanager
    async def lock(
        self, owner: str, game_id: UUID, *, write: bool = False
    ) -> AsyncIterator[tuple[asyncpg.Connection, asyncpg.Record]]:
        async with self.pool.acquire() as connection, connection.transaction():
            if write and await connection.fetchval(
                "SELECT mode FROM games WHERE owner=$1 AND id=$2 AND generation=1", owner, game_id
            ) == "online":
                from src.repositories.world import LOCK

                await connection.execute("SELECT pg_advisory_xact_lock($1)", LOCK)
            row = await connection.fetchrow(
                "SELECT state, clock_at, saved_at, last_seen, mode FROM games WHERE owner = $1 AND id = $2 AND generation = 1 FOR UPDATE",
                owner,
                game_id,
            )
            if row is None:
                raise SaveNotFound
            yield connection, row

    async def record_action(
        self,
        connection: asyncpg.Connection,
        owner: str,
        game_id: UUID,
        request_id: UUID,
        fingerprint: str,
    ) -> bool:
        row = await connection.fetchrow(
            """
            INSERT INTO game_actions (owner, game_id, request_id, fingerprint) VALUES ($1, $2, $3, $4)
            ON CONFLICT DO NOTHING RETURNING fingerprint
            """,
            owner,
            game_id,
            request_id,
            fingerprint,
        )
        if row is not None:
            return True
        existing = await connection.fetchval(
            "SELECT fingerprint FROM game_actions WHERE owner = $1 AND game_id = $2 AND request_id = $3",
            owner,
            game_id,
            request_id,
        )
        if existing != fingerprint:
            raise ValueError("This request ID was already used for a different action.")
        return False

    async def save(
        self,
        connection: asyncpg.Connection,
        owner: str,
        game: Game,
        clock_at: datetime,
        saved_at: datetime,
    ) -> None:
        await connection.execute(
            "UPDATE games SET state = $3::jsonb, clock_at = $4, saved_at = $5 WHERE owner = $1 AND id = $2",
            owner,
            game.id,
            game.model_dump_json(),
            clock_at,
            saved_at,
        )

    async def touch(self, connection, owner: str, game_id: UUID, now: datetime):
        await connection.execute(
            "UPDATE games SET last_seen = $3 WHERE owner = $1 AND id = $2", owner, game_id, now
        )

    async def claim_guest(self, guest: str, account: str, game_id: UUID):
        async with self.pool.acquire() as connection, connection.transaction():
            # The source rows are still available within the transaction. An ID already
            # claimed by this account makes the command safe to retry.
            source = await connection.fetchrow(
                """
                SELECT state, clock_at, last_seen FROM games WHERE owner = $1 AND id = $2
                    AND generation = 1 AND mode = 'solo' FOR UPDATE
                """, guest, game_id,
            )
            if source is None:
                return bool(await connection.fetchval(
                    "SELECT EXISTS (SELECT FROM games WHERE owner=$1 AND id=$2 AND mode='solo' AND generation=1)",
                    account, game_id,
                ))
            await connection.execute(
                """
                INSERT INTO games (owner, id, state, clock_at, saved_at, last_seen)
                VALUES ($1, $2, $3, $4, now(), $5) ON CONFLICT (owner, id) DO NOTHING
                """, account, game_id, source["state"], source["clock_at"], source["last_seen"],
            )
            await connection.execute(
                """
                INSERT INTO game_actions (owner, game_id, request_id, fingerprint)
                SELECT $2, game_id, request_id, fingerprint FROM game_actions WHERE owner=$1 AND game_id=$3
                ON CONFLICT DO NOTHING
                """, guest, account, game_id,
            )
            await connection.execute("DELETE FROM games WHERE owner=$1 AND id=$2", guest, game_id)
            return True

    @staticmethod
    def restore(row: asyncpg.Record) -> Game:
        return Game.model_validate(json.loads(row["state"]))
