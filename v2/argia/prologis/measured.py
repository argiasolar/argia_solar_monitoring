"""v427 - from Hark's readings to what the Prologis platform shows.

``derive_day`` turns the stored 5-minute values of one plant and day into one row (energy, sun, availability, weather);
``derive_now`` keeps the plant's state of the moment; ``Measured`` answers the platform's metering questions from
those rows (argia.prologis.metering asks it instead of the simulation once the store has data).

The rules, in plain words:

* Energy: each inverter's own energy counter, last reading of the day less the last of the day before; the increases
  are added up, so a counter that was reset never gives a negative or a giant day. Without a counter: the power over
  time. The plant is the sum of its inverters. (The solar meters are only a check: several read 0 or a part.)
* Sun: the average of the plant's sensors in the module plane (POA), else the horizontal ones (GHI). A day counts
  when the sensors cover 85 % of the daylight. A sensor that does not agree with the plant's horizontal sensor, or
  reads more than a clear sky can give, is marked for checking and its PR is not used.
* Availability from the data: of all inverter readings taken while the sun was above 150 W/m2, the share with the
  inverter producing. No reading is "not known", never "off"; an inverter ordered to stand still (output
  limit under 2 %) is not "off" either.
* An inverter counts as down when it stayed at zero for the last 60 minutes of usable sun.
* Output limit: SolarEdge inverters report it in %. A plant that is held back (zero export, load tracking) makes what
  the building uses, so its PR says nothing about its health: it is marked and left out of the portfolio PR.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import zlib
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from argia.prologis import hark as H
from argia.prologis import metering as M

ZERO_W = 100.0                     # an inverter below this makes nothing
SUN_MIN = 150.0                    # W/m2, the MSA's own threshold
DOWN_SLOTS = 12                    # 60 minutes
STALE_MIN = 60.0
COVER_MIN = 0.85
COMPLETE_MIN = 0.90
LIMITED_DAY = 0.10                 # share of the sunny inverter readings with a limit below 99.5 %
HELD_PCT = 2.0                     # an output limit under this orders the inverter to stand still
LATE_SLOT = 21 * 12                # a counter read after 21:00 is the end of that day


def _ok(v: float) -> bool:
    return v == v


HHMM = tuple(H.slot_hhmm(i) for i in range(H.SLOTS))


def _avg(vals: Sequence[float]) -> Optional[float]:
    v = [x for x in vals if _ok(x)]
    return sum(v) / len(v) if v else None


# ------------------------------------------------------------------ pure pieces
def counter_kwh(prev: Sequence[float], cur: Sequence[float], kw_max: float = 150.0) -> Optional[float]:
    """kWh of one day from a Wh counter (288 slots of last readings each). None without readings."""
    last, at = None, None
    for i in range(H.SLOTS - 1, LATE_SLOT - 1, -1):              # the evening before, only if it was really read
        if _ok(prev[i]):
            last, at = prev[i], i - H.SLOTS
            break
    total, seen = 0.0, False
    for i, v in enumerate(cur):
        if not _ok(v):
            continue
        seen = True
        if last is not None:
            d = (v - last) / 1000.0
            if 0 < d <= kw_max * 1.3 * max(1, i - at) / 12.0 + 1.0:      # not a reset, not more than it can make
                total += d
        last, at = v, i
    return total if seen else None


def power_kwh(cur: Sequence[float]) -> Optional[float]:
    v = [max(0.0, x) for x in cur if _ok(x)]
    return sum(v) / 12.0 / 1000.0 if v else None


def clear_sky(lat: float, lon: float, day: dt.date) -> List[float]:
    """Clear-sky horizontal irradiance per slot (middle of the slot)."""
    t0 = dt.datetime.combine(day, dt.time()) + dt.timedelta(seconds=150)
    return [M.clear_sky_ghi(M.sun_elevation(lat, lon, t0 + dt.timedelta(minutes=5 * i))) for i in range(H.SLOTS)]


def kwh_m2(vals: Sequence[float]) -> float:
    return sum(max(0.0, v) for v in vals if _ok(v)) / 12.0 / 1000.0


def merge_sun(sensors: Sequence[Sequence[float]], clear: Sequence[float], upto: int) -> Optional[List[float]]:
    """The mean of the sensors that cover the daylight so far; None when none does."""
    day = [i for i in range(upto) if clear[i] > 20]
    good = []
    for s in sensors:
        s = [H.NAN if not _ok(v) or v > 1800 or v < -50 else max(0.0, v) for v in s]
        if day and sum(_ok(s[i]) for i in day) >= COVER_MIN * len(day):
            good.append(s)
    if not good:
        return None
    return [(lambda v: H.NAN if v is None else v)(_avg([s[i] for s in good])) for i in range(H.SLOTS)]


def sun_check(poa: Optional[Sequence[float]], ghi: Optional[Sequence[float]], clear: Sequence[float], upto: int) -> str:
    """'' or why the sensors need a look (only judged on a day with real sun)."""
    cs = sum(clear[:upto]) / 12000.0
    if cs < 2.0:
        return ""
    p, g = (kwh_m2(poa[:upto]) if poa else None), (kwh_m2(ghi[:upto]) if ghi else None)
    if g is not None and g > 1.25 * cs:
        return "ghi_high"
    if p is not None and p > 1.9 * cs:
        return "poa_high"
    if p is not None and g is not None and g > 1.0 and not 0.7 <= p / g <= 1.6:
        return "poa_ghi"
    if (p if p is not None else g) is not None and (p if p is not None else g) < 0.02 * cs:
        return "zero"
    return ""


def down_since(power: Sequence[float], sunny: Sequence[bool]) -> bool:
    """True when the last 60 minutes of sunny, known readings are all at zero."""
    v = [p for p, s in zip(power, sunny) if s and _ok(p)][-DOWN_SLOTS:]
    return len(v) == DOWN_SLOTS and max(v) < ZERO_W


# ------------------------------------------------------------------ one plant, one day
def derive_day(c, site, day: dt.date, now: float) -> bool:
    """Compute and store pl_day. ``site``: code, lat, lon. False = the plant has no device in Hark."""
    code = site.code
    devs = c.execute("SELECT * FROM hk_dev WHERE code=? AND active=1 ORDER BY name", (code,)).fetchall()
    inv = [d for d in devs if d["kind"] == "inverter"]
    if not devs:
        return False
    t0 = H.day_start(day)
    upto = max(0, min(H.SLOTS, int((now - t0) // H.SLOT)))        # finished slots only
    clear = clear_sky(site.lat, site.lon, day)
    prev = day - dt.timedelta(days=1)
    irr_of = lambda k: [H.get(c, d["id"], "irradiance", day) for d in devs if d["kind"] == k]      # noqa: E731
    poa, ghi = merge_sun(irr_of("poa"), clear, upto), merge_sun(irr_of("ghi"), clear, upto)
    irr, kind = (poa, "poa") if poa else ((ghi, "ghi") if ghi else (None, ""))
    if irr is None:
        irr = merge_sun(irr_of("sun"), clear, upto)
        kind = "sun" if irr else ""
    check = sun_check(poa or (irr if kind == "sun" else None), ghi, clear, upto) if irr else ""
    ref = irr if irr and not check else [0.6 * x for x in clear]          # without a good sensor: clearly above the threshold
    sunny = [i < upto and _ok(ref[i]) and ref[i] > SUN_MIN for i in range(H.SLOTS)]
    kw = [H.NAN] * H.SLOTS
    rows, up_n, down_n, known, lim_n, lim_k = [], 0, 0, 0, 0, 0
    total, any_data = 0.0, False
    for d in inv:
        p = H.get(c, d["id"], "acActivePower", day)
        e = H.get(c, d["id"], "acActiveEnergyExported", day)
        e0 = H.get(c, d["id"], "acActiveEnergyExported", prev)
        k = counter_kwh(e0, e, d["kw_max"] or 150.0)
        pk = power_kwh(p)
        if k is None or (k == 0 and (pk or 0) > 5):                      # no counter, or one that stands still
            k = pk
        lim = H.get(c, d["id"], "dynamic_active_power_limit", day)
        u = sum(1 for i in range(H.SLOTS) if sunny[i] and _ok(p[i]) and p[i] >= ZERO_W)
        z = sum(1 for i in range(H.SLOTS) if sunny[i] and _ok(p[i]) and p[i] < ZERO_W)
        held = sum(1 for i in range(H.SLOTS) if sunny[i] and _ok(p[i]) and p[i] < ZERO_W and _ok(lim[i]) and lim[i] < HELD_PCT)
        up_n, down_n, known = up_n + u, down_n + z - held, known + u + z
        ls = [x for i, x in enumerate(lim) if sunny[i] and _ok(x)]
        lim_n += len(ls)
        lim_k += sum(1 for x in ls if x < 99.5)
        if k is not None:
            total += k
            any_data = True
        for i in range(min(upto, H.SLOTS)):
            if _ok(p[i]):
                kw[i] = (kw[i] if _ok(kw[i]) else 0.0) + p[i] / 1000.0
        rows.append({"n": d["name"], "kwh": None if k is None else round(k, 1), "up": u, "off": z, "held": held})
    n_sun = sum(sunny)
    comp = known / (n_sun * len(inv)) if n_sun and inv else 0.0
    if inv and not n_sun:                                             # a dark day, or early morning: the share of the daylight
        lit = [i for i in range(upto) if clear[i] > 20]
        comp = sum(_ok(kw[i]) for i in lit) / len(lit) if lit else 0.0
    mk = [x for x in (_meter_kwh(c, d, prev, day) for d in devs if d["kind"] == "gen_meter") if x is not None]
    temp = next((v for v in (H.get(c, d["id"], "air_temperature", day) for d in devs if d["kind"] == "weather") if any(map(_ok, v))), None)
    soil = _avg([x for d in devs if d["kind"] == "soiling" for x in H.get(c, d["id"], "soiling_ratio", day)])
    day_t = [temp[i] for i in range(H.SLOTS) if temp and clear[i] > 20 and _ok(temp[i])]
    series = zlib.compress(json.dumps([[None if not _ok(x) else round(x, 1) for x in kw],
                                       [None if irr is None or not _ok(x) else round(x) for x in (irr or kw)]]).encode(), 6)
    c.execute("INSERT OR REPLACE INTO pl_day (code, day, kwh, irr, irr_kind, irr_check, avail, completeness, limited, temp_max, temp_avg, "
              "soiling, meter_kwh, inverters, series, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (code, day.isoformat(), round(total, 2) if any_data else None, round(kwh_m2(irr[:upto]), 4) if irr else None, kind, check,
               up_n / (up_n + down_n) if up_n + down_n else None, round(min(1.0, comp), 4), round(lim_k / lim_n, 4) if lim_n else 0.0,
               max(day_t) if day_t else None, _avg(day_t), soil if soil is None else round(soil, 2), round(sum(mk), 1) if mk else None,
               json.dumps(rows), series, int(now)))
    return True


def _meter_kwh(c, d, prev: dt.date, day: dt.date) -> Optional[float]:
    """A solar meter's day. The wiring direction differs from plant to plant: the larger of the two counters is the sun."""
    v = [counter_kwh(H.get(c, d["id"], p, prev), H.get(c, d["id"], p, day), 1000.0) for p in ("activeEnergyExported", "activeEnergyImported")]
    v = [x for x in v if x is not None]
    return max(v) if v else None


def derive_now(c, site, now: float) -> bool:
    """The plant's state of the moment (pl_now): last reading, power, sun, weather, inverters down or silent."""
    devs = c.execute("SELECT * FROM hk_dev WHERE code=? AND active=1 ORDER BY name", (site.code,)).fetchall()
    inv = [d for d in devs if d["kind"] == "inverter"]
    if not devs:
        return False
    today = H.mx_day(now)
    days = [today - dt.timedelta(days=1), today]
    last = max((d["last_ts"] or 0 for d in inv), default=0) or None
    sun: List[bool] = []
    for d in days:
        clear = clear_sky(site.lat, site.lon, d)
        r = c.execute("SELECT series, irr_check FROM pl_day WHERE code=? AND day=?", (site.code, d.isoformat())).fetchone()
        irr = json.loads(zlib.decompress(r["series"]))[1] if r and r["series"] and not r["irr_check"] else None
        # never a verdict near sunrise and sunset: the clear sky must give clearly more than the threshold too
        sun += [clear[i] * 0.6 > SUN_MIN and (irr is None or irr[i] is None or irr[i] > SUN_MIN) for i in range(H.SLOTS)]
    down, silent, kw, lims = [], [], None, []
    fin = (now - H.day_start(days[0])) // H.SLOT                   # the running slot is not judged
    for d in inv:
        p = [x for dd in days for x in H.get(c, d["id"], "acActivePower", dd)]
        if last is None or (d["last_ts"] or 0) < last - STALE_MIN * 60:
            silent.append({"n": d["name"], "since": d["last_ts"]})
            continue
        lv = [x for x in H.get(c, d["id"], "dynamic_active_power_limit", today) if _ok(x)]
        if down_since(p[:int(fin)], sun[:int(fin)]):
            down.append({"n": d["name"], "since": _zero_since(c, site.code, d["name"], today), "held": bool(lv) and lv[-1] < HELD_PCT})
        v = [x for x in p[:int(fin) + 1] if _ok(x)]
        if v:
            kw = (kw or 0.0) + max(0.0, v[-1]) / 1000.0
        if lv:
            lims.append(lv[-1])
    w = next((d for d in devs if d["kind"] == "weather" and d["last_ts"]), None)
    wx = {p: (lambda v: v[-1] if v else None)([x for x in H.get(c, w["id"], p, today) if _ok(x)]) if w else None
          for p in ("air_temperature", "relative_humidity", "wind_speed", "precipitation_intensity")}
    r = c.execute("SELECT series FROM pl_day WHERE code=? AND day=?", (site.code, today.isoformat())).fetchone()
    irr_now = next((x for x in reversed(json.loads(zlib.decompress(r["series"]))[1]) if x is not None), None) if r and r["series"] else None
    c.execute("INSERT OR REPLACE INTO pl_now (code, last_ts, kw, irr, temp, humidity, wind, rain, weather_ts, down, silent, n_inv, limit_pct, updated) "
              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (site.code, last, kw, irr_now, wx["air_temperature"], wx["relative_humidity"], wx["wind_speed"], wx["precipitation_intensity"],
               w["last_ts"] if w else None, json.dumps(down), json.dumps(silent), len(inv), min(lims) if lims else None, int(now)))
    return True


def _zero_since(c, code: str, name: str, today: dt.date) -> str:
    """The first day of the unbroken run of days this inverter made nothing (ISO date), as far as the history goes."""
    first = today
    for r in c.execute("SELECT day, inverters FROM pl_day WHERE code=? AND day<=? ORDER BY day DESC LIMIT 400", (code, today.isoformat())):
        x = next((i for i in json.loads(r["inverters"]) if i["n"] == name), None)
        if x is None or x["kwh"] is None or (x["kwh"] >= 1.0 and r["day"] != today.isoformat()):
            break
        first = dt.date.fromisoformat(r["day"])
    return first.isoformat()


def derive(c, sites: Sequence, touched: Dict[str, set], now: float) -> int:
    """Recompute the touched days (and the day after each: its energy starts at the evening before)."""
    n = 0
    today = H.mx_day(now)
    have = {r[0] for r in c.execute("SELECT DISTINCT code FROM hk_dev WHERE active=1")}
    for s in sites:
        if s.code not in have:
            continue
        days = set(touched.get(s.code, ())) | {today}
        days |= {d + dt.timedelta(days=1) for d in days if d < today}
        for d in sorted(days):
            n += derive_day(c, s, d, now)
        derive_now(c, s, now)
        c.commit()
    H.set_meta(c, "derived_ts", int(now))
    return n


# ------------------------------------------------------------------ what a plant should have made (v433, v438)
def _sun_ok(r) -> bool:
    """The day has a sun measurement that can be used."""
    return r["irr"] is not None and not r["irr_check"]


def _comparable(site, r, skip: Sequence[str]) -> bool:
    """The one rule for which plant-days are held against the sun: never a plant without a size or inverters in Hark, one in
    ``skip``, or a day with a limited output."""
    return bool(site.kwp) and r["inverters"] not in (None, "", "[]") and site.code not in skip and (r["limited"] or 0.0) < LIMITED_DAY


def _expected(site, sun: float) -> float:
    """kW from kW/m2, or kWh from kWh/m2."""
    return site.kwp * M.PR_TARGET * sun


def _with_neighbours(sites: Sequence, sun_sites: Sequence, city) -> Dict[str, object]:
    """The plants to read: ``sites``, and those of ``sun_sites`` in the same cities, whose sun may stand in."""
    towns = {city(s) for s in sites}
    return {s.code: s for s in [*(x for x in sun_sites if city(x) in towns), *sites]}


def _compared(sites: Sequence, codes: Dict[str, bool]) -> Dict:
    """``codes``: the compared plants, True where the city's sun stood in for their own."""
    return {"compared": len(codes), "estimated": sum(codes.values()), "kwp": sum(s.kwp for s in sites if s.code in codes)}


def _day_slots(sites: Sequence, every: Dict[str, object], rows: Dict[str, sqlite3.Row], day: dt.date, cut: int, city, skip: Sequence[str]) -> Dict:
    """One day of Measured.portfolio_today from its rows; ``cut``: where the readings of the plants stop being complete."""
    ser = {k: json.loads(zlib.decompress(r["series"])) for k, r in rows.items() if r["series"]}
    good = {k for k in ser if _sun_ok(rows[k])}
    town: Dict[str, List[Optional[float]]] = {}
    for ct in {city(s) for s in sites if s.code in ser and (s.code not in good or None in ser[s.code][1])}:      # only where a sun is missing
        of = [ser[k][1] for k in sorted(good) if city(every[k]) == ct]
        town[ct] = [_avg([v[i] for v in of if v[i] is not None]) for i in range(H.SLOTS)]
    end = max(0, min(H.SLOTS, (cut - H.day_start(day)) // H.SLOT))
    shown = [i for i in range(end) if "05:30" <= HHMM[i] <= "20:00"]
    end = shown[-1] + 1 if shown else 0
    tot: List[Optional[float]] = [None] * H.SLOTS
    exp: List[Optional[float]] = [None] * H.SLOTS                     # the compared plants' expected power
    rest, cum = [0.0] * H.SLOTS, [0.0] * H.SLOTS
    real = want = 0.0
    codes: Dict[str, bool] = {}
    for s in sites:
        if s.code not in ser:
            continue
        kw, own = ser[s.code]
        avg = town.get(city(s))
        sun = avg if s.code not in good else own if avg is None else [a if a is not None else b for a, b in zip(own, avg)]
        # the counter's energy of the day, spread as the power went: its end is the "energy today" of the page
        whole = sum(max(0.0, v) for v in kw if v is not None)
        f = (rows[s.code]["kwh"] or 0.0) / whole if whole > 0 else 0.0
        run, judge = 0.0, _comparable(s, rows[s.code], skip)
        for i, v in enumerate(kw[:end]):
            step = f * max(0.0, v or 0.0)
            run += step
            cum[i] += run
            if v is not None:
                tot[i] = (tot[i] or 0.0) + v
            if judge and sun[i] is not None:
                e = _expected(s, max(0.0, sun[i]) / 1000.0)
                exp[i] = (exp[i] or 0.0) + e
                real, want = real + step, want + e / 12.0
                codes[s.code] = s.code not in good
            else:
                rest[i] += v or 0.0
    slots = [(HHMM[i], None if tot[i] is None else round(tot[i], 1), round(cum[i], 1), None if exp[i] is None else round(exp[i] + rest[i], 1)) for i in shown]
    return dict(_compared(sites, codes), slots=slots, kwh=round(real, 1), expected_kwh=round(want, 1), codes=codes)


# ------------------------------------------------------------------ what the platform asks
class Measured:
    """The metering answers from the store (read-only). One instance per process; a connection per call is cheap."""

    def __init__(self, path: str):
        self.path = path

    def _c(self) -> sqlite3.Connection:
        return H.connect(self.path, readonly=True)

    def day(self, code: str, kwp: float, day: dt.date, series: bool = True) -> M.DayResult:
        c = self._c()
        try:
            r = c.execute("SELECT * FROM pl_day WHERE code=? AND day=?", (code, day.isoformat())).fetchone()
            g = _diag(c, code, day, day)
        finally:
            c.close()
        return _result(r, kwp, day, series, g.get(day.isoformat()))

    def history(self, code: str, kwp: float, end: dt.date, days: int) -> List[M.DayResult]:
        """Every day end-days+1 .. end since the platform's first measured day; a day without data says so."""
        a = end - dt.timedelta(days=days - 1)
        c = self._c()
        try:
            f = c.execute("SELECT min(day) FROM pl_day WHERE kwh IS NOT NULL").fetchone()[0]
            rows = {r["day"]: r for r in c.execute(
                "SELECT code, day, kwh, irr, irr_kind, irr_check, avail, completeness, limited, temp_max, temp_avg, soiling, meter_kwh, inverters, "
                "NULL AS series, updated FROM pl_day WHERE code=? AND day>=? AND day<=?", (code, a.isoformat(), end.isoformat()))}
            g = _diag(c, code, a, end)
        finally:
            c.close()
        if f is None:
            return []
        a = max(a, dt.date.fromisoformat(f))
        dd = [a + dt.timedelta(days=i) for i in range((end - a).days + 1)]
        return [_result(rows.get(d.isoformat()), kwp, d, False, g.get(d.isoformat())) for d in dd]

    def now(self, code: str) -> Optional[Dict]:
        c = self._c()
        try:
            r = c.execute("SELECT * FROM pl_now WHERE code=?", (code,)).fetchone()
        finally:
            c.close()
        return dict(r, down=json.loads(r["down"]), silent=json.loads(r["silent"])) if r else None

    def live(self, site, now_local: dt.datetime) -> M.LiveState:
        n = self.now(site.code)
        ts = (now_local - M.MX_OFFSET).replace(tzinfo=dt.timezone.utc).timestamp()
        if n is None:
            return M.LiveState(site.code, M.MEASURED, "not_connected" if site.operating else "pre_pto", None, 0.0, 0.0, None, None)
        r = self.day(site.code, site.kwp, now_local.date(), series=False)
        age = None if not n["last_ts"] else (ts - n["last_ts"]) / 60.0
        fresh = age is not None and age <= STALE_MIN
        el = M.sun_elevation(site.lat, site.lon, now_local)
        kw = n["kw"] if fresh else None
        if not site.operating:
            st = "pre_pto"
        elif not fresh:
            st = "comm_loss"
        elif n["down"] and len(n["down"]) >= n["n_inv"] - len(n["silent"]):
            st = "limited" if self.nothing_to_feed(site.code, n, now_local.date()) else "not_producing"
        elif n["down"]:
            st = "inverter_fault"
        else:
            st = "producing" if el > 0 else "night"
        last = None if not n["last_ts"] else (dt.datetime.fromtimestamp(n["last_ts"], dt.timezone.utc) + M.MX_OFFSET).replace(tzinfo=None)
        seen = None if last is None else (last.strftime("%H:%M") if last.date() == now_local.date() else last.strftime("%d %b %Y %H:%M"))
        return M.LiveState(site.code, M.MEASURED, st, kw, r.kwh, r.expected_kwh, r.pr, seen, now=dict(n, age_min=age, has_today=r.has_data, sun_today=r.irr_kwh_m2 if r.has_data and r.irr_ok else None,
                                    limited_today=r.limited, soiling=r.soiling))

    def nothing_to_feed(self, code: str, n: Dict, today: dt.date) -> bool:
        """v430: every inverter is ordered to stand still, and yesterday the grid meter showed that this was right (a
        building that uses almost nothing). Then it is neither a fault nor an alarm."""
        if not n["down"] or not all(d.get("held") for d in n["down"]):
            return False
        c = self._c()
        try:
            r = _diag(c, code, today - dt.timedelta(days=1), today - dt.timedelta(days=1)).get((today - dt.timedelta(days=1)).isoformat())
        finally:
            c.close()
        return bool(r) and r["mode"] == "building"

    def irradiance(self, site, day: dt.date) -> List[Tuple[str, float]]:
        """[(HH:MM, W/m2)] - the plant's sensor, or the clear sky where it has none (the MSA counts sunny hours)."""
        c = self._c()
        try:
            r = c.execute("SELECT series, irr, irr_check FROM pl_day WHERE code=? AND day=?", (site.code, day.isoformat())).fetchone()
        finally:
            c.close()
        cs = clear_sky(site.lat, site.lon, day)
        s = json.loads(zlib.decompress(r["series"]))[1] if r and r["series"] and r["irr"] is not None and not r["irr_check"] else [None] * H.SLOTS
        return [(H.slot_hhmm(i), cs[i] if s[i] is None else float(s[i])) for i in range(H.SLOTS)]

    def portfolio_series(self, codes: Sequence[str], day: dt.date) -> List[Tuple[str, Optional[float]]]:
        """The plants' power added up; the end is cut where the newest slots are not complete for every plant."""
        c = self._c()
        try:
            cut = int(H.meta(c, "refresh_ts") or H.meta(c, "derived_ts") or 0)
            rows = c.execute(f"SELECT series FROM pl_day WHERE day=? AND code IN ({','.join('?' * len(codes))})", (day.isoformat(), *codes)).fetchall() if codes else []
        finally:
            c.close()
        tot: List[Optional[float]] = [None] * H.SLOTS
        for r in rows:
            for i, v in enumerate(json.loads(zlib.decompress(r["series"]))[0]):
                if v is not None:
                    tot[i] = (tot[i] or 0.0) + v
        end = max(0, min(H.SLOTS, (cut - H.day_start(day)) // H.SLOT))
        return [(H.slot_hhmm(i), None if tot[i] is None else round(tot[i], 1)) for i in range(end) if "05:30" <= H.slot_hhmm(i) <= "20:00"]

    def portfolio_today(self, sites: Sequence, day: dt.date, sun_sites: Sequence, city, skip: Sequence[str] = ()) -> Dict:
        """The day of ``sites`` slot by slot: [(HH:MM, kW, kWh so far, expected kW)], and the plants that can be compared.

        Expected = the measured sun x the whole plant's kWp x PR_TARGET: every inverter counts, producing or not, sending
        data or not (Roberto, 30 Dec 2026), so a plant that goes silent is still expected to produce. Where the plant's own
        sun is missing it takes the average of its city (``city(site)``, over ``sun_sites``). Not compared: see _comparable. In
        the expected curve these stand at their real power, so the distance between the two curves is only what the compared
        plants miss."""
        if not sites and not sun_sites:
            return dict(_compared((), {}), slots=[], kwh=0.0, expected_kwh=0.0, codes={})
        every = _with_neighbours(sites, sun_sites, city)
        rows, cut = self._plant_days(every, day, day, series=True)
        return _day_slots(sites, every, rows.get(day.isoformat(), {}), day, cut, city, skip)

    def _plant_days(self, codes: Iterable[str], a: dt.date, b: dt.date, series: bool) -> Tuple[Dict[str, Dict[str, sqlite3.Row]], int]:
        """({day: {plant: its pl_day row}} of a..b, the time up to which the readings are complete), read in one go."""
        codes, out = list(codes), {}
        c = self._c()
        try:
            cut = int(H.meta(c, "refresh_ts") or H.meta(c, "derived_ts") or 0)
            for r in c.execute(f"SELECT code, day, kwh, irr, irr_check, limited, inverters{', series' if series else ''} FROM pl_day "
                               f"WHERE day>=? AND day<=? AND code IN ({','.join('?' * len(codes))})", (a.isoformat(), b.isoformat(), *codes)) if codes else ():
                out.setdefault(r["day"], {})[r["code"]] = r
        finally:
            c.close()
        return out, cut

    def power_span(self, sites: Sequence, a: dt.date, b: dt.date, minutes: int, sun_sites: Sequence, city, skip: Sequence[str] = ()) -> Dict:
        """portfolio_today for the days a..b in steps of ``minutes``: [(day, minute of the day, mean kW, kWh since the
        start of the range, mean expected kW)]. A step without any reading has no power - never zero."""
        out: List[Tuple[dt.date, int, Optional[float], float, Optional[float]]] = []
        got, base = {"kwh": 0.0, "expected_kwh": 0.0}, 0.0
        codes: Dict[str, bool] = {}
        every = _with_neighbours(sites, sun_sites, city)
        rows, cut = self._plant_days(every, a, b, series=True)
        for k in range((b - a).days + 1):
            day = a + dt.timedelta(days=k)
            d = _day_slots(sites, every, rows.get(day.isoformat(), {}), day, cut, city, skip)
            bins: Dict[int, List] = {}
            for x in d["slots"]:
                m = int(x[0][:2]) * 60 + int(x[0][3:])
                bins.setdefault(m - m % minutes, []).append(x)
            for m, xs in sorted(bins.items()):
                kw, ex = _avg([x[1] for x in xs if x[1] is not None]), _avg([x[3] for x in xs if x[3] is not None])
                out.append((day, m, None if kw is None else round(kw, 1), round(base + xs[-1][2], 1), None if ex is None else round(ex, 1)))
            base += d["slots"][-1][2] if d["slots"] else 0.0
            for f in got:
                got[f] += d[f]
            for c, est in d["codes"].items():
                codes[c] = codes.get(c, False) or est
        return dict(got, points=out, total=base, **_compared(sites, codes))

    def energy_span(self, sites: Sequence, a: dt.date, b: dt.date, per: str, sun_sites: Sequence, city, skip: Sequence[str] = ()) -> Dict:
        """The energy of a..b per day, month or year (``per``: d, m, y): [(first day, kWh or None, expected kWh or None)].
        Expected as in portfolio_today, from the day's measured sun (own sensor, else the average of the city)."""
        first = {"d": lambda d: d, "m": lambda d: d.replace(day=1), "y": lambda d: d.replace(month=1, day=1)}[per]
        every = _with_neighbours(sites, sun_sites, city)
        rows, _cut = self._plant_days(every, a, b, series=False)
        bins: Dict[dt.date, List[Optional[float]]] = {}
        codes: Dict[str, bool] = {}
        real = want = 0.0
        for k in range((b - a).days + 1):
            day = a + dt.timedelta(days=k)
            of, z = rows.get(day.isoformat(), {}), bins.setdefault(first(day), [None, None, 0.0])      # kWh, expected, kWh of the plants not compared
            sun = {x: r["irr"] for x, r in of.items() if _sun_ok(r)}
            for s in sites:
                r = of.get(s.code)
                if r is None:
                    continue
                if r["kwh"] is not None:
                    z[0] = (z[0] or 0.0) + r["kwh"]
                irr = sun.get(s.code)
                if irr is None:
                    irr = _avg([v for x, v in sun.items() if city(every[x]) == city(s)])
                if irr is None or not _comparable(s, r, skip):
                    z[2] += r["kwh"] or 0.0
                    continue
                e = _expected(s, irr)
                z[1] = (z[1] or 0.0) + e
                real, want = real + (r["kwh"] or 0.0), want + e
                codes[s.code] = codes.get(s.code, False) or s.code not in sun
        pts = [(d, v, None if e is None else e + rest) for d, (v, e, rest) in sorted(bins.items())]
        return dict(_compared(sites, codes), points=pts, total=sum(v or 0.0 for _, v, _e in pts), kwh=real, expected_kwh=want)

    def inverters(self, code: str, day: dt.date) -> List[Dict]:
        c = self._c()
        try:
            r = c.execute("SELECT inverters FROM pl_day WHERE code=? AND day=?", (code, day.isoformat())).fetchone()
        finally:
            c.close()
        return json.loads(r[0]) if r else []

    def meter_kwh(self, code: str, days: Sequence[dt.date]) -> Dict[dt.date, Optional[float]]:
        c = self._c()
        try:
            rows = {r["day"]: r["meter_kwh"] for r in c.execute("SELECT day, meter_kwh FROM pl_day WHERE code=?", (code,))}
        finally:
            c.close()
        return {d: rows.get(d.isoformat()) for d in days}

    def strings(self, code: str, day: dt.date, look_back: int = 14) -> List[Tuple[str, int, float, float]]:
        """[(inverter, input, mean A 10:00 to 18:00, best such day of the last two weeks)] where the inverter sends them."""
        c = self._c()
        out = []
        try:
            for d in c.execute("SELECT * FROM hk_dev WHERE code=? AND kind='inverter' AND active=1 ORDER BY name", (code,)).fetchall():
                for p in H.STRINGS:
                    best, cur = 0.0, None
                    for r in c.execute("SELECT day, data FROM hk_slot WHERE dev=? AND pt=? AND day>? AND day<=?",
                                       (d["id"], p, (day - dt.timedelta(days=look_back)).isoformat(), day.isoformat())):
                        v = _avg(H.unpack(r["data"], p)[120:216])
                        if v is None:
                            continue
                        best = max(best, v)
                        if r["day"] == day.isoformat():
                            cur = v
                    if cur is not None:
                        out.append((d["name"], int(p.split("_")[1]) + 1, cur, best))
        finally:
            c.close()
        return out

    def hark_alarms(self) -> List[Dict]:
        c = self._c()
        try:
            return [dict(r) for r in c.execute("SELECT * FROM hk_alarm ORDER BY code, opened_utc")]
        finally:
            c.close()

    def status(self) -> Dict[str, str]:
        c = self._c()
        try:
            out = {r["key"]: r["value"] for r in c.execute("SELECT * FROM hk_meta")}
            out["first_day"] = c.execute("SELECT min(day) FROM pl_day WHERE kwh IS NOT NULL").fetchone()[0] or ""
            return out
        finally:
            c.close()

    def snapshot(self, site, now_local: dt.datetime, index: int = 0, n_sites: int = 1):
        """The alarm engine's view: one hour without data, or one hour of sun at zero. Low output is judged per day."""
        from argia.prologis import alarms as AL
        el = M.sun_elevation(site.lat, site.lon, now_local)
        x = self.live(site, now_local)
        if x.now is None:
            return None                                            # not in Hark: nothing to judge
        n = x.now
        kwi = site.kwp / n["n_inv"] if n["n_inv"] else site.kwp
        exp = None if n["irr"] is None else site.kwp * M.PR_TARGET * n["irr"] / 1000.0
        since = "" if not n["last_ts"] else f"{(dt.datetime.fromtimestamp(n['last_ts'], dt.timezone.utc) + M.MX_OFFSET):%d %b %Y %H:%M}"
        fresh = n["age_min"] is not None and n["age_min"] <= STALE_MIN
        if x.status == "limited":
            n = dict(n, down=[])
        return AL.Snapshot(site.code, site.kwp, el > 5, x.kw_now if fresh else None, exp, "clear_sky", n["age_min"],
                           inverters_down=tuple((f"{d['n']} (at zero since {d['since']})", round(kwi, 1)) for d in n["down"]) if fresh else (),
                           comm_limit_min=STALE_MIN, last_data=since, inverters_known=fresh,
                           held_by_limit=bool(n["down"]) and all(d.get("held") for d in n["down"]))


def _diag(c, code: str, a: dt.date, b: dt.date) -> Dict[str, sqlite3.Row]:
    """Mode and facts per day; {} on a store made before v430 (its first refresh adds the table)."""
    try:
        return {r["day"]: r for r in c.execute("SELECT day, mode, facts FROM pl_diag WHERE code=? AND day>=? AND day<=?", (code, a.isoformat(), b.isoformat()))}
    except sqlite3.OperationalError:
        return {}


def _result(r, kwp: float, day: dt.date, series: bool, g=None) -> M.DayResult:
    if r is None or r["kwh"] is None:
        return M.DayResult(day, 0.0, 0.0, 0.0, None, None, None, [], has_data=False, completeness=0.0)
    irr = r["irr"]
    ok = irr is not None and not r["irr_check"]
    pr = r["kwh"] / (kwp * irr) if ok and irr > 0.2 and kwp else None
    ser = []
    if series and r["series"]:
        kw = json.loads(zlib.decompress(r["series"]))[0]
        end = max((i for i, v in enumerate(kw) if v is not None), default=-1) + 1
        ser = [(H.slot_hhmm(i), kw[i]) for i in range(end) if "05:30" <= H.slot_hhmm(i) <= "20:00"]
    return M.DayResult(day, round(r["kwh"], 1), round(irr or 0.0, 3), round(kwp * M.PR_TARGET * irr, 1) if ok else 0.0,
                       r["avail"], None if pr is None else round(pr, 3), None, ser, has_data=True, completeness=r["completeness"],
                       limited=(r["limited"] or 0.0) >= LIMITED_DAY, irr_ok=ok, irr_check=r["irr_check"], temp_max=r["temp_max"], soiling=r["soiling"],
                       mode=(g["mode"] or None) if g else None, facts=json.loads(g["facts"]) if g else None)


def provider(path: str) -> Optional[Measured]:
    """The measured source when this instance has a Hark store; else None (the simulation, marked DEMO). A store that
    is empty or busy never falls back to simulated numbers: the pages then say "no data"."""
    return Measured(path) if path and os.path.isfile(path) else None
