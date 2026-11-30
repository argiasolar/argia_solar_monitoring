#!/usr/bin/env python3
"""v403: put back days the self-heal raised to an impossible vendor figure.

Teneria Panamericana (GTO3, 960 kWp), 26, 28 and 29 Nov 2026: the Growatt plant daily said 20,064 /
20,674 / 19,427 kWh (about 21 kWh/kWp - no plant makes more than 8) while the six inverters' own counters
said 1,099 / 1,799 / 721 kWh. The v339 rule ("the vendor plant daily wins when higher") raised
daily_production to the vendor figure, and the loss engine, using Teneria as Taigene's peer, booked
Taigene MXN 101,746 of losses that never happened. From v403 the reconciliation never takes such a
figure (argia.recon.engine.implausible_vendor) and the loss engine never uses such a day; this one-off
sets the days already stored back to the inverter counters. The self-heal never lowers a value, which is
why this needs its own, guarded step:

* only days above MAX_DAILY_YIELD_KWH_KWP, only where the inverter counters exist and are plausible;
* never in a closed month;
* the UPDATE re-checks the stored value (a concurrent change is left alone);
* billable_kwh drops by the same amount where it had been lifted with the energy (deemed energy kept);
* pr is blanked (it was stamped from the impossible energy; the next KPI pass re-derives it).

    PYTHONPATH=. python scripts/implausible_day_fix.py --from 2026-11-01            # report only
    PYTHONPATH=. python scripts/implausible_day_fix.py --from 2026-11-01 --apply
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
from typing import Dict, List, Optional, Sequence, Tuple

from argia.recon import engine as E

LOG = logging.getLogger("argia.implausible_day_fix")


def _f(s) -> Optional[float]:
    try:
        return float(s) if s not in ("", None) else None
    except ValueError:
        return None


Row = Tuple[str, str, Optional[float], Optional[float], Optional[float], Optional[float], bool]


def plan(rows: Sequence[Row]) -> List[Dict]:
    """rows: (plant, date_iso, kwp, stored energy_kwh, billable_kwh, inverter counters kWh, month closed)
    -> the corrections. Pure."""
    out = []
    for pk, d, kwp, stored, billable, inv, closed in rows:
        if not E.implausible_vendor(stored, kwp):
            continue
        if inv is None or inv < 0 or E.implausible_vendor(inv, kwp):
            out.append({"plant_key": pk, "date": d, "stored": stored, "new": None, "skip": "no plausible counters"})
            continue
        if closed:
            out.append({"plant_key": pk, "date": d, "stored": stored, "new": inv, "skip": "month closed"})
            continue
        out.append({"plant_key": pk, "date": d, "stored": stored, "new": round(inv, 3), "billable": billable,
                    "skip": None})
    return out


def _txt(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def fix_sql(c: Dict) -> str:
    """One guarded UPDATE: only while the stored value is still the impossible one."""
    old, new = float(c["stored"]), float(c["new"])
    note = (f" | v403: {old:.1f} kWh was an impossible vendor plant daily ({E.MAX_DAILY_YIELD_KWH_KWP:g} kWh/kWp max)"
            f" - set to the inverter counters {new:.1f} kWh")
    return ("UPDATE daily_production SET"
            f" billable_kwh = CASE WHEN billable_kwh >= {old:.3f} THEN round(billable_kwh - {old - new:.3f}, 3)"
            " ELSE billable_kwh END,"
            f" energy_kwh = {new:.3f}, pr = NULL,"
            f" status_note = trim(coalesce(status_note, '') || {_txt(note)})"
            f" WHERE plant_key = {_txt(c['plant_key'])} AND prod_date = DATE '{c['date']}'"
            f" AND energy_kwh = {old:.3f};")


def gather(d0: dt.date, d1: dt.date) -> List[Row]:
    from argia.store.pgq import psql_rows
    rows = psql_rows(
        "SELECT d.plant_key, d.prod_date::text, p.kwp_dc, d.energy_kwh, d.billable_kwh, r.interval_kwh,"
        " EXISTS (SELECT 1 FROM reconciliation_monthly m WHERE m.plant_key = d.plant_key AND m.closed_at IS NOT NULL"
        "         AND m.ref_month = date_trunc('month', d.prod_date)::date)"
        " FROM daily_production d JOIN plant p USING (plant_key)"
        " LEFT JOIN reconciliation_daily r ON r.plant_key = d.plant_key AND r.prod_date = d.prod_date"
        f" WHERE d.prod_date BETWEEN DATE '{d0}' AND DATE '{d1}' AND p.kwp_dc > 0"
        f" AND d.energy_kwh / p.kwp_dc > {E.MAX_DAILY_YIELD_KWH_KWP} ORDER BY 2, 1;")
    return [(r[0], r[1], _f(r[2]), _f(r[3]), _f(r[4]), _f(r[5]), r[6] == "t") for r in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="d0", required=True)
    ap.add_argument("--to", dest="d1", default=None)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    d0 = dt.date.fromisoformat(a.d0)
    d1 = dt.date.fromisoformat(a.d1) if a.d1 else dt.date.today()
    todo = plan(gather(d0, d1))
    for c in todo:
        print(f"{c['plant_key']} {c['date']}: stored {c['stored']:.1f} kWh -> "
              f"{'-' if c['new'] is None else format(c['new'], '.1f')} kWh"
              f"{'  SKIPPED: ' + c['skip'] if c['skip'] else ''}")
    fixes = [c for c in todo if not c["skip"]]
    print(f"{len(fixes)} day(s) to correct, {len(todo) - len(fixes)} skipped")
    if a.apply and fixes:
        from argia.store.pgq import psql_exec
        psql_exec("BEGIN;\n" + "\n".join(fix_sql(c) for c in fixes) + "\nCOMMIT;")
        print("applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
