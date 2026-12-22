"""Which days ride like a weekend: Saturdays, Sundays, and most holidays.

The list comes from the trips, not the calendar. For each holiday from Nov 2025
to Oct 2026, weekday and weekend rates were compared with the rides that
happened at every station and hour. The ones below fit weekend rates better
(Presidents Day was a tie). Veterans Day, Columbus Day and Good Friday looked
like ordinary workdays, so they are left out on purpose.
"""
from __future__ import annotations

from datetime import date, timedelta


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    """The nth given weekday (Monday = 0) of a month."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _observed(d: date) -> date:
    """Fixed-date holidays on a Saturday are taken on Friday, on a Sunday on Monday."""
    return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


def weekend_like_holidays(first_year: int, last_year: int) -> list[date]:
    """Holidays that fall Monday to Friday and should use weekend rates."""
    days: set[date] = set()
    for y in range(first_year, last_year + 1):
        thanksgiving = _nth(y, 11, 3, 4)
        memorial = date(y, 5, 31) - timedelta(days=date(y, 5, 31).weekday())
        days |= {
            _observed(date(y, 1, 1)),
            _nth(y, 1, 0, 3),  # Martin Luther King Jr. Day
            _nth(y, 2, 0, 3),  # Presidents Day
            memorial,
            _observed(date(y, 6, 19)),
            _observed(date(y, 7, 4)),
            _nth(y, 9, 0, 1),  # Labor Day
            thanksgiving,
            thanksgiving + timedelta(days=1),
            date(y, 12, 24),
            _observed(date(y, 12, 25)),
            date(y, 12, 31),
        }
    return sorted(d for d in days if d.weekday() < 5)


def is_weekend_sql(ts: str) -> str:
    """SQL that is true when the New York local time `ts` falls on a weekend-like day."""
    holidays = ", ".join(f"DATE '{d}'" for d in weekend_like_holidays(2020, 2040))
    return f"(dayofweek({ts}) IN (0, 6) OR ({ts})::DATE IN ({holidays}))"
