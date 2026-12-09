from asyncio import sleep, to_thread
from collections import defaultdict
from datetime import UTC, datetime
from logging import getLogger
from statistics import median
from uuid import NAMESPACE_URL, UUID, uuid5

from src.api.game_schemas import (
    OperationOffer, OperationParameters, OperationPurchase, OperationQuote,
    OperationsView, OutgoingOperation,
)
from src.repositories.games import SaveNotFound
from src.repositories.world import WorldRepository
from src.simulation.catalog import REGIONS
from src.simulation.demand import GAME_EPOCH, acquire
from src.simulation.engine import evaluate
from src.simulation.models import Game, MarketLeader, OneTimeCosts
from src.simulation.progression import add_event, advance, history_point, new_game
from src.simulation.realtime import (
    INCOMING_COOLDOWN, MARKETS, PAIR_COOLDOWN, PROTECTION_TICKS, WINDOW_TICKS,
    distribute, quote_operation, tick_time, world_tick,
)
from src.simulation.topology import RuleError

log = getLogger(__name__)
CompanyKey = tuple[str, UUID]
BOT_NAMES = ("Cedar Relay", "Orbit Chat", "Pine Link", "Velvet Chat", "Wave Relay", "Harbor Chat")
BOT_MARKETS = ("eu", "us", "ca", "br", "jp", "gb")


def initialize_market(game: Game, market: str, *, tick: int | None = None) -> None:
    if market not in MARKETS:
        raise RuleError("Choose an available starting market.")
    game.start_market = market
    game.market_audience = {market: game.audience}
    if tick is not None:
        game.mode = "online"
        game.speed = 1
        game.world_tick = game.joined_world_tick = tick
        game.start_minute = int((tick_time(tick) - GAME_EPOCH).total_seconds() // 60)
    game.history = [history_point(game, evaluate(game).snapshot)]


def totals(games: dict[CompanyKey, Game]) -> dict[str, float]:
    result = dict.fromkeys(MARKETS, 0.0)
    for game in games.values():
        for market, population in game.market_audience.items():
            result[market] += population
    return result


def benchmark(game: Game) -> float:
    fixed = new_game(game.id, game.name, 0, game.scenario)
    initialize_market(fixed, "eu")
    low, high = 0.0, 32.0
    sample = evaluate(fixed, game.production).snapshot.metrics.rps
    for _ in range(10):
        scale = (low + high) / 2
        if evaluate(fixed, game.production, load_scale=scale).snapshot.metrics.availability >= .99:
            low = scale
        else:
            high = scale
    return sample * low


def comparable(a: Game, b: Game) -> bool:
    if not a.capacity_samples or not b.capacity_samples or a.scenario != b.scenario:
        return False
    capacity = median(a.capacity_samples)
    return capacity > 0 and .67 <= median(b.capacity_samples) / capacity <= 1.5


def eligible(game: Game, tick: int) -> bool:
    return game.is_bot or tick >= game.joined_world_tick + PROTECTION_TICKS


def advance_world(
    games: dict[CompanyKey, Game], tick: int, attacks: dict[CompanyKey, int],
    holds: dict[str, float] | None = None,
) -> dict[str, float]:
    holds = holds or {}
    before = totals(games)
    claims: dict[str, dict[str, int]] = defaultdict(dict)
    recipients = {}
    for key, game in games.items():
        game.world_tick = tick
        game.synthetic_rps = attacks.get(key, 0)
        recipient = f"{key[1]}:{key[0]}"
        recipients[recipient] = game

        def claim(market: str, amount: float) -> None:
            value = amount + game.acquisition_credit.get(market, 0)
            whole = int(value)
            game.acquisition_credit[market] = value - whole
            requests = claims[market]
            requests[recipient] = requests.get(recipient, 0) + whole

        advance(game, 1, claim=claim)
        ongoing = next((e for e in reversed(game.incidents) if e.kind == "ddos" and e.resolution is None), None)
        if ongoing and not game.synthetic_rps:
            ongoing.end = game.tick
            ongoing.resolution = "Unusual traffic subsided."
        if game.synthetic_rps and ongoing is None:
            snapshot = evaluate(game).snapshot
            monitored = {
                node for monitor in snapshot.monitors.values() for node in monitor.covered
            }
            if any(metric.observed_synthetic_rps for name, metric in snapshot.components.items() if name in monitored):
                add_event(game, "ddos", "Suspected DDoS attack", "Monitoring detected unusual inbound traffic.", "warning", 1)
        if not game.capacity_samples or tick % 6 == 0:
            game.capacity_samples = [*game.capacity_samples[-23:], benchmark(game)]

    occupied = totals(games)
    departures = {market: max(0, before[market] - occupied[market]) for market in before}
    for market, requests in claims.items():
        size = REGIONS[market]["potential"]
        existing_bot_audience = sum(
            game.market_audience.get(market, 0) for game in games.values() if game.is_bot
        )
        bots = {key: count for key, count in requests.items() if recipients[key].is_bot}
        requests.update(distribute(max(0, int(size * .15 - existing_bot_audience)), bots))
        free = max(0, int(size - occupied[market] - holds.get(market, 0) - departures[market] - 8_400))
        for recipient, audience in distribute(free, requests).items():
            if audience:
                acquire(recipients[recipient], market, audience)
                occupied[market] += audience
    leaders = {}
    for market in MARKETS:
        competitors = sorted(
            [game for game in games.values() if not game.is_bot and game.market_audience.get(market, 0) >= 1],
            key=lambda game: (-game.market_audience[market], game.name, str(game.id)),
        )
        if len(competitors) >= 3:
            leaders[market] = [
                MarketLeader(name=game.name, share=round(game.market_audience[market] / REGIONS[market]["potential"], 4))
                for game in competitors[:5]
            ]
    for game in games.values():
        game.market_leaders = leaders
        game.market_totals = occupied.copy()
        game.market_unavailable = {key: holds.get(key, 0) + departures[key] for key in departures}
    return departures


def outgoing_view(row, tick: int) -> OutgoingOperation:
    return OutgoingOperation(
        id=row["id"], name=row["target_name"],
        starts_at=tick_time(row["start_tick"]), ends_at=tick_time(row["end_tick"]), price=row["price"],
        status="refunded" if row["refunded"] else "completed" if tick >= row["end_tick"]
        else "active" if tick >= row["start_tick"] else "scheduled",
    )


class WorldService:
    def __init__(self, repository: WorldRepository):
        self.repository = repository

    async def run(self):
        while True:
            try:
                advanced = await self.step()
            except Exception:
                log.exception("Could not advance the realtime world")
                advanced = False
            await sleep(.1 if advanced else 2)

    async def create(self, owner: str, game: Game, market: str):
        if not owner.startswith("account:"):
            raise RuleError("Sign in and confirm your email to start a realtime company.", code="account_required")
        if market not in MARKETS:
            raise RuleError("Choose an available starting market.")
        async with self.repository.transaction() as connection:
            now = datetime.now(UTC)
            tick = await self.repository.cursor(connection, world_tick(now) - 1)
            existing = {(r["owner"], r["id"]): self.repository.restore(r) for r in await self.repository.online_games(connection)}
            if (owner, game.id) in existing:
                return
            if any(key[0] == owner for key in existing):
                raise RuleError("You already have a company in the shared world.", code="online_company_exists")
            reserved = await self.repository.market_holds(connection, tick)
            if totals(existing)[market] + reserved.get(market, 0) + game.audience > REGIONS[market]["potential"]:
                raise RuleError("This starting market is full. Choose another market.", code="market_full")
            initialize_market(game, market, tick=tick)
            await self.repository.create_online(connection, owner, game, now)

    async def step(self) -> bool:
        now = datetime.now(UTC)
        desired = world_tick(now)
        async with self.repository.transaction() as connection:
            cursor = await self.repository.cursor(connection, desired - 1)
            if cursor >= desired:
                return False
            tick = cursor + 1
            records = await self.repository.online_games(connection)
            games = {(record["owner"], record["id"]): self.repository.restore(record) for record in records}
            if not any(game.is_bot for game in games.values()):
                for i, (name, market) in enumerate(zip(BOT_NAMES, BOT_MARKETS)):
                    bot_id = uuid5(NAMESPACE_URL, "service-unavailable/world-bot/" + name)
                    owner = f"bot:{i}"
                    bot = new_game(bot_id, name, i, "messenger")
                    bot.audience = 4000
                    bot.is_bot = True
                    initialize_market(bot, market, tick=cursor)
                    bot.released.append("advertising")
                    await self.repository.create_online(connection, owner, bot, now)
                    games[owner, bot.id] = bot

            attacks = defaultdict(int)
            for row in await self.repository.active_operations(connection, tick):
                target = (row["target_owner"], row["target_id"])
                attacker = games.get((row["owner"], row["game_id"]))
                if attacker and target not in games and tick <= row["start_tick"]:
                    refunded = await self.repository.refund(connection, row["id"])
                    if refunded is not None:
                        attacker.balance += refunded
                        attacker.operation_refunds += refunded
                elif attacker and target in games and row["start_tick"] <= tick < row["end_tick"]:
                    attacks[target] += row["synthetic_rps"]
            holds = await self.repository.market_holds(connection, tick)
            departures = await to_thread(advance_world, games, tick, attacks, holds)
            await self.repository.hold_departures(connection, tick + 144, departures)
            for (owner, _), game in games.items():
                await self.repository.save(connection, owner, game, tick_time(tick), now)
            if tick % WINDOW_TICKS == 0 or not records:
                await self.select_offers(connection, games, tick)
                await self.repository.prune(connection, tick, tick // WINDOW_TICKS)
            await self.repository.update_cursor(connection, tick)
            return True

    async def select_offers(self, connection, games, tick: int):
        window = tick // WINDOW_TICKS
        rows = []
        for (owner, game_id), game in games.items():
            if game.is_bot or not eligible(game, tick) or not game.capacity_samples:
                continue
            capacity = median(game.capacity_samples)
            candidates = sorted(
                (
                    (target.is_bot, abs(median(target.capacity_samples) / capacity - 1),
                     str(uuid5(game_id, str(target_id) + str(window))), target_owner, target)
                    for (target_owner, target_id), target in games.items()
                    if target_owner != owner and eligible(target, tick) and comparable(game, target)
                ),
                key=lambda item: item[:3],
            )
            matched = 0
            for bot, _, rank, target_owner, target in candidates:
                if await self.repository.unavailable(
                    connection, owner, game_id, target_owner, target.id, tick,
                    INCOMING_COOLDOWN, PAIR_COOLDOWN,
                ):
                    continue
                rows.append((UUID(rank), owner, game_id, window, target_owner, target.id, target.name, target.start_market, bot))
                matched += 1
                if matched == 5:
                    break
        if rows:
            await self.repository.put_offers(connection, rows)

    async def context(self, connection, owner: str, game_id: UUID):
        row = await self.repository.online_game(connection, owner, game_id)
        if not row:
            raise SaveNotFound
        return self.repository.restore(row)

    async def operations(self, owner: str, game_id: UUID) -> OperationsView:
        async with self.repository.transaction() as connection:
            game = await self.context(connection, owner, game_id)
            tick = game.world_tick
            window = tick // WINDOW_TICKS
            offers = await self.repository.offers(connection, owner, game_id, window)
            return OperationsView(
                window=window,
                refresh_at=tick_time((window + 1) * WINDOW_TICKS),
                protected_until=tick_time(game.joined_world_tick + PROTECTION_TICKS),
                available=eligible(game, tick) and not await self.repository.used(connection, owner, game_id, window),
                offers=[OperationOffer(id=o["id"], name=o["target_name"], market=o["market"], bot=o["bot"]) for o in offers],
                outgoing=[outgoing_view(r, tick) for r in await self.repository.outgoing(connection, owner, game_id)],
            )

    async def _quote(self, connection, owner, game, parameters: OperationParameters):
        tick = game.world_tick
        if tick < world_tick(datetime.now(UTC)):
            raise RuleError("The world is catching up. Try again shortly.", code="world_catching_up")
        window = tick // WINDOW_TICKS
        if not eligible(game, tick) or not game.capacity_samples:
            raise RuleError("Your company is under startup protection.")
        if await self.repository.used(connection, owner, game.id, window):
            raise RuleError("You have already scheduled an operation for this window.", code="quota_exhausted")
        offer = await self.repository.offer(connection, owner, game.id, window, parameters.offer_id)
        if not offer:
            raise RuleError("This offer has expired.", code="offer_expired")
        target = await self.repository.online_game(connection, offer["target_owner"], offer["target_id"])
        if not target or await self.repository.unavailable(
            connection, owner, game.id, offer["target_owner"], offer["target_id"], tick,
            INCOMING_COOLDOWN, PAIR_COOLDOWN,
        ):
            raise RuleError("This company is unavailable.", code="target_unavailable")
        rps, price = quote_operation(median(game.capacity_samples), parameters.intensity, parameters.duration_minutes)
        start = tick + 1
        end = start + parameters.duration_minutes // 10
        return offer, OperationQuote(
            window=window, price=price, synthetic_rps=rps, starts_at=tick_time(start), ends_at=tick_time(end),
        ), start, end

    async def quote(self, owner: str, game_id: UUID, parameters: OperationParameters) -> OperationQuote:
        async with self.repository.transaction() as connection:
            game = await self.context(connection, owner, game_id)
            _, quote, _, _ = await self._quote(connection, owner, game, parameters)
            return quote

    async def purchase(self, owner: str, game_id: UUID, request: OperationPurchase) -> OutgoingOperation:
        async with self.repository.transaction() as connection:
            game = await self.context(connection, owner, game_id)
            fingerprint = request.model_dump_json(exclude={"request_id"})
            prior = await self.repository.operation_by_request(connection, owner, game_id, request.request_id)
            if prior:
                if fingerprint != prior["fingerprint"]:
                    raise RuleError("This request ID was already used for a different action.", code="request_id_conflict")
                return outgoing_view(prior, game.world_tick)
            if request.window != game.world_tick // WINDOW_TICKS:
                raise RuleError("This offer has expired.", code="offer_expired")
            offer, quote, start, end = await self._quote(connection, owner, game, request)
            if request.expected_price != quote.price or request.expected_start != quote.starts_at:
                raise RuleError("The quote changed. Review the updated price and schedule.", code="offer_expired")
            if game.balance < quote.price:
                raise RuleError("Not enough cash for this operation.", code="insufficient_funds")
            game.balance -= quote.price
            game.operation_spend += quote.price
            game.recent_purchases.setdefault(game.tick, OneTimeCosts()).operations += quote.price
            operation = await self.repository.insert_operation(connection, (
                uuid5(game.id, str(request.request_id)), owner, game.id, request.request_id, fingerprint,
                quote.window, offer["target_owner"], offer["target_id"], offer["target_name"], start, end,
                quote.synthetic_rps, quote.price,
            ))
            await self.repository.save(connection, owner, game, tick_time(game.world_tick), datetime.now(UTC))
            return outgoing_view(operation, game.world_tick)
