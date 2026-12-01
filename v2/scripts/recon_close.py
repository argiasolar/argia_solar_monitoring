"""Monthly reconciliation close (pio06 only). Default: previous month.

Runs on the 1st at 06:10 MX. For every active plant it runs the four
checks (see argia.recon.engine) over the month's nightly counter
snapshots + interval telemetry and writes ``reconciliation_monthly``.

A PASS month auto-closes (closed_by='auto'). REVIEW/FAIL stay OPEN for
a manual close in the portal - and the invoice annex is gated on a
closed month, so nothing mis-reconciled can be invoiced.

A month that was already closed MANUALLY is never overwritten (the
manual decision is the stronger authority); rerunning after new data
refreshes open months only.
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import logging
import os
import sys
from typing import Dict, Optional, Set

from argia.core.config import load_portfolio
from argia.core.sheets import open_sheets
from argia.core.time_utils import MX_TZ
from argia.recon import backfill as B
from argia.recon import engine as E
from argia.recon import month_refresh as MR
from argia.store import pg_mirror
from argia.store.pgq import psql_exec, psql_rows

LOG = logging.getLogger("argia.recon_close")


def _f(s: str) -> Optional[float]:
    try:
        return float(s) if s != "" else None
    except ValueError:
        return None


def _txt(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _num(v: Optional[float]) -> str:
    return "NULL" if v is None else f"{v:.3f}"


def month_inputs(first: dt.date, last: dt.date) -> Dict[str, dict]:
    """Collect per-plant inputs for the close from PG."""
    out: Dict[str, dict] = {}

    def slot(pk: str) -> dict:
        return out.setdefault(pk, {
            "interval_sum": None, "daily_sum": None, "daily_days": 0,
            "monthly": None, "life_start": None, "life_end": None,
            "completeness": None, "ref_sum": None, "ref_days": 0,
            "table_sum": None, "table_days": 0})

    # v206: Σ of the daily references (inverter counters; vendor plant
    # daily only where higher). Rows written before v206 have no
    # reference column - GREATEST of the two sides is the same rule.
    for r in psql_rows(
            "SELECT plant_key, sum(interval_kwh), avg(completeness_pct),"
            " sum(coalesce(reference_kwh, greatest(interval_kwh, vendor_daily_kwh))),"
            " count(*) FILTER (WHERE coalesce(reference_kwh,"
            "   greatest(interval_kwh, vendor_daily_kwh)) IS NOT NULL)"
            " FROM reconciliation_daily"
            f" WHERE prod_date BETWEEN DATE '{first}' AND DATE '{last}'"
            " GROUP BY 1;"):
        s = slot(r[0])
        s["interval_sum"] = _f(r[1])
        s["completeness"] = _f(r[2])
        s["ref_sum"] = _f(r[3]) if len(r) > 3 else None
        s["ref_days"] = int(_f(r[4]) or 0) if len(r) > 4 else 0

    for r in psql_rows(
            "SELECT plant_key, sum(daily_kwh),"
            " count(*) FILTER (WHERE daily_kwh IS NOT NULL)"
            " FROM vendor_counter_snapshot"
            f" WHERE snap_date BETWEEN DATE '{first}' AND DATE '{last}'"
            " GROUP BY 1;"):
        s = slot(r[0])
        s["daily_sum"] = _f(r[1])
        s["daily_days"] = int(_f(r[2]) or 0)

    # Month counter + lifetime endpoint = the LATEST snapshot inside the
    # month; lifetime start = the latest snapshot of the PREVIOUS month.
    for r in psql_rows(
            "SELECT DISTINCT ON (plant_key) plant_key, monthly_kwh,"
            " lifetime_kwh FROM vendor_counter_snapshot"
            f" WHERE snap_date BETWEEN DATE '{first}' AND DATE '{last}'"
            " ORDER BY plant_key, snap_date DESC;"):
        s = slot(r[0])
        s["monthly"] = _f(r[1])
        s["life_end"] = _f(r[2])

    # v341: the daily table the annex shows day by day must add up to the
    # billed month (engine.DAILY_TABLE_TOL_KWH), or the month is not auto-closed
    for r in psql_rows(
            "SELECT plant_key, sum(energy_kwh),"
            " count(DISTINCT prod_date) FILTER (WHERE energy_kwh IS NOT NULL)"
            " FROM daily_production"
            f" WHERE prod_date BETWEEN DATE '{first}' AND DATE '{last}'"
            " GROUP BY 1;"):
        s = slot(r[0])
        s["table_sum"] = _f(r[1])
        s["table_days"] = int(_f(r[2]) or 0)

    prev_first = (first - dt.timedelta(days=1)).replace(day=1)
    for r in psql_rows(
            "SELECT DISTINCT ON (plant_key) plant_key, lifetime_kwh"
            " FROM vendor_counter_snapshot"
            f" WHERE snap_date BETWEEN DATE '{prev_first}'"
            f" AND DATE '{first - dt.timedelta(days=1)}'"
            " ORDER BY plant_key, snap_date DESC;"):
        slot(r[0])["life_start"] = _f(r[1])
    return out


def refresh_huawei(portfolio, first: dt.date, last: dt.date, inputs: Dict[str, dict], skip: Set[str],
                   dry_run: bool, today: Optional[dt.date] = None) -> Dict[str, str]:
    """v406: re-read the Huawei plants' month from the vendor at the close (argia.recon.month_refresh) - the
    23:50 snapshot of the last day misses Huawei's late uploads. Updates ``inputs`` in place, raises the
    daily table (raise-only, not in a dry run) and returns {plant_key: note}. A vendor failure leaves the
    snapshot figures, as before v406."""
    plants = [p for p in portfolio.active_plants()
              if p.brand.upper() == "HUAWEI" and p.plant_key not in skip]
    today = today or dt.datetime.now(MX_TZ).date()
    if not plants:
        return {}
    if not MR.month_after(first, today):
        # v407: only the close in the month right after - re-running an old, invoiced month must never move
        # its days under an invoice that is already out (the October dry run would have raised one)
        LOG.info("%s: not the month right after - no Huawei refresh", first.strftime("%Y-%m"))
        return {}
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import recon_backfill as RB
    import recon_snapshot as RS
    try:
        hist = RB.fetch_huawei(plants, first, last)
    except Exception as e:  # noqa: BLE001
        LOG.warning("huawei month refresh failed (snapshot figures kept): %s", e)
        return {}
    live: Dict[str, tuple] = {}
    try:
        for s in RS.snap_huawei(plants, today.isoformat()):
            live[s.plant_key] = (s.lifetime_kwh, s.monthly_kwh)
    except Exception as e:  # noqa: BLE001
        LOG.warning("huawei live counters failed (snapshot lifetime kept): %s", e)
    stored = RB.stored_kpi(first, last)
    days = (last - first).days + 1
    notes: Dict[str, str] = {}
    raised = False
    for p in plants:
        pk, kwp = p.plant_key, getattr(p, "kwp_dc", None)
        s = inputs.setdefault(pk, {})
        lt, lm = live.get(pk, (None, None))
        r = MR.refresh(days, {d: v for (k, d), v in hist.items() if k == pk},
                       {d: v for (k, d), v in stored.items() if k == pk},
                       s.get("monthly"), s.get("life_end"), lt, lm,
                       B.MIN_RAISE_KWH, lambda v, kwp=kwp: E.implausible_vendor(v, kwp))
        s["monthly"], s["life_end"] = r.monthly, r.life_end
        if r.raises:
            s["table_sum"] = (s.get("table_sum") or 0.0) + sum(v - (k or 0.0) for _d, v, k in r.raises)
            s["table_days"] = s.get("table_days", 0) + sum(1 for _d, _v, k in r.raises if k is None)
            for d, v, k in r.raises:
                LOG.info("%s %s: %s -> %.2f kWh (vendor day)%s", pk, d, k, v, " [dry run]" if dry_run else "")
                if not dry_run:
                    psql_exec(B.build_fix_sql(pk, d, v, k, basis="vendor_plant_daily",
                                              detail="v406 Huawei day at the monthly close"))
                    raised = True
        notes[pk] = r.note
        LOG.info("%s month refresh: %s", pk, r.note)
    if raised:
        psql_exec(B.build_billable_resync_sql())
    return notes


def close_month(ref_month: str, dry_run: bool) -> int:
    first = dt.date.fromisoformat(ref_month + "-01")
    days = calendar.monthrange(first.year, first.month)[1]
    last = first.replace(day=days)

    try:
        portfolio = load_portfolio(open_sheets())   # v199
    except Exception as e:  # noqa: BLE001
        LOG.error("bootstrap failed: %s", e)
        return 0
    inputs = month_inputs(first, last)

    manually_closed = {r[0] for r in psql_rows(
        "SELECT plant_key FROM reconciliation_monthly"
        f" WHERE ref_month = DATE '{first}' AND closed_at IS NOT NULL"
        " AND closed_by <> 'auto';")}
    # v406: a dry run also evaluates the manually closed months (nothing is written) - so a change to the
    # close can be checked against a month that was closed by hand
    try:
        notes = refresh_huawei(portfolio, first, last, inputs, set() if dry_run else manually_closed, dry_run)
    except Exception as e:  # noqa: BLE001
        LOG.warning("huawei month refresh failed (snapshot figures kept): %s", e)
        notes = {}

    n = 0
    for p in portfolio.active_plants():
        pk = p.plant_key
        if pk in manually_closed:
            if not dry_run:
                LOG.info("%s %s: manually closed - untouched", ref_month, pk)
                continue
            LOG.info("%s %s: manually closed - evaluated only (dry run)", ref_month, pk)
        s = inputs.get(pk, {})
        mc = E.monthly_close(
            s.get("interval_sum"), s.get("daily_sum"), s.get("monthly"),
            s.get("life_start"), s.get("life_end"), s.get("completeness"),
            s.get("daily_days", 0), days,
            s.get("ref_sum"), s.get("ref_days", 0),
            daily_table_sum_kwh=s.get("table_sum"),
            daily_table_days=s.get("table_days", 0))
        auto_close = mc.status == E.STATUS_PASS
        note = "; ".join(x for x in (notes.get(pk, ""), mc.note) if x)
        LOG.info("=== %s %s: %s basis=%s billing=%s\n    %s", ref_month, pk,
                 mc.status, mc.billing_basis, mc.billing_kwh, note)
        if dry_run:
            continue
        closed = "now(), 'auto'" if auto_close else "NULL, NULL"
        psql_exec(
            "INSERT INTO reconciliation_monthly (plant_key, ref_month,"
            " interval_sum_kwh, vendor_daily_sum_kwh, vendor_monthly_kwh,"
            " lifetime_delta_kwh, completeness_pct, check1_pct, check2_pct,"
            " check4_pct, billing_kwh, billing_basis, status, note,"
            " closed_at, closed_by) VALUES"
            f" ({_txt(pk)}, DATE '{first}', {_num(mc.interval_sum_kwh)},"
            f" {_num(mc.vendor_daily_sum_kwh)},"
            f" {_num(mc.vendor_monthly_kwh)}, {_num(mc.lifetime_delta_kwh)},"
            f" {_num(mc.completeness_pct)}, {_num(mc.check1_pct)},"
            f" {_num(mc.check2_pct)}, {_num(mc.check4_pct)},"
            f" {_num(mc.billing_kwh)}, {_txt(mc.billing_basis)},"
            f" {_txt(mc.status)}, {_txt(note)}, {closed})"
            " ON CONFLICT (plant_key, ref_month) DO UPDATE SET"
            " interval_sum_kwh=EXCLUDED.interval_sum_kwh,"
            " vendor_daily_sum_kwh=EXCLUDED.vendor_daily_sum_kwh,"
            " vendor_monthly_kwh=EXCLUDED.vendor_monthly_kwh,"
            " lifetime_delta_kwh=EXCLUDED.lifetime_delta_kwh,"
            " completeness_pct=EXCLUDED.completeness_pct,"
            " check1_pct=EXCLUDED.check1_pct,"
            " check2_pct=EXCLUDED.check2_pct,"
            " check4_pct=EXCLUDED.check4_pct,"
            " billing_kwh=EXCLUDED.billing_kwh,"
            " billing_basis=EXCLUDED.billing_basis,"
            " status=EXCLUDED.status, note=EXCLUDED.note,"
            " closed_at=EXCLUDED.closed_at, closed_by=EXCLUDED.closed_by,"
            " checked_at=now();")
        n += 1
    return n


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="monthly reconciliation "
                                     "close")
    parser.add_argument("--month", default=None,
                        help="YYYY-MM (default: previous month, MX)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: "
                               "%(message)s")
    if not pg_mirror.enabled():
        LOG.info("ARGIA_PG_MIRROR not enabled - nothing to do here")
        return 0

    if args.month:
        ref = args.month
    else:
        today = dt.datetime.now(MX_TZ).date()
        prev = today.replace(day=1) - dt.timedelta(days=1)
        ref = prev.strftime("%Y-%m")
    n = close_month(ref, args.dry_run)
    LOG.info("DONE: %s months-rows upserted=%d dry_run=%s", ref, n,
             args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
