"""Time-varying arrival rates and non-homogeneous Poisson sampling."""

import random

from backend.sim.config import MINUTES_PER_DAY, SimConfig

# Relative ED arrival intensity by hour of day: peaks 10:00-13:00 and 18:00-21:00.
ED_HOURLY = (
    0.45, 0.38, 0.32, 0.30, 0.30, 0.35, 0.50, 0.70, 0.95, 1.20, 1.60, 1.75,
    1.70, 1.35, 1.10, 1.00, 1.00, 1.10, 1.55, 1.70, 1.60, 1.25, 0.90, 0.65,
)
_ED_SUM = sum(ED_HOURLY)

# OPD registration runs 08:00-13:30 with the queue building through mid-morning.
OPD_HOURLY = {8: 1.00, 9: 1.55, 10: 1.65, 11: 1.30, 12: 0.85, 13: 0.60}
OPD_CLOSE_MINUTE = 13 * 60 + 30
_OPD_EFFECTIVE_HOURS = sum(OPD_HOURLY.values()) - OPD_HOURLY[13] / 2

# Day-of-week factors (Monday=0). Monday rush after the weekend.
DOW_OPD = (1.12, 1.03, 1.0, 0.98, 1.0, 0.96, 0.95)
DOW_ED = (1.05, 1.0, 1.0, 1.0, 1.0, 1.02, 1.04)


class ArrivalModel:
    """Arrival intensities (patients per minute) as functions of sim time."""

    def __init__(self, config: SimConfig) -> None:
        self.config = config
        self.start_dow = config.start_date.weekday()

    def surge_level(self, t: float) -> float:
        """0 before the dengue surge, ramping linearly to 1 over two days."""
        if not self.config.dengue_surge:
            return 0.0
        start = self.config.surge_start_day * MINUTES_PER_DAY
        return min(1.0, max(0.0, (t - start) / (2 * MINUTES_PER_DAY)))

    def _dow(self, t: float) -> int:
        return (self.start_dow + int(t // MINUTES_PER_DAY)) % 7

    def ed_rate(self, t: float) -> float:
        hour = int((t % MINUTES_PER_DAY) // 60)
        base = self.config.ed_daily_mean * ED_HOURLY[hour] / _ED_SUM / 60.0
        surge = 1 + (self.config.surge_ed_multiplier - 1) * self.surge_level(t)
        return base * surge * DOW_ED[self._dow(t)]

    def ed_rate_max(self) -> float:
        return (
            self.config.ed_daily_mean * max(ED_HOURLY) / _ED_SUM / 60.0
            * max(1.0, self.config.surge_ed_multiplier) * max(DOW_ED)
        )

    def dengue_share(self, t: float) -> float:
        """Probability an ED arrival at t is part of the surge's febrile excess."""
        extra = (self.config.surge_ed_multiplier - 1) * self.surge_level(t)
        return extra / (1 + extra)

    def opd_rate(self, t: float) -> float:
        minute_of_day = t % MINUTES_PER_DAY
        if minute_of_day >= OPD_CLOSE_MINUTE:
            return 0.0
        weight = OPD_HOURLY.get(int(minute_of_day // 60), 0.0)
        if not weight:
            return 0.0
        per_hour = self.config.opd_daily_mean / _OPD_EFFECTIVE_HOURS
        surge = 1 + (self.config.surge_opd_multiplier - 1) * self.surge_level(t)
        return per_hour * weight / 60.0 * surge * DOW_OPD[self._dow(t)]

    def opd_rate_max(self) -> float:
        per_hour = self.config.opd_daily_mean / _OPD_EFFECTIVE_HOURS
        return (
            per_hour * max(OPD_HOURLY.values()) / 60.0
            * max(1.0, self.config.surge_opd_multiplier) * max(DOW_OPD)
        )


def next_arrival(rng: random.Random, t: float, rate, rate_max: float) -> float:
    """Sample the next event time of a non-homogeneous Poisson process (thinning)."""
    while True:
        t += rng.expovariate(rate_max)
        if rng.random() * rate_max <= rate(t):
            return t
