from datetime import UTC, datetime
from math import floor

WORLD_PERIOD = 600
WINDOW_TICKS = 30
PROTECTION_TICKS = 432
INCOMING_COOLDOWN = 144
PAIR_COOLDOWN = 1008

# Capacity here is a game balance parameter, separate from regional population.
MARKETS = {
    "eu": ("EU and partners", "europe", "Europe/Paris", 520, {"English": .3, "French": .2, "German": .2, "Spanish": .16, "Ukrainian": .14}, 24),
    "us": ("United States", "north_america", "America/New_York", 340, {"English": .82, "Spanish": .18}, 36),
    "ca": ("Canada", "north_america", "America/Toronto", 41, {"English": .77, "French": .23}, 24),
    "gb": ("United Kingdom", "europe", "Europe/London", 70, {"English": 1}, 16),
    "ru_by": ("Russia and Belarus", "europe", "Europe/Moscow", 155, {"Russian": .92, "Belarusian": .08}, 30),
    "cn": ("China", "east_asia", "Asia/Shanghai", 1410, {"Chinese": .95, "English": .05}, 72),
    "jp": ("Japan", "east_asia", "Asia/Tokyo", 124, {"Japanese": .95, "English": .05}, 48),
    "kr": ("South Korea", "east_asia", "Asia/Seoul", 52, {"Korean": .94, "English": .06}, 36),
    "sea": ("Southeast Asia", "south_southeast_asia", "Asia/Jakarta", 695, {"Indonesian": .38, "Vietnamese": .22, "Thai": .16, "Filipino": .13, "English": .11}, 32),
    "south_asia": ("South Asia", "south_southeast_asia", "Asia/Kolkata", 1940, {"Hindi": .32, "Bengali": .26, "Urdu": .18, "Nepali": .07, "English": .17}, 48),
    "aus_pacific": ("Australia and Oceania", "oceania", "Australia/Sydney", 46, {"English": .87, "Chinese": .08, "Indonesian": .05}, 16),
    "middle_east": ("Middle East", "mena", "Asia/Riyadh", 290, {"Arabic": .55, "Turkish": .21, "Persian": .17, "English": .07}, 36),
    "north_africa": ("North Africa", "mena", "Africa/Cairo", 270, {"Arabic": .7, "French": .24, "English": .06}, 24),
    "west_africa": ("West Africa", "sub_saharan_africa", "Africa/Lagos", 450, {"English": .53, "French": .47}, 24),
    "east_africa": ("East Africa", "sub_saharan_africa", "Africa/Nairobi", 415, {"Swahili": .47, "English": .33, "Arabic": .2}, 24),
    "central_southern_africa": ("Central and Southern Africa", "sub_saharan_africa", "Africa/Johannesburg", 290, {"French": .36, "Portuguese": .28, "English": .36}, 30),
    "latam": ("Latin America", "south_america", "America/Mexico_City", 455, {"Spanish": .9, "English": .1}, 30),
    "br": ("Brazil", "south_america", "America/Sao_Paulo", 213, {"Portuguese": .94, "English": .06}, 36),
    "central_asia_caucasus": ("Central Asia and Caucasus", "europe", "Asia/Tashkent", 105, {"Russian": .35, "Uzbek": .27, "Kazakh": .19, "Turkish": .12, "English": .07}, 24),
}
REQUIRED_LANGUAGES = {"cn": "Chinese", "jp": "Japanese"}
FILTER_PROFILES = {
    "Basic": (240, .80, .005, 90, 9),
    "Balanced": (480, .90, .0025, 180, 18),
    "Large": (960, .95, .0015, 360, 36),
}
OPERATION_PROFILES = {"low": (.2, 1.2), "medium": (.375, 2.4), "high": (.6, 4.0)}


def world_tick(now: datetime) -> int:
    return int(now.timestamp()) // WORLD_PERIOD


def tick_time(tick: int) -> datetime:
    return datetime.fromtimestamp(tick * WORLD_PERIOD, UTC)


def market_event(tick: int) -> tuple[str, int, int]:
    # Rollover is UTC Sunday 00:00, from the Unix epoch's Sunday offset.
    week = 7 * 144
    cycle = (tick - 3 * 144) // week
    start = cycle * week + 3 * 144 + 5 * 144
    if tick >= start + 72:
        start += week
        cycle += 1
    return tuple(MARKETS)[cycle % len(MARKETS)], start, start + 72


def distribute(free: int, claims: dict[str, int]) -> dict[str, int]:
    """Largest remainders with stable tie-breaking and capped claims."""
    total = sum(claims.values())
    if free >= total:
        return claims.copy()
    if free <= 0 or not total:
        return dict.fromkeys(claims, 0)
    shares = {key: divmod(free * count, total) for key, count in claims.items()}
    allocated = {key: integer for key, (integer, _) in shares.items()}
    missing = free - sum(allocated.values())
    for key in sorted(shares, key=lambda k: (-shares[k][1], k))[:missing]:
        allocated[key] += 1
    return allocated


def filter_rates(legitimate: float, synthetic: float, profile: str) -> tuple[float, float]:
    capacity, effectiveness, false_positive, *_ = FILTER_PROFILES[profile]
    inspected = min(1, capacity / max(1e-9, legitimate + synthetic))
    return legitimate * (1 - inspected * false_positive), synthetic * (1 - inspected * effectiveness)


def quote_operation(capacity: float, intensity: str, duration: int) -> tuple[int, float]:
    fraction, price_per_minute = OPERATION_PROFILES[intensity]
    # Only the purchaser's tier sets the quote.
    tier = max(100, (floor(capacity / 100) + 1) * 100)
    return round(tier * fraction), round(24 + price_per_minute * duration * max(.5, tier / 800), 2)
