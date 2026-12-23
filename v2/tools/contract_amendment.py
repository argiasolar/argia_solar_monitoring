#!/usr/bin/env python3
"""Load a PPA contract amendment (an expansion's yearly energy table) into contract_monthly (v422).

Tomasz, 23 Dec 2026: "please use it on our portal so we have correct number, make sure we start counting
expansion from correct moment in time" - and the moment is "when the numbers started to match the new
contract extension" (Taigene: 4 Aug 2026, the day the plant first produced at its full 839 kWp).

    contract_amendment.py --plant GTO1 --start 2026-08-04 --table 2026:388,2027:386,...   # dry run: prints
    ... --apply --ref "First Amendment 15 Dec 2025"                                        # writes + audit

The expansion's yearly MWh is spread over the months with the ORIGINAL contract's own monthly shape of that
year (the amendment gives yearly figures only). The start month counts from the start day (prorated by day);
months before it are untouched. Tariffs are untouched (the amendment keeps the unit rates). Only
contract_kwh changes - design_kwh (the invoice annex "expectativa") is never touched here.

Safety: dry run by default; refuses when the audit already holds this amendment (no double loading) or when a
year it changes is not a complete 12-month original; one transaction; one finance_audit row per year with
the before and after totals.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import os
import subprocess
import sys
from typing import Dict, List, Tuple

Key = Tuple[int, int]                      # (year, month)
ACTION = "contract_amendment"


class Refused(ValueError):
    """The amendment cannot be loaded as asked."""


def parse_table(text: str) -> Dict[int, float]:
    """'2026:388,2027:386' (MWh) -> {2026: 388000.0, 2027: 386000.0} kWh. Pure."""
    out: Dict[int, float] = {}
    for part in (p.strip() for p in text.split(",") if p.strip()):
        y, v = part.split(":")
        y, v = int(y), float(v)
        if v < 0 or y in out:
            raise Refused(f"bad table entry {part!r}")
        out[y] = v * 1000.0
    if not out:
        raise Refused("empty table")
    return out


def expansion_rows(original: Dict[Key, float], table_kwh: Dict[int, float], start: dt.date) -> Dict[Key, float]:
    """{(year, month): kWh the amendment adds}. Each year's table energy is spread with the original's monthly
    shape of that year; the start month gets the share of its days from ``start`` on; earlier months get
    nothing. A year to change must have all 12 original months. Pure."""
    out: Dict[Key, float] = {}
    for year in sorted(table_kwh):
        if year < start.year:
            continue
        months = [original.get((year, m)) for m in range(1, 13)]
        if any(v is None for v in months):
            raise Refused(f"{year}: the original contract has {sum(v is not None for v in months)} of 12 months")
        annual = float(sum(months))
        if annual <= 0:
            raise Refused(f"{year}: original contract is zero")
        for m in range(1, 13):
            first = dt.date(year, m, 1)
            last = dt.date(year, m, calendar.monthrange(year, m)[1])
            if last < start:
                continue
            share = 1.0 if first >= start else ((last - start).days + 1) / ((last - first).days + 1)
            out[(year, m)] = table_kwh[year] * months[m - 1] / annual * share
    return out


def new_values(original: Dict[Key, float], add: Dict[Key, float]) -> Dict[Key, float]:
    """The contract_kwh to write: original + expansion, rounded to whole kWh like the stored curve. Pure."""
    return {k: float(round(original[k] + v)) for k, v in add.items()}


def sql_apply(plant: str, new: Dict[Key, float], original: Dict[Key, float], start: dt.date, ref: str,
              user: str) -> str:
    """One transaction: every changed month, guarded by its old value, and one audit row per year. Pure."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    lines = ["BEGIN;"]
    for (y, m), v in sorted(new.items()):
        lines.append(f"UPDATE contract_monthly SET contract_kwh = {v:.0f} WHERE plant_key = {q(plant)} AND year = {y}"
                     f" AND month = {m} AND contract_kwh = {original[(y, m)]:.3f};")
    years: Dict[int, List[Key]] = {}
    for k in new:
        years.setdefault(k[0], []).append(k)
    for y, ks in sorted(years.items()):
        before = sum(original.get((y, m), 0.0) for m in range(1, 13))
        after = before + sum(new[k] - original[k] for k in ks)
        detail = (f"{ref}: expansion from {start.isoformat()}; {y} contract {before:,.0f} -> {after:,.0f} kWh "
                  f"(+{after - before:,.0f}, months {min(k[1] for k in ks)}-{max(k[1] for k in ks)})")
        lines.append("INSERT INTO finance_audit (username, plant_key, loan_id, action, detail) VALUES "
                     f"({q(user)}, {q(plant)}, NULL, {q(ACTION)}, {q(detail)});")
    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ database (server only)
def _psql(sql: str) -> List[List[str]]:
    db = os.environ.get("PGDATABASE", "argia_mont")
    r = subprocess.run(["psql", "-X", "-q", "-d", db, "-v", "ON_ERROR_STOP=1", "-A", "-t", "-F", "\t", "-c", sql],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"psql failed: {r.stderr[-400:]}")
    return [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plant", required=True)
    ap.add_argument("--start", required=True, help="first day the expansion counts (YYYY-MM-DD)")
    ap.add_argument("--table", required=True, help="year:MWh,... from the amendment's expansion table")
    ap.add_argument("--ref", default="contract amendment")
    ap.add_argument("--user", default="argia-v422")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    plant = a.plant.upper()
    start = dt.date.fromisoformat(a.start)
    table = parse_table(a.table)
    done = _psql(f"SELECT count(*) FROM finance_audit WHERE plant_key = '{plant}' AND action = '{ACTION}';")
    if int(done[0][0]):
        raise Refused(f"{plant}: an amendment is already loaded (finance_audit action {ACTION}) - nothing done")
    original = {(int(r[0]), int(r[1])): float(r[2]) for r in _psql(
        f"SELECT year, month, contract_kwh FROM contract_monthly WHERE plant_key = '{plant}'"
        " AND contract_kwh IS NOT NULL ORDER BY 1, 2;")}
    years_missing = [y for y in table if y >= start.year and not any(k[0] == y for k in original)]
    add = expansion_rows(original, {y: v for y, v in table.items() if y not in years_missing}, start)
    new = new_values(original, add)
    print(f"{plant}: expansion from {start}, {'APPLY' if a.apply else 'DRY RUN (nothing written)'}")
    print(f"{'year':>5} {'original kWh':>14} {'expansion kWh':>14} {'new kWh':>14}   months changed")
    for y in sorted({k[0] for k in new}):
        before = sum(original[(y, m)] for m in range(1, 13))
        plus = sum(new[k] - original[k] for k in new if k[0] == y)
        ms = sorted(k[1] for k in new if k[0] == y)
        print(f"{y:>5} {before:>14,.0f} {plus:>14,.0f} {before + plus:>14,.0f}   {ms[0]}-{ms[-1]}")
    for y in years_missing:
        print(f"{y:>5}  not loaded: the original contract has no rows for that year")
    if a.apply:
        _psql(sql_apply(plant, new, original, start, a.ref, a.user))
        back = {(int(r[0]), int(r[1])): float(r[2]) for r in _psql(
            f"SELECT year, month, contract_kwh FROM contract_monthly WHERE plant_key = '{plant}';")}
        wrong = [k for k, v in new.items() if abs(back.get(k, -1) - v) > 0.5]
        print(f"written: {len(new)} months, audit rows {len({k[0] for k in new})}; read back: "
              + ("all months as planned" if not wrong else f"MISMATCH in {sorted(wrong)}"))
        return 1 if wrong else 0
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as e:
        print(f"REFUSED: {e}")
        sys.exit(2)
