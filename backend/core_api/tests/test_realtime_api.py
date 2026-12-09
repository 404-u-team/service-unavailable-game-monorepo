"""Run only against an isolated development database and API."""

import os
import re
import unittest
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import asyncpg

from src.api.game_schemas import OperationParameters, OperationPurchase
from src.config import settings
from src.repositories.users import UserRepository
from src.repositories.world import WorldRepository
from src.services.auth import AuthService
from src.services.world import WorldService
from src.simulation.realtime import PROTECTION_TICKS, world_tick
from src.simulation.topology import RuleError
from tests.test_game_api import API_URL, action, call, session

DATABASE = os.environ.get("TEST_REALTIME_DATABASE_URL")


@unittest.skipUnless(API_URL and DATABASE, "Set isolated TEST_REALTIME_DATABASE_URL and TEST_GAME_API_URL.")
class RealtimeApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = await asyncpg.create_pool(DATABASE, min_size=1, max_size=2)
        self.addAsyncCleanup(self.pool.close)
        self.users = UserRepository(self.pool)
        self.auth = AuthService(self.users)
        suffix = uuid4().hex[:12]
        self.email = f"integration_{suffix}@example.com"
        self.password = "temporary integration password"
        self.client = session()
        self.world = WorldService(WorldRepository(self.pool))
        self.game = str(uuid4())
        with patch.object(settings, "smtp_host", "test-mail"), patch.object(settings, "smtp_from", "test@example.com"):
            self.account, token = await self.auth.register(f"test_{suffix}", self.email, self.password)
        self.owner = f"account:{self.account['id']}"
        self.client.addheaders = [("Cookie", f"su_account={token}")]

        async def cleanup():
            await self.pool.execute("DELETE FROM games WHERE owner=$1", self.owner)
            await self.pool.execute("DELETE FROM world_operations WHERE owner=$1", self.owner)
            await self.pool.execute("DELETE FROM users WHERE id=$1", self.account["id"])

        self.addAsyncCleanup(cleanup)

    async def test_verification_and_solo_save_on_another_session(self):
        payload = {"id": self.game, "name": "Integration", "mode": "online", "start_market": "ca"}
        self.assertEqual(call(self.client, method="POST", payload=payload)[0], 422)
        with patch("src.services.auth.send_mail") as mail:
            await self.auth.send_code(self.account, "verify")
        code = re.search(r"\b\d{6}\b", mail.call_args.args[2])[0]
        with self.assertRaisesRegex(ValueError, "incorrect"):
            await self.auth.confirm(self.account, "verify", "999999" if code != "999999" else "000000")
        await self.auth.confirm(self.account, "verify", code)
        with self.assertRaisesRegex(ValueError, "expired"):
            await self.auth.confirm(self.account, "verify", code)

        status, save = call(self.client, method="POST", payload={**payload, "mode": "solo"})
        self.assertEqual(status, 201, save)
        self.assertEqual(save["start_market"], "ca")
        other = session()
        _, token = await self.auth.login(self.email, self.password)
        other.addheaders = [("Cookie", f"su_account={token}")]
        self.assertEqual(call(other)[1][0]["id"], self.game)
        self.assertEqual(call(session(), f"/{self.game}")[0], 404)

    async def test_shared_clock_and_atomic_operation_replay(self):
        await self.pool.execute("UPDATE users SET email_verified_at=now() WHERE id=$1", self.account["id"])
        status, state = call(self.client, method="POST", payload={
            "id": self.game, "name": "Integration", "mode": "online", "start_market": "ca",
        })
        self.assertEqual(status, 201, state)
        self.assertIsNotNone(state["next_tick_at"])
        self.assertEqual(call(self.client, f"/{self.game}/clock", "PUT", action(speed=50))[0], 422)
        self.assertEqual(call(self.client, f"/{self.game}/export")[0], 422)

        from uuid import UUID

        game_id = UUID(self.game)
        repo = self.world.repository
        async with repo.transaction() as conn:
            now = datetime.now(UTC)
            tick = world_tick(now)
            records = await repo.online_games(conn)
            games = {(row["owner"], row["id"]): repo.restore(row) for row in records}
            active = games[self.owner, game_id]
            active.world_tick = tick
            active.joined_world_tick = tick - PROTECTION_TICKS
            active.capacity_samples = [next(g.capacity_samples[0] for g in games.values() if g.is_bot and g.capacity_samples)]
            await repo.save(conn, self.owner, active, now, now)
            await self.world.select_offers(conn, games, tick)
        status, data = call(self.client, f"/{self.game}/operations")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["offers"])
        self.assertTrue(all(set(offer) == {"id", "name", "market", "bot"} for offer in data["offers"]))
        values = OperationParameters(offer_id=data["offers"][0]["id"], intensity="medium", duration_minutes=40)
        quote = await self.world.quote(self.owner, game_id, values)
        request = OperationPurchase(**values.model_dump(), window=quote.window, request_id=uuid4(),
                                    expected_price=quote.price, expected_start=quote.starts_at)
        first = await self.world.purchase(self.owner, game_id, request)
        second = await self.world.purchase(self.owner, game_id, request)
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.status, "scheduled")
        self.assertEqual(len((await self.world.operations(self.owner, game_id)).outgoing), 1)
        self.assertAlmostEqual(call(self.client, f"/{self.game}")[1]["balance"], active.balance - quote.price)
        with self.assertRaises(RuleError):
            await self.world.purchase(self.owner, game_id, request.model_copy(update={"duration_minutes": 20}))
