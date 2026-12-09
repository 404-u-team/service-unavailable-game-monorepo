import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from src.services.games import access_clock, edit_draft, view
from src.services.save_files import export_file, parse_save_file
from src.services.world import advance_world, initialize_market
from src.simulation.catalog import REGIONS
from src.simulation.engine import evaluate
from src.simulation.models import Edge, Node, Position
from src.simulation.progression import new_game
from src.simulation.realtime import distribute, filter_rates, world_tick
from src.simulation.topology import RuleError, install_cost, topology_cost


def company(market="ca", *, online=True):
    now = world_tick(datetime.now(UTC))
    game = new_game(uuid4(), "Test service", 42, "messenger")
    initialize_market(game, market, tick=now if online else None)
    return game


class RealtimeSimulationTests(unittest.TestCase):
    def test_market_allocation_is_bounded_and_deterministic(self):
        claims = {"a": 12000, "b": 9000, "c": 3000}
        self.assertEqual(distribute(19600, claims), {"a": 9800, "b": 7350, "c": 2450})
        first, second = company(), company()
        for game in (first, second):
            game.audience = 20_000
            game.market_audience["ca"] = game.audience
            game.capacity_samples = [110]
        games = {("account:one", first.id): first, ("account:two", second.id): second}
        for _ in range(4):
            advance_world(games, first.world_tick + 1, {})
            self.assertLessEqual(sum(g.market_audience["ca"] for g in games.values()), REGIONS["ca"]["potential"])
        self.assertEqual(sum(g.market_audience["ca"] for g in games.values()), first.market_totals["ca"])

    def test_filter_has_finite_capacity_and_explicit_cost(self):
        legitimate, residual = filter_rates(600, 300, "Basic")
        self.assertAlmostEqual(legitimate, 599.2)
        self.assertAlmostEqual(residual, 236)
        game = company()
        candidate = game.production.model_copy(deep=True)
        candidate.nodes.append(Node(id="shield", name="Ingress filter", kind="filter", position=Position(x=10, y=10)))
        candidate.edges = [e for e in candidate.edges if e.source != "traffic"] + [
            Edge(source="traffic", target="shield"), Edge(source="shield", target="edge")
        ]
        self.assertEqual(install_cost(game.production, candidate), 90)
        self.assertAlmostEqual(topology_cost(candidate) - topology_cost(game.production), 9)
        game.synthetic_rps = 300
        before, after = evaluate(game), evaluate(game, candidate)
        self.assertEqual(before.snapshot.metrics.rps, after.snapshot.metrics.rps)
        self.assertGreater(after.snapshot.metrics.availability, before.snapshot.metrics.availability)

    def test_ddos_is_observed_only_with_ingress_monitoring(self):
        protected, other = company(), company()
        for game in (protected, other):
            game.capacity_samples = [120]
        protected.production.nodes.append(Node(id="observers", name="Observers", kind="monitor", position=Position(x=1, y=1)))
        protected.production.edges.append(Edge(source="traffic", target="observers"))
        key, other_key = ("account:one", protected.id), ("account:two", other.id)
        games = {key: protected, other_key: other}
        stamp = protected.world_tick + 1
        advance_world(games, stamp, {})
        self.assertFalse([e for e in protected.incidents if e.kind == "ddos"])
        advance_world(games, stamp + 1, {key: 400, other_key: 400})
        active = next(e for e in view(protected, datetime.now(UTC)).incidents if e.title == "Suspected DDoS attack")
        self.assertTrue(active.active)
        self.assertEqual(active.end, active.start)
        self.assertFalse([e for e in other.incidents if e.kind == "ddos"])
        advance_world(games, stamp + 2, {})
        self.assertTrue(next(e for e in protected.incidents if e.kind == "ddos").resolution)

    def test_solo_retains_local_clock_and_portability(self):
        now = datetime.now(UTC)
        game = company(online=False)
        game.speed = 1
        _, ticks, paused = access_clock(game, {"clock_at": now - timedelta(minutes=3), "last_seen": now - timedelta(minutes=2)}, now)
        self.assertTrue(paused)
        self.assertGreater(ticks, 0)
        self.assertEqual(game.speed, 0)
        _, save = export_file(game)
        restored = parse_save_file(save.model_dump_json().encode()).game
        self.assertEqual(restored.market_audience, game.market_audience)
        self.assertEqual(restored.mode, "solo")
        with self.assertRaises(RuleError):
            export_file(company())

    def test_placement_affects_route_without_moving_diagram(self):
        game = company(online=False)
        game.launched_markets.add("us")
        game.market_audience["us"] = game.audience
        game.audience *= 2
        alternate = game.production.model_copy(deep=True)
        for node in alternate.nodes:
            if node.kind in {"balancer", "api"}:
                node.site_id = "us"
        game.draft = game.production.model_copy(deep=True)
        edit_draft(game, 0, alternate)
        self.assertFalse(game.diagram.positions)
        self.assertGreater(evaluate(game, game.draft).interregional_rps, 0)
        self.assertEqual(evaluate(game, game.production).interregional_rps, 0)
