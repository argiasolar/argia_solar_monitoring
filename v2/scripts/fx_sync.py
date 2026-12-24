#!/usr/bin/env python3
"""v426 - Banxico's official MXN/USD FIX into fx_rate, and from there into every USD loan month.

    fx_sync.py                 # dry run: fetch, say what would change
    fx_sync.py --apply         # store the days, set the rates (argia-fx.timer, daily 18:40 MX)
    fx_sync.py --history       # read Banxico's full history page (first run, or after a long stop)

The rule is in argia/finance/fx.py: closed month = average FIX, current month = average so far, future
months = latest FIX. loan_schedule.payment_ccy (what the bank charges, in USD) never changes here; xr,
payment_mxn and due_after_mxn follow the rate, and the financial report values the LaaS fees with the same xr.
A change to a closed month is written to finance_audit; the daily move of current and future months is not (the
values behind it are in fx_rate).

A page that cannot be read or does not look right changes nothing and exits 2; the last good rates stay.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Mapping, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from argia.core.time_utils import MX_TZ           # noqa: E402
from argia.finance import fx as FX                # noqa: E402
from argia.store.pgq import psql_exec, psql_rows  # noqa: E402

TRIES, WAITS_S, SLEEP = 3, (10, 30), time.sleep
USER = "argia-fx"
USD_ROWS = "loan_id IN (SELECT loan_id FROM loan WHERE currency = 'USD')"


def fetch(url: str, timeout: float = 60.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "ARGIA-portal/1 (daily exchange rate)"})
    for i in range(TRIES):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("latin-1")
        except OSError:
            if i == TRIES - 1:
                raise
            SLEEP(WAITS_S[i])
    return ""


def month_now() -> str:
    return dt.datetime.now(MX_TZ).strftime("%Y-%m")


def stored() -> Dict[str, float]:
    return {r[0]: float(r[1]) for r in psql_rows(
        f"SELECT rate_date::text, rate FROM fx_rate WHERE pair = '{FX.PAIR}' AND source = '{FX.SOURCE}';")}


def new_days(have: Mapping[str, float], history: bool) -> Dict[str, float]:
    """The FIX values to look at: the page of the last days, or the history when asked for or when the last
    days do not reach back to the newest stored one (first run, or the job stood still for more than a week)."""
    if not history:
        recent = FX.parse_recent(fetch(FX.URL_RECENT))
        if have and max(have) >= min(recent):
            return recent
    return FX.parse_history(fetch(FX.URL_HISTORY))


def loan_months() -> List[Tuple[str, float]]:
    """(YYYY-MM, stored rate) of every USD loan month."""
    return [(r[0], float(r[1] or 0)) for r in psql_rows(
        "SELECT to_char(ref_month, 'YYYY-MM'), coalesce(xr, 0) FROM loan_schedule"
        f" WHERE {USD_ROWS} ORDER BY 1;")]


def rate_changes(rows: List[Tuple[str, float]], fix: Mapping[str, float]) -> Dict[str, float]:
    """{month: rate} for the months where some loan row holds another rate. Pure."""
    want = {m: FX.rate_for(m, fix) for m in {m for m, _ in rows}}
    return {m: want[m] for m, have in rows if abs(have - want[m]) > 0.00005}


def sql_days(days: Mapping[str, float]) -> str:
    vals = ",\n".join(f"(DATE '{d}', '{FX.PAIR}', {v:.4f}, '{FX.SOURCE}')" for d, v in sorted(days.items()))
    return ("INSERT INTO fx_rate (rate_date, pair, rate, source) VALUES\n" + vals +
            "\nON CONFLICT (rate_date, pair) DO UPDATE SET rate = EXCLUDED.rate, source = EXCLUDED.source;\n")


def sql_loans(changes: Mapping[str, float], this_month: str) -> str:
    """The new rates on every USD loan row of those months; closed months leave an audit row. Pure."""
    vals = ", ".join(f"(DATE '{m}-01', {v:.4f})" for m, v in sorted(changes.items()))
    sql = ("UPDATE loan_schedule s SET due_after_mxn = round(s.due_after_mxn * v.rate / nullif(s.xr, 0), 2),"
           " xr = v.rate, payment_mxn = round(s.payment_ccy * v.rate, 2)"
           f" FROM (VALUES {vals}) AS v(m, rate)"
           f" WHERE s.ref_month = v.m AND s.{USD_ROWS}"
           " AND s.xr IS DISTINCT FROM v.rate;\n")
    closed = {m: v for m, v in changes.items() if m < this_month}
    if closed:
        ms = sorted(closed)
        what = ", ".join(f"{m} {closed[m]:.4f}" for m in ms) if len(ms) <= 6 else f"{len(ms)} months {ms[0]} to {ms[-1]}"
        sql += ("INSERT INTO finance_audit (username, action, detail) VALUES "
                f"('{USER}', 'fx', 'Banxico FIX monthly average on every USD loan month: {what}');\n")
    return sql


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--history", action="store_true")
    a = ap.parse_args(argv)
    have = stored()
    try:
        days = new_days(have, a.history)
    except (OSError, FX.BadPage) as e:
        print(f"FAILED: Banxico not read, nothing changed ({type(e).__name__}: {e})")
        return 2
    fresh = {d: v for d, v in days.items() if have.get(d) != v}
    fix = {**have, **days}
    this_month = month_now()
    changes = rate_changes(loan_months(), fix)
    d, v = FX.latest(fix)
    print(f"Banxico FIX {d} = {v:.4f}; {len(fresh)} new day(s), {len(changes)} loan month(s) to update; "
          f"{this_month} = {FX.rate_for(this_month, fix):.4f}")
    if not a.apply:
        print("DRY RUN: nothing written")
        return 0
    if fresh or changes:
        psql_exec("BEGIN;\n" + (sql_days(fresh) if fresh else "") +
                  (sql_loans(changes, this_month) if changes else "") + "COMMIT;\n")
    left = rate_changes(loan_months(), fix)
    print("stored; every USD loan month holds its rate" if not left else f"NOT STORED: {len(left)} month(s) differ")
    return 0 if not left else 1


if __name__ == "__main__":
    sys.exit(main())
