"""v406 - Huawei's late uploads at the monthly close (Tomasz, 1 Dec 2026: SAG's November had to be closed by
hand at the portal month 57,178.67 kWh). PURE.

The close at 06:10 on the 1st reads the nightly counter snapshots, and the last one of the month is taken at
23:50 on its last day. Huawei uploads late: SAG's 30 Nov grew by 22.95 kWh after that snapshot, and its 7 Nov
arrived after the 7 Nov snapshot. So the month counter, the lifetime register and the daily table all
stopped short of the portal month and SAG needed a manual close in October and November.

At the close the Huawei plants are re-read from the vendor:
* the month = Σ of the vendor's own day history (getKpiStationDay; it is the portal month, checked against
  Tomasz's 57,178.67), taken only when every day of the month is there;
* the lifetime register at the month end = today's lifetime total minus this month so far
  (getStationRealKpi), taken only while the close runs in the month right after;
* days in the daily table below the vendor's day by MIN_RAISE_KWH or more are raised to it (raise-only,
  never to a day the plant cannot have made).
Nothing is ever lowered, and the two refreshed figures still have to agree with each other (the engine's
CHECK4) for the month to auto-close - a refreshed month without a matching lifetime register stays REVIEW.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class Refresh:
    monthly: Optional[float]          # the month to use (the snapshot's when nothing better)
    life_end: Optional[float]         # the lifetime register at the month end to use
    raises: List[Tuple[str, float, Optional[float]]]   # (day, vendor kWh, stored kWh or None)
    note: str


def month_after(first: dt.date, today: dt.date) -> bool:
    """True when ``today`` falls in the month right after the month starting ``first``."""
    nxt = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return (today.year, today.month) == (nxt.year, nxt.month)


def refresh(days_in_month: int, history: Dict[str, Optional[float]], stored: Dict[str, Optional[float]],
            snap_monthly: Optional[float], snap_life_end: Optional[float],
            live_total: Optional[float], live_month_so_far: Optional[float],
            min_raise_kwh: float, implausible) -> Refresh:
    """``history``/``stored``: {day ISO: kWh} for the vendor's day history and our daily table;
    ``implausible(kwh) -> bool`` is the v403 cap for this plant."""
    notes: List[str] = []
    monthly, life_end = snap_monthly, snap_life_end

    full = len(history) >= days_in_month and all(v is not None for v in history.values())
    if full:
        hist_sum = round(sum(history.values()), 3)
        if snap_monthly is None or hist_sum > snap_monthly:
            monthly = hist_sum
            notes.append(f"month from the vendor's day history at the close {hist_sum:,.2f} kWh"
                         + ("" if snap_monthly is None else f" (last nightly snapshot {snap_monthly:,.2f})"))
    else:
        notes.append(f"vendor day history has {sum(v is not None for v in history.values())}/{days_in_month} days"
                     " - month counter from the nightly snapshot")

    if live_total is not None and live_month_so_far is not None:
        le = round(live_total - live_month_so_far, 3)
        if snap_life_end is None or le > snap_life_end:
            life_end = le
            notes.append(f"lifetime register at the month end {le:,.2f} kWh from the vendor at the close"
                         + ("" if snap_life_end is None else f" (last nightly snapshot {snap_life_end:,.2f})"))

    raises = []
    for d in sorted(history):
        v, k = history[d], stored.get(d)
        if v is None or implausible(v):
            continue
        if k is None or v - k >= min_raise_kwh - 1e-6:          # float margin, as backfill.raise_due
            raises.append((d, v, k))
    if raises:
        notes.append(f"{len(raises)} day(s) raised to the vendor's day")
    return Refresh(monthly, life_end, raises, "; ".join(notes))
