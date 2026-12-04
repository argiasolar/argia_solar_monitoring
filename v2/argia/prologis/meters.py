"""v414 - energy per meter (manual module 12), DEMO until Prologis's meters are connected (Tomasz, 4 Dec 2026:
"if we are missing live portal functionality added it").

For rooftops where Prologis needs the energy per meter (per building, per tenant or per interconnection point), the
platform reports the energy at each meter and reconciles the meters with the rooftop's inverters every month.

* The mapping is set once at onboarding: registry site ``"meters": [{"id", "name", "kind", "share"}]`` (``share`` =
  the part of the rooftop's inverters behind that meter, the shares add up to 1). Without a mapping a rooftop has one
  meter at the interconnection point.
* Until the meters' data connection exists the readings are SAMPLE: the inverters' (sample) daily energy times the
  share, less a small, steady AC loss (cables and transformer, 0.6 to 1.4 %), so the reconciliation shows what it
  checks. The page says DEMO.
* Reconciliation: sum of the meters against the inverters; within ``TOLERANCE`` = ok, else check. The sample has a
  meter data gap (two days without a reading) on about one rooftop in twenty per month, so the page shows what a
  check looks like.

Pure functions; no I/O.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

TOLERANCE = 0.03                      # meters vs inverters, monthly
KINDS = {"interconnection": ("Interconnection point (bidirectional)", "Punto de interconexión (bidireccional)"),
         "building": ("Building", "Edificio"), "tenant": ("Tenant sub-meter", "Submedidor de inquilino")}


@dataclass(frozen=True)
class Meter:
    id: str
    name: str
    kind: str
    share: float


def meters_of(site) -> List[Meter]:
    """The site's meters from the registry mapping, or one meter at the interconnection point."""
    rows = getattr(site, "meters", None) or ()
    out = []
    for i, r in enumerate(rows, 1):
        out.append(Meter(str(r.get("id") or f"M{i}"), str(r.get("name") or f"Meter {i}"),
                         r.get("kind") if r.get("kind") in KINDS else "building", float(r.get("share") or 0)))
    if not out:
        return [Meter("M1", "CFE", "interconnection", 1.0)]
    tot = sum(m.share for m in out)
    if tot <= 0:
        return [Meter(m.id, m.name, m.kind, 1.0 / len(out)) for m in out]
    return [Meter(m.id, m.name, m.kind, m.share / tot) for m in out]


def _loss(code: str, meter_id: str) -> float:
    """A steady AC loss per meter, 0.6 to 1.4 %, the same every day (sample)."""
    h = int(hashlib.sha256(f"{code}|{meter_id}".encode()).hexdigest()[:6], 16)
    return 0.006 + (h % 800) / 100000.0


def _wobble(code: str, meter_id: str, day: dt.date) -> float:
    """+-0.4 % day to day (sample reading noise)."""
    h = int(hashlib.sha256(f"{code}|{meter_id}|{day}".encode()).hexdigest()[:6], 16)
    return ((h % 801) - 400) / 100000.0


GAP_EVERY = 20                        # sample: about one rooftop in twenty has a meter data gap in a month


def gap_days(code: str, meters: Sequence[Meter], ym: str) -> Dict[str, Tuple[int, int]]:
    """{meter id: (first day, second day)} of a two-day data gap in month ``ym`` (SAMPLE), or {}."""
    h = int(hashlib.sha256(f"{code}|{ym}|gap".encode()).hexdigest()[:8], 16)
    if h % GAP_EVERY or not meters:
        return {}
    d = 3 + (h // GAP_EVERY) % 20
    return {meters[(h // 7) % len(meters)].id: (d, d + 1)}


def sample_day(code: str, meters: Sequence[Meter], inverter_kwh: float, day: dt.date) -> Dict[str, Optional[float]]:
    """{meter id: kWh} for one day (SAMPLE); None = no reading that day (data gap)."""
    gaps = gap_days(code, meters, f"{day:%Y-%m}")
    return {m.id: None if day.day in gaps.get(m.id, ()) else
            round(max(0.0, inverter_kwh * m.share * (1 - _loss(code, m.id) + _wobble(code, m.id, day))), 1) for m in meters}


@dataclass
class Reconciliation:
    meters_kwh: float
    inverters_kwh: float
    diff_pct: Optional[float]
    status: str                     # ok | check | no_data


def reconcile(meter_totals: Dict[str, float], inverter_kwh: float, tolerance: float = TOLERANCE) -> Reconciliation:
    """The meters against the inverters over the same days."""
    m = sum(meter_totals.values())
    if inverter_kwh <= 0:
        return Reconciliation(m, inverter_kwh, None, "no_data")
    d = (m - inverter_kwh) / inverter_kwh
    return Reconciliation(m, inverter_kwh, d, "ok" if abs(d) <= tolerance else "check")


def month_days(ym: str, last: dt.date) -> List[dt.date]:
    """The days of month ``ym`` up to ``last`` (inclusive)."""
    y, m = int(ym[:4]), int(ym[5:7])
    d = dt.date(y, m, 1)
    out = []
    while d.month == m and d <= last:
        out.append(d)
        d += dt.timedelta(days=1)
    return out


def table(code: str, meters: Sequence[Meter], days: Sequence[Tuple[dt.date, float]]) -> Tuple[List[Tuple[dt.date, Dict[str, Optional[float]], float]], Dict[str, float], float]:
    """Rows (day, {meter: kWh or None}, inverters kWh), the meter totals (a missing reading counts 0) and the inverter total."""
    rows, tot, inv = [], {m.id: 0.0 for m in meters}, 0.0
    for day, kwh in days:
        r = sample_day(code, meters, kwh, day)
        rows.append((day, r, kwh))
        inv += kwh
        for k, v in r.items():
            tot[k] += v or 0.0
    return rows, {k: round(v, 1) for k, v in tot.items()}, round(inv, 1)
