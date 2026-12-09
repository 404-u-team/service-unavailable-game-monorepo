from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

import asyncpg

from src.repositories.games import GameRepository
from src.simulation.models import Game

LOCK = 529108447


class WorldRepository(GameRepository):
    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", LOCK)
            yield connection

    async def cursor(self, connection, initial: int) -> int:
        await connection.execute(
            "INSERT INTO world_clock (tick) VALUES ($1) ON CONFLICT DO NOTHING", initial
        )
        return await connection.fetchval("SELECT tick FROM world_clock")

    async def update_cursor(self, connection, tick: int):
        await connection.execute("UPDATE world_clock SET tick=$1", tick)

    async def online_games(self, connection):
        return await connection.fetch(
            "SELECT owner, id, state FROM games WHERE generation=1 AND mode='online' ORDER BY id, owner FOR UPDATE"
        )

    async def online_game(self, connection, owner: str, game_id: UUID):
        return await connection.fetchrow(
            "SELECT state FROM games WHERE owner=$1 AND id=$2 AND generation=1 AND mode='online' FOR UPDATE",
            owner, game_id,
        )

    async def create_online(self, connection, owner: str, game: Game, now: datetime):
        return await connection.fetchval(
            """
            INSERT INTO games (owner,id,state,clock_at,saved_at,mode)
            VALUES ($1,$2,$3,$4,$4,'online')
            ON CONFLICT DO NOTHING RETURNING id
            """, owner, game.id, game.model_dump_json(), now,
        )

    async def delete_online(self, connection, owner: str, game_id: UUID):
        return await connection.fetchval(
            "DELETE FROM games WHERE owner=$1 AND id=$2 AND mode='online' AND generation=1 RETURNING id",
            owner, game_id,
        )

    async def active_operations(self, connection, tick: int):
        return await connection.fetch(
            """
            SELECT * FROM world_operations WHERE NOT refunded
              AND ((start_tick <= $1 AND end_tick >= $1) OR start_tick > $1)
            ORDER BY start_tick,id FOR UPDATE
            """, tick,
        )

    async def outgoing(self, connection, owner: str, game: UUID):
        return await connection.fetch(
            "SELECT * FROM world_operations WHERE owner=$1 AND game_id=$2 ORDER BY start_tick DESC LIMIT 30",
            owner, game,
        )

    async def refund(self, connection, operation: UUID):
        return await connection.fetchval(
            "UPDATE world_operations SET refunded=true WHERE id=$1 AND NOT refunded RETURNING price", operation
        )

    async def offers(self, connection, owner: str, game: UUID, window: int):
        return await connection.fetch(
            """
            SELECT * FROM world_offers WHERE owner=$1 AND game_id=$2 AND window_id=$3 ORDER BY id
            """, owner, game, window,
        )

    async def offer(self, connection, owner, game, window, offer: UUID):
        return await connection.fetchrow(
            """
            SELECT * FROM world_offers WHERE owner=$1 AND game_id=$2 AND window_id=$3 AND id=$4
            """, owner, game, window, offer,
        )

    async def put_offers(self, connection, records: list[tuple]):
        await connection.executemany(
            """
            INSERT INTO world_offers (id,owner,game_id,window_id,target_owner,target_id,target_name,market,bot)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT DO NOTHING
            """, records,
        )

    async def used(self, connection, owner, game, window: int) -> bool:
        return await connection.fetchval(
            "SELECT EXISTS (SELECT FROM world_operations WHERE owner=$1 AND game_id=$2 AND window_id=$3)",
            owner, game, window,
        )

    async def operation_by_request(self, connection, owner, game, request: UUID):
        return await connection.fetchrow(
            "SELECT * FROM world_operations WHERE owner=$1 AND game_id=$2 AND request_id=$3",
            owner, game, request,
        )

    async def unavailable(self, connection, owner, game, target_owner, target_id, tick, cooldown, pair_cooldown):
        return await connection.fetchval(
            """
            SELECT EXISTS (SELECT FROM world_operations
            WHERE NOT refunded AND (
                (target_owner=$3 AND target_id=$4 AND start_tick > $5::bigint - $6::int)
                OR (start_tick > $5::bigint - $7::int AND (
                    (owner=$1 AND game_id=$2 AND target_owner=$3 AND target_id=$4)
                    OR (owner=$3 AND game_id=$4 AND target_owner=$1 AND target_id=$2)
                ))
            ))
            """, owner, game, target_owner, target_id, tick, cooldown, pair_cooldown,
        )

    async def insert_operation(self, connection, record: tuple):
        return await connection.fetchrow(
            """
            INSERT INTO world_operations
              (id,owner,game_id,request_id,fingerprint,window_id,target_owner,target_id,target_name,
               start_tick,end_tick,synthetic_rps,price)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) RETURNING *
            """, *record,
        )

    async def market_holds(self, connection, tick: int) -> dict[str, float]:
        rows = await connection.fetch(
            "SELECT market, sum(population) AS amount FROM world_market_holds WHERE release_tick > $1 GROUP BY market",
            tick,
        )
        return {row["market"]: row["amount"] for row in rows}

    async def hold_departures(self, connection, release_tick: int, populations: dict[str, float]):
        await connection.executemany(
            """
            INSERT INTO world_market_holds (market, release_tick, population) VALUES ($1, $2, $3)
            ON CONFLICT (market, release_tick) DO NOTHING
            """,
            [(market, release_tick, amount) for market, amount in populations.items() if amount > 0],
        )
        await connection.execute("DELETE FROM world_market_holds WHERE release_tick <= $1", release_tick - 144)

    async def prune(self, connection, tick: int, window: int):
        await connection.execute("DELETE FROM world_offers WHERE window_id < $1", window - 1)
        await connection.execute("DELETE FROM games WHERE owner LIKE 'guest:%' AND generation=1 AND last_seen < now() - interval '24 hours'")
        await connection.execute("DELETE FROM account_sessions WHERE expires_at < now()")
        await connection.execute("DELETE FROM auth_rate_limits WHERE expires_at < now()")
        await connection.execute("DELETE FROM oidc_requests WHERE expires_at < now()")
        await connection.execute("DELETE FROM account_challenges WHERE expires_at < now() - interval '1 day'")
