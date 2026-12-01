"""Nightly vendor-counter snapshot + daily reconciliation (pio06 only).

Runs at 23:50 MX (generation window is 05:00-21:00, so the day's
counters are final). For every active plant it captures the vendor's own
daily / monthly / lifetime energy counters into
``vendor_counter_snapshot`` - the immutable audit trail the monthly
billing control rides on - then (re)computes ``reconciliation_daily``
for the last N days so late KPI rows and healed telemetry are picked up.

Requires ARGIA_PG_MIRROR=1 (the server env); exits 0 quietly elsewhere.
SolarEdge cost: 3 API requests per site per night - far inside quota.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from typing import Dict, List, Optional, Set, Tuple

from argia.core.config import PlantConfig, load_portfolio
from argia.core.normalize import growatt_site_ids
from argia.core.sheets import open_sheets
from argia.core.time_utils import MX_TZ
from argia.recon import backfill as B
from argia.recon import counters as C
from argia.recon import engine as E
from argia.recon import perf as P
from argia.recon import retry as R
from argia.store import pg_mirror
from argia.store.pgq import psql_exec, psql_rows
from argia.vendors import solaredge_dormant as SED

LOG = logging.getLogger("argia.recon_snapshot")

# Expected 5-min ticks per MX production day, per vendor (the systemd
# timers): Growatt/Huawei */5 05:00-21:00 = 193; SolarEdge (v348, API v2) one 15-min
# bucket per daylight quarter hour, ~12 h = 48.
EXPECTED_TICKS = {"GROWATT": 193, "HUAWEI": 193, "SOLAREDGE": 48, "SMA": 193}

MX_DATE_SQL = "(ts_utc AT TIME ZONE 'America/Mexico_City')::date"


def _today_mx() -> dt.date:
    return dt.datetime.now(MX_TZ).date()


def now_mx() -> dt.datetime:
    return dt.datetime.now(MX_TZ)


RECON_TODAY_FROM_HOUR = 22
"""Reconciling TODAY before the day is over produces garbage rows
(midday vendor counter vs midday interval sum - the 2026-08-26 false
FAIL). The nightly timer fires 23:50 MX; a manual daytime run starts
from yesterday instead."""


def recon_dates(base: dt.date, days_back: int, hour_mx: int,
                today: dt.date = None) -> List[str]:
    """The dates one run reconciles, newest first. ``base`` (and only
    ``base``) is skipped when it IS today and the MX clock says the day
    is still in progress - historical dates are always fair game."""
    today = today or _today_mx()
    out = []
    for back in range(days_back):
        d = base - dt.timedelta(days=back)
        if d == today and hour_mx < RECON_TODAY_FROM_HOUR:
            continue
        out.append(d.isoformat())
    return out


# ---------------------------------------------------------------------------
# Counter capture, one function per vendor. Each degrades to note-only -
# a vendor outage must never sink the whole snapshot run.
# ---------------------------------------------------------------------------
def snap_growatt(plants: List[PlantConfig], snap_date: str
                 ) -> List[C.CounterSnapshot]:
    out: List[C.CounterSnapshot] = []
    if not plants:
        return out
    user = os.environ.get("GROWATT_USERNAME", "").strip()
    pwd = os.environ.get("GROWATT_PASSWORD", "").strip()
    if not user or not pwd:
        LOG.warning("growatt: no credentials - skipped")
        return out
    from argia.vendors.growatt_web import GrowattWebClient
    client = GrowattWebClient(username=user, password=pwd)
    try:
        client.login()
    except Exception as e:  # noqa: BLE001
        LOG.error("growatt login failed: %s", e)
        return [C.CounterSnapshot(p.plant_key, "GROWATT", snap_date,
                                  None, None, None, f"login failed: {e}")
                for p in plants]
    for p in plants:
        # v328: one monitored plant may be several Growatt plants
        # (site_id "id1,id2") - its counters are the sum of the parts
        pids = growatt_site_ids(p.site_id or p.weather_plant_id or "")
        if not pids:
            out.append(C.CounterSnapshot(p.plant_key, "GROWATT", snap_date,
                                         None, None, None, "no plant id"))
            continue
        try:
            day, month, life = C.sum_counters(
                [C.growatt_counters(client.get_max_total_data(pid))
                 for pid in pids])
            out.append(C.CounterSnapshot(p.plant_key, "GROWATT", snap_date,
                                         day, month, life))
        except Exception as e:  # noqa: BLE001
            LOG.error("growatt %s: %s", p.plant_key, e)
            out.append(C.CounterSnapshot(p.plant_key, "GROWATT", snap_date,
                                         None, None, None, str(e)[:200]))
    return out


def snap_huawei(plants: List[PlantConfig], snap_date: str
                ) -> List[C.CounterSnapshot]:
    out: List[C.CounterSnapshot] = []
    if not plants:
        return out
    user = os.environ.get("HUAWEI_USERNAME", "").strip()
    pwd = os.environ.get("HUAWEI_PASSWORD", "").strip()
    if not user or not pwd:
        LOG.warning("huawei: no credentials - skipped")
        return out
    from argia.vendors.huawei import HuaweiClient
    client = HuaweiClient(username=user, password=pwd)
    try:
        client.login()
        codes = ",".join(p.site_id for p in plants if p.site_id)
        result = client._post_json("/getStationRealKpi",
                                   {"stationCodes": codes})
        by_code = C.huawei_station_counters(result)
    except Exception as e:  # noqa: BLE001
        LOG.error("huawei snapshot failed: %s", e)
        return [C.CounterSnapshot(p.plant_key, "HUAWEI", snap_date,
                                  None, None, None, f"fetch failed: {e}")
                for p in plants]
    for p in plants:
        day, month, life = by_code.get(str(p.site_id), (None, None, None))
        note = "" if str(p.site_id) in by_code else "station not in response"
        out.append(C.CounterSnapshot(p.plant_key, "HUAWEI", snap_date,
                                     day, month, life, note))
    return out


def snap_solaredge(plants: List[PlantConfig], snap_date: str
                   ) -> List[C.CounterSnapshot]:
    out: List[C.CounterSnapshot] = []
    from argia.vendors.solaredge import SolarEdgeClient
    first_of_month = snap_date[:8] + "01"
    for p in plants:
        key = os.environ.get(p.secret_api_name or "", "").strip()
        if not key or not p.site_id:
            out.append(C.CounterSnapshot(p.plant_key, "SOLAREDGE", snap_date,
                                         None, None, None,
                                         "no api key or site id"))
            continue
        client = SolarEdgeClient(api_key=key)
        day = month = life = None
        notes = []
        try:
            day = C.solaredge_energy_kwh(client._get_json(
                f"/site/{p.site_id}/energy",
                {"timeUnit": "DAY", "startDate": snap_date,
                 "endDate": snap_date}))
            month = C.solaredge_energy_kwh(client._get_json(
                f"/site/{p.site_id}/energy",
                {"timeUnit": "MONTH", "startDate": first_of_month,
                 "endDate": snap_date}))
            life = C.solaredge_lifetime_kwh(client._get_json(
                f"/site/{p.site_id}/overview", {}))
        except Exception as e:  # noqa: BLE001
            LOG.error("solaredge %s: %s", p.plant_key, e)
            notes.append(str(e)[:200])
        out.append(C.CounterSnapshot(p.plant_key, "SOLAREDGE", snap_date,
                                     day, month, life, "; ".join(notes)))
    return out


# ---------------------------------------------------------------------------
# Daily reconciliation from PG.
# ---------------------------------------------------------------------------
def _f(s: str) -> Optional[float]:
    try:
        return float(s) if s != "" else None
    except ValueError:
        return None


def interval_by_plant(date_iso: str) -> Dict[str, Tuple[float, int]]:
    """{plant: (Σ max(etoday) over inverters, distinct 5-min ticks)}."""
    rows = psql_rows(
        "SELECT t.plant_key, sum(t.m), max(t.ticks) FROM ("
        " SELECT plant_key, inverter_sn, max(etoday_kwh) AS m,"
        "  count(DISTINCT date_trunc('minute',"
        "   ts_utc AT TIME ZONE 'America/Mexico_City')) AS ticks"
        f" FROM telemetry WHERE {MX_DATE_SQL} = DATE '{date_iso}'"
        " GROUP BY 1, 2) t GROUP BY 1;")
    out: Dict[str, Tuple[float, int]] = {}
    for r in rows:
        if len(r) >= 3 and r[0]:
            out[r[0]] = (_f(r[1]) or 0.0, int(_f(r[2]) or 0))
    return out


def stored_daily(date_iso: str) -> Dict[str, Tuple[Optional[float],
                                                   Optional[float]]]:
    """{plant: (vendor_daily_kwh from snapshot, kpi energy_kwh)}."""
    snaps = {r[0]: _f(r[1]) for r in psql_rows(
        "SELECT plant_key, daily_kwh FROM vendor_counter_snapshot "
        f"WHERE snap_date = DATE '{date_iso}';") if len(r) >= 2}
    kpi = {r[0]: _f(r[1]) for r in psql_rows(
        "SELECT plant_key, energy_kwh FROM daily_production "
        f"WHERE prod_date = DATE '{date_iso}';") if len(r) >= 2}
    return {pk: (snaps.get(pk), kpi.get(pk))
            for pk in set(snaps) | set(kpi)}


def lifetime_catchup(date_iso: str) -> Dict[str, float]:
    """{plant: kWh the next night's lifetime counter proved beyond the day
    counters} from loss_daily (v276 catch-up; computed by loss_daily at
    06:00 for the last 3 days). {} when the table is not there yet."""
    try:
        return {r[0]: v for r in psql_rows(
            "SELECT plant_key, catchup_kwh FROM loss_daily"
            f" WHERE prod_date = DATE '{date_iso}' AND catchup_kwh > 0;")
            if len(r) >= 2 and (v := _f(r[1])) is not None}
    except Exception as e:  # noqa: BLE001 - a check, never a reason to stop the reconciliation
        LOG.warning("loss_daily catch-up unavailable (%s) - lost-connection days not flagged", e)
        return {}


def _txt(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _num(v: Optional[float]) -> str:
    return "NULL" if v is None else f"{v:.3f}"


def inverter_coverage(date_iso: str) -> Dict[str, Tuple[int, int]]:
    """{plant: (reporting, configured)} for one MX date - configured
    ACTIVE inverters vs those with any usable sample. Feeds the
    completeness scaling (a comms-dead inverter guarantees an interval
    undercount that perfect ticks can't see)."""
    out: Dict[str, Tuple[int, int]] = {}
    for r in psql_rows(
            "SELECT i.plant_key, count(*),"
            " count(*) FILTER (WHERE EXISTS (SELECT 1 FROM telemetry t"
            "  WHERE t.inverter_sn = i.inverter_sn"
            f"  AND {MX_DATE_SQL} = DATE '{date_iso}'"
            "  AND (t.etoday_kwh IS NOT NULL OR t.power_w IS NOT NULL)))"
            " FROM inverter i WHERE i.active GROUP BY 1;"):
        if len(r) >= 3:
            try:
                out[r[0]] = (int(r[2]), int(r[1]))
            except ValueError:
                continue
    return out


def plant_kwp() -> Dict[str, float]:
    """{plant: kWp DC} from the plant table - v405: every caller of reconcile_day gets the plausibility cap,
    not only this job (recon_backfill called it without the kWp on 1 Dec 2026 and raised Teneria Panamericana
    back to the impossible 20 MWh days v403 had removed)."""
    out: Dict[str, float] = {}
    for r in psql_rows("SELECT plant_key, kwp_dc FROM plant;"):
        v = _f(r[1]) if len(r) >= 2 else None
        if v:
            out[r[0]] = v
    return out


def closed_plant_months(dates: List[str]) -> Set[Tuple[str, str]]:
    """{(plant_key, 'YYYY-MM')} with a closed monthly close among the
    months the dates touch - frozen for every heal (v212)."""
    months = sorted({d[:7] for d in dates})
    if not months:
        return set()
    firsts = ",".join(f"DATE '{m}-01'" for m in months)
    out: Set[Tuple[str, str]] = set()
    for r in psql_rows(
            "SELECT plant_key, to_char(ref_month, 'YYYY-MM')"
            " FROM reconciliation_monthly WHERE closed_at IS NOT NULL"
            f" AND ref_month IN ({firsts});"):
        if len(r) >= 2 and r[0]:
            out.add((r[0].strip().upper(), r[1][:7]))
    return out


def reconcile_day(date_iso: str, brand_by_plant: Dict[str, str],
                  dry_run: bool,
                  frozen: Optional[Set[Tuple[str, str]]] = None,
                  kwp_by_plant: Optional[Dict[str, float]] = None) -> int:
    """(Re)compute reconciliation_daily for one date. Returns row count.
    ``frozen`` = closed plant-months: their KPI rows are never healed
    (the recon row is still recomputed - it is a check, not billing)."""
    frozen = frozen or set()
    if not kwp_by_plant:
        try:
            kwp_by_plant = plant_kwp()
        except Exception as e:             # noqa: BLE001 - the cap is a guard; the day is still reconciled
            LOG.warning("plant kWp unreadable (%s): vendor days not checked for plausibility", str(e)[:120])
            kwp_by_plant = {}
    interval = interval_by_plant(date_iso)
    stored = stored_daily(date_iso)
    coverage = inverter_coverage(date_iso)
    catchup = lifetime_catchup(date_iso)
    plants = sorted(set(interval) | set(stored) | set(brand_by_plant))
    values = []
    for pk in plants:
        ikwh, ticks = interval.get(pk, (None, 0))
        vendor_daily, kpi = stored.get(pk, (None, None))
        expected = EXPECTED_TICKS.get(brand_by_plant.get(pk, ""), 193)
        completeness = round(100.0 * ticks / expected, 2) if expected else None
        if completeness is not None:
            completeness = min(completeness, 100.0)
        rep, conf = coverage.get(pk, (None, None))
        completeness = E.effective_completeness(completeness, rep, conf)
        if (rep is not None and conf and rep < conf):
            LOG.info("recon %s %s: %d/%d configured inverters reported"
                     " - completeness scaled to %s", date_iso, pk,
                     rep, conf, completeness)
        r = E.with_lifetime_catchup(E.daily_recon(ikwh, vendor_daily, kpi, completeness,
                                                  kwp_by_plant.get(pk)),          # v403: plausibility
                                    catchup.get(pk))     # v305: lost connection only
        LOG.info("recon %s %s: %s (%s)", date_iso, pk, r.status, r.note)
        # Self-heal (v206): a KPI day missing or below the day's REFERENCE
        # - the inverters' own counters, the vendor plant daily only where
        # higher - is filled/raised (never lowered). Provenance lands in
        # status_note ("energy from inverter counters (...)").
        if (pk.upper(), date_iso[:7]) in frozen:
            LOG.info("recon %s %s: month closed - KPI row frozen",
                     date_iso, pk)
        elif not dry_run and r.reference_kwh is not None:
            cls, _delta = B.classify_day(kpi, r.reference_kwh)
            # v404: the vendor plant daily wins whenever higher (v339) - also by less than 1 %: 1 Nov 2026
            # Taigene stayed 0.2 kWh, Quimica and Holiday Inn 0.1 kWh under Growatt's day, so the invoices
            # missed the portal month by those amounts (raise-only, as ever)
            if cls == B.CLASS_OK and kpi is not None and r.reference_kwh - kpi >= B.MIN_RAISE_KWH:
                cls = B.CLASS_UNDER
            if cls in (B.CLASS_MISSING, B.CLASS_UNDER):
                detail = (f"{r.reference_basis}; vendor plant daily "
                          f"{vendor_daily:.1f}" if vendor_daily is not None
                          and r.reference_basis == E.BASIS_INV
                          else r.reference_basis)
                psql_exec(B.build_fix_sql(pk, date_iso, r.reference_kwh, kpi,
                                          basis=r.reference_basis, detail=detail))
                LOG.info("recon %s %s: daily_production %s -> corrected "
                         "to %s %.1f kWh", date_iso, pk, cls,
                         r.reference_basis, r.reference_kwh)
        values.append(
            f"({_txt(pk)}, DATE '{date_iso}', {_num(r.interval_kwh)},"
            f" {_num(r.vendor_daily_kwh)}, {_num(r.kpi_kwh)},"
            f" {_num(r.completeness_pct)}, {_num(r.variance_pct)},"
            f" {_txt(r.status)}, {_txt(r.note)},"
            f" {_num(r.reference_kwh)}, {_txt(r.reference_basis)})")
    if not values or dry_run:
        return 0
    psql_exec(RECON_DAILY_ENSURE_SQL)
    psql_exec(
        "INSERT INTO reconciliation_daily (plant_key, prod_date,"
        " interval_kwh, vendor_daily_kwh, kpi_kwh, completeness_pct,"
        " variance_pct, status, note, reference_kwh, reference_basis)"
        " VALUES\n" + ",\n".join(values) +
        "\nON CONFLICT (plant_key, prod_date) DO UPDATE SET"
        " interval_kwh=EXCLUDED.interval_kwh,"
        " vendor_daily_kwh=EXCLUDED.vendor_daily_kwh,"
        " kpi_kwh=EXCLUDED.kpi_kwh,"
        " completeness_pct=EXCLUDED.completeness_pct,"
        " variance_pct=EXCLUDED.variance_pct, status=EXCLUDED.status,"
        " note=EXCLUDED.note, reference_kwh=EXCLUDED.reference_kwh,"
        " reference_basis=EXCLUDED.reference_basis, checked_at=now();")
    return len(values)


MTD_ENSURE_SQL = (
    "CREATE TABLE IF NOT EXISTS reconciliation_mtd ("
    " plant_key text NOT NULL, ref_month date NOT NULL, as_of date NOT NULL,"
    " table_kwh numeric(14,3), table_days int, vendor_kwh numeric(14,3), lifetime_kwh numeric(14,3),"
    " status text NOT NULL, note text, checked_at timestamptz DEFAULT now(),"
    " PRIMARY KEY (plant_key, ref_month));")


def month_to_date(as_of: dt.date, plants: List[str], dry_run: bool) -> int:
    """v341: the month so far, every night - daily table vs vendor portal vs
    lifetime register (engine.mtd_check). Stored in reconciliation_mtd, one
    row per plant and month (the latest night wins). Returns REVIEW count."""
    first = as_of.replace(day=1)
    prev_last = first - dt.timedelta(days=1)
    rng = f"BETWEEN DATE '{first}' AND DATE '{as_of}'"
    table = {r[0]: (_f(r[1]), int(_f(r[2]) or 0)) for r in psql_rows(
        "SELECT plant_key, sum(energy_kwh), count(DISTINCT prod_date) FILTER (WHERE energy_kwh IS NOT NULL)"
        f" FROM daily_production WHERE prod_date {rng} GROUP BY 1;") if len(r) >= 3}
    vsum = {r[0]: _f(r[1]) for r in psql_rows(
        f"SELECT plant_key, sum(daily_kwh) FROM vendor_counter_snapshot WHERE snap_date {rng} GROUP BY 1;")
        if len(r) >= 2}
    latest = {r[0]: (_f(r[1]), _f(r[2])) for r in psql_rows(
        "SELECT DISTINCT ON (plant_key) plant_key, monthly_kwh, lifetime_kwh FROM vendor_counter_snapshot"
        f" WHERE snap_date {rng} ORDER BY plant_key, snap_date DESC;") if len(r) >= 3}
    start = {r[0]: _f(r[1]) for r in psql_rows(
        "SELECT DISTINCT ON (plant_key) plant_key, lifetime_kwh FROM vendor_counter_snapshot"
        f" WHERE snap_date BETWEEN DATE '{prev_last.replace(day=1)}' AND DATE '{prev_last}'"
        " AND lifetime_kwh IS NOT NULL ORDER BY plant_key, snap_date DESC;") if len(r) >= 2}
    values, n_review = [], 0
    for pk in sorted(plants):
        t_kwh, t_days = table.get(pk, (None, 0))
        month_ctr, life_end = latest.get(pk, (None, None))
        vendor = month_ctr if month_ctr is not None else vsum.get(pk)
        life = E.lifetime_delta(start.get(pk), life_end)
        status, note = E.mtd_check(t_kwh, t_days, as_of.day, vendor, life)
        n_review += status != E.MTD_OK
        (LOG.warning if status != E.MTD_OK else LOG.info)(
            "MTD %s %s..%s: table %s vendor %s lifetime %s -> %s %s", pk, first, as_of,
            t_kwh, vendor, life, status, note)
        values.append(f"({_txt(pk)}, DATE '{first}', DATE '{as_of}', {_num(t_kwh)}, {t_days},"
                      f" {_num(vendor)}, {_num(life)}, {_txt(status)}, {_txt(note)})")
    if values and not dry_run:
        psql_exec(MTD_ENSURE_SQL)
        psql_exec("INSERT INTO reconciliation_mtd (plant_key, ref_month, as_of, table_kwh, table_days,"
                  " vendor_kwh, lifetime_kwh, status, note) VALUES\n" + ",\n".join(values) +
                  "\nON CONFLICT (plant_key, ref_month) DO UPDATE SET as_of=EXCLUDED.as_of,"
                  " table_kwh=EXCLUDED.table_kwh, table_days=EXCLUDED.table_days,"
                  " vendor_kwh=EXCLUDED.vendor_kwh, lifetime_kwh=EXCLUDED.lifetime_kwh,"
                  " status=EXCLUDED.status, note=EXCLUDED.note, checked_at=now();")
    return n_review


RECON_DAILY_ENSURE_SQL = (
    "ALTER TABLE reconciliation_daily"
    " ADD COLUMN IF NOT EXISTS reference_kwh numeric(12,3),"
    " ADD COLUMN IF NOT EXISTS reference_basis text;")


# ---------------------------------------------------------------------------
# Retry pass (v212): re-fetch the vendor's day for open plant-days that
# still reconcile badly because of OUR gap, then reconcile them again.
# ---------------------------------------------------------------------------
def recon_rows_for(dates: List[str]) -> List[List[str]]:
    if not dates:
        return []
    return psql_rows(
        "SELECT plant_key, prod_date::text, status, coalesce(note,''),"
        " coalesce(completeness_pct::text,'') FROM reconciliation_daily"
        f" WHERE prod_date BETWEEN DATE '{dates[0]}' AND DATE '{dates[-1]}';")


def retry_pass(active, portfolio, brand_by_plant: Dict[str, str],
               today: dt.date, days: int, dry_run: bool) -> int:
    """Returns the number of plant-days re-reconciled."""
    dates = R.window_dates(today, days)
    frozen = closed_plant_months(dates)
    pairs = R.select_retry(brand_by_plant.keys(), dates, recon_rows_for(dates),
                           closed=frozen)
    if not pairs:
        LOG.info("retry: nothing to retry in the last %d days", days)
        return 0
    by_plant = R.group_dates(pairs)
    LOG.info("retry: %d plant-days over %d plants: %s", len(pairs),
             len(by_plant), {pk: len(ds) for pk, ds in by_plant.items()})
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import recon_backfill as RB
    plant_by_key = {p.plant_key: p for p in active}
    fetched: Dict[Tuple[str, str], Optional[float]] = {}
    for brand, fn in (("GROWATT", None), ("HUAWEI", RB.fetch_huawei),
                      ("SOLAREDGE", RB.fetch_solaredge)):
        plants = [plant_by_key[pk] for pk in by_plant
                  if pk in plant_by_key and brand_by_plant.get(pk) == brand]
        if brand == "SOLAREDGE":
            plants = SED.counter_plants(plants, SED.alive)       # v358
        if not plants:
            continue
        try:
            if brand == "GROWATT":
                got = RB.fetch_growatt(
                    plants, portfolio, [],
                    dates_by_plant={p.plant_key: by_plant[p.plant_key] for p in plants})
            else:
                alld = sorted({d for p in plants for d in by_plant[p.plant_key]})
                got = fn(plants, dt.date.fromisoformat(alld[0]),
                         dt.date.fromisoformat(alld[-1]))
        except Exception as e:  # noqa: BLE001
            LOG.error("retry %s fetch failed: %s", brand, str(e)[:200])
            continue
        fetched.update({k: v for k, v in got.items() if k in set(pairs)})
    rows = [(pk, brand_by_plant.get(pk, ""), d, v) for (pk, d), v in fetched.items()]
    have = [r for r in rows if r[3] is not None]
    LOG.info("retry: vendor returned a day for %d of %d plant-days",
             len(have), len(pairs))
    for pk, _v, d, kwh in sorted(have):
        LOG.info("retry %s %s: vendor day %.1f kWh", pk, d, kwh)
    if dry_run:
        return 0
    sql = R.build_retry_snapshot_sql(rows)
    if sql:
        psql_exec(sql)
    total = 0
    for d in sorted({d for _pk, d in pairs}):
        total += reconcile_day(d, brand_by_plant, dry_run, frozen=frozen,
                               kwp_by_plant={p.plant_key: getattr(p, "kwp_dc", None) for p in active})
    return total


def stamp_pr_stc(gamma_by_plant: Dict[str, Optional[float]],
                 window_days: int = 35, dry_run: bool = False) -> int:
    """Stamp daily_production.pr_stc (AGS-701 R2) for every plant-day in
    the window that has BOTH a KPI PR and measured irradiance-weighted
    module temperature. Idempotent; days without measurements stay NULL
    - a correction is computed from data or not at all."""
    temps = psql_rows(
        f"SELECT {MX_DATE_SQL}::text, plant_key,"
        " round((sum(irradiance_wm2 * module_temp_c)"
        "  / nullif(sum(irradiance_wm2), 0))::numeric, 2)"
        " FROM telemetry"
        " WHERE irradiance_wm2 > 50 AND module_temp_c IS NOT NULL"
        f" AND ts_utc > now() - interval '{window_days} days'"
        " GROUP BY 1, 2;")
    prs = {(r[1], r[0]): _f(r[2]) for r in psql_rows(
        "SELECT prod_date::text, plant_key, pr FROM daily_production"
        f" WHERE prod_date > current_date - {window_days};")
        if len(r) >= 3}
    values = []
    for r in temps:
        if len(r) < 3:
            continue
        d, pk, t_eff = r[0], r[1], _f(r[2])
        v = P.pr_stc(prs.get((pk, d)), t_eff, gamma_by_plant.get(pk))
        if v is not None:
            values.append(f"({_txt(pk)}, DATE '{d}', {v})")
    if not values or dry_run:
        LOG.info("PR_STC: %d plant-day(s) computable (dry_run=%s)",
                 len(values), dry_run)
        return 0
    psql_exec(
        "UPDATE daily_production dp SET pr_stc = v.val"
        " FROM (VALUES " + ", ".join(values) +
        ") AS v(pk, d, val)"
        " WHERE dp.plant_key = v.pk AND dp.prod_date = v.d"
        " AND (dp.pr_stc IS DISTINCT FROM v.val);")
    LOG.info("PR_STC stamped for %d plant-day(s)", len(values))
    return len(values)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="nightly counter snapshot "
                                     "+ daily reconciliation")
    parser.add_argument("--date", default=None,
                        help="snapshot date ISO (default: today MX)")
    parser.add_argument("--days-back", type=int, default=3,
                        help="re-reconcile this many trailing days")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-snapshot", action="store_true",
                        help="only recompute reconciliation_daily")
    parser.add_argument("--retry-days", type=int, default=R.RETRY_DAYS,
                        help="re-fetch the vendor's day for open plant-days"
                             " that still reconcile badly (0 = off)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: "
                               "%(message)s")
    if not pg_mirror.enabled():
        LOG.info("ARGIA_PG_MIRROR not enabled - nothing to do here")
        return 0

    try:
        portfolio = load_portfolio(open_sheets())   # v199
    except Exception as e:  # noqa: BLE001
        LOG.error("bootstrap failed: %s", e)
        return 1
    active = portfolio.active_plants()
    brand_by_plant = {p.plant_key: p.brand.upper() for p in active}
    snap_date = args.date or _today_mx().isoformat()

    if not args.skip_snapshot:
        snaps = []
        snaps += snap_growatt(
            [p for p in active if p.brand.upper() == "GROWATT"], snap_date)
        snaps += snap_huawei(
            [p for p in active if p.brand.upper() == "HUAWEI"], snap_date)
        snaps += snap_solaredge(SED.counter_plants(          # v358: no calls for a dormant plant
            [p for p in active if p.brand.upper() == "SOLAREDGE"], SED.alive), snap_date)
        for s in snaps:
            LOG.info("snapshot %s %s: day=%s month=%s lifetime=%s %s",
                     s.plant_key, s.vendor, s.daily_kwh, s.monthly_kwh,
                     s.lifetime_kwh, s.note)
        sql = C.build_snapshot_upsert_sql(snaps)
        if sql and not args.dry_run:
            psql_exec(sql)
            LOG.info("stored %d counter snapshots for %s", len(snaps),
                     snap_date)

    base = dt.date.fromisoformat(snap_date)
    total = 0
    dates = recon_dates(base, args.days_back, now_mx().hour)
    frozen = closed_plant_months(dates)
    for d in dates:
        total += reconcile_day(d, brand_by_plant, args.dry_run, frozen=frozen,
                               kwp_by_plant={p.plant_key: getattr(p, "kwp_dc", None) for p in active})

    # v212: go back over the open window and re-fetch what the vendor
    # has for the days that still reconcile badly because of our gap
    if args.retry_days > 0:
        try:
            total += retry_pass(active, portfolio, brand_by_plant,
                                _today_mx(), args.retry_days, args.dry_run)
        except Exception as e:  # noqa: BLE001
            LOG.warning("retry pass failed (recon unaffected): %s", e)

    # Re-derive pr on the days the self-heal corrected: the stamped PR
    # still reflected the undercounted interval energy (2026-08-27
    # finding). Implausible results (>1.05: broken irradiance) go NULL.
    if not args.dry_run:
        try:
            psql_exec(B.build_pr_resync_sql())
        except RuntimeError as e:
            LOG.warning("pr resync failed (recon unaffected): %s", e)
        # Billable follows the same rule: a healed energy_kwh must lift
        # billable_kwh with it, or the invoice bills the undercount
        # (2026-09-01 August-close finding, ~39,600 MXN at stake).
        try:
            psql_exec(B.build_billable_resync_sql())
        except RuntimeError as e:
            LOG.warning("billable resync failed (recon unaffected): %s", e)
        # v342: compensated energy follows the maintenance events on any day of
        # the open months - AFTER the resync, so a heal can never wipe it
        try:
            from argia.maintenance import deemed_sync as DS
            ppa = [p.plant_key for p in portfolio.financial_plants()]
            for ym in DS.recent_months(base):
                r = DS.sync_month(ym, ppa, apply=True)
                LOG.info("deemed sync %s: %d day(s) updated, %d invoiced plant-month(s) pending re-issue",
                         ym, len(r["applied"]), len(r["pending_invoiced"]))
        except Exception as e:  # noqa: BLE001
            LOG.warning("deemed sync failed (recon unaffected): %s", e)

    # v341: month to date - the three ledgers must agree every night, not on the 1st
    if dates:
        try:
            n = month_to_date(dt.date.fromisoformat(dates[0]),
                              [p.plant_key for p in portfolio.financial_plants()], args.dry_run)
            LOG.info("month to date: %d PPA plant(s) need a look", n)
        except Exception as e:  # noqa: BLE001
            LOG.warning("month-to-date check failed (recon unaffected): %s", e)

    # AGS-701 R2: weather-normalized PR_STC wherever module temperature
    # was measured (whole telemetry window - heals late KPI arrivals)
    gamma_by_plant = {p.plant_key: p.gamma_pmax for p in active}
    try:
        stamp_pr_stc(gamma_by_plant, dry_run=args.dry_run)
    except Exception as e:  # noqa: BLE001
        LOG.warning("PR_STC stamping failed (recon unaffected): %s", e)

    LOG.info("DONE: reconciliation rows upserted=%d dry_run=%s",
             total, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
