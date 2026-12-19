"""Calendar regressors for monthly series (design section 7.2). All are known in advance for future months.

Columns: days_in_month, weekend_days (Saturdays + Sundays), easter (1 if Western Easter Sunday is in the month).
"""
from __future__ import annotations

import calendar as _cal
from collections.abc import Sequence
from datetime import date

import numpy as np

FEATURE_NAMES = ("days_in_month", "weekend_days", "easter")


def easter_sunday(year: int) -> date:
    """Western (Gregorian) Easter Sunday by the anonymous Gregorian algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = (h + ell - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _weekend_days(year: int, month: int) -> int:
    first_weekday, n_days = _cal.monthrange(year, month)  # Monday = 0
    return sum(1 for d in range(n_days) if (first_weekday + d) % 7 >= 5)


def calendar_features(months: Sequence[date]) -> np.ndarray:
    """Shape (n, 3) float array in FEATURE_NAMES order; only year and month of each date are used."""
    out = np.zeros((len(months), len(FEATURE_NAMES)), dtype=float)
    for row, m in enumerate(months):
        out[row, 0] = _cal.monthrange(m.year, m.month)[1]
        out[row, 1] = _weekend_days(m.year, m.month)
        out[row, 2] = 1.0 if easter_sunday(m.year).month == m.month else 0.0
    return out
