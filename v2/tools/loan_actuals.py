#!/usr/bin/env python3
"""v426 - replace a loan's stored installments with what the bank really charged, and re-price the future ones.

Tomasz, 23 Dec 2026: the loans overview from the bank movements ("here is loan overview"). The amortization
tables carry the interest rate of the day they were printed; the rate is variable, so the payments differ.

    loan_actuals.py loans.json             # dry run: checks, totals, old against new
    loan_actuals.py loans.json --apply     # writes, one transaction, one finance_audit row per loan

``loans.json`` (stays on the server) holds one object per loan of the portal:

    {"loan_id": "X1-L1", "currency": "MXN", "share": 1, "from": "2025-01",
     "credits": [{"credit": "123", "amount": 1000, "opened": "2024-12-02", "rate": 0.12,
                  "schedule": [[1, "2025-01-02", 0], [2, "2025-02-03", 500], ...],     # no, date, principal
                  "paid":     [[1, "2025-01-02", 10.33], ...],                          # no, date, total charged
                  "notice":   {"3": 510.2}}]}                                           # announced by the bank

Per installment: paid -> the amount charged; announced -> the bank's amount; later -> the scheduled principal
plus interest on the balance at the current rate (actual days / 360). ``share`` is the part of the credit the
asset carries, ``from`` its first month. Several credits of one loan are added up per month; the row keeps the
first credit's installment number. due_after_mxn = everything still to be paid after the month.

Refused as a whole when anything does not add up: schedule numbers without gaps, principal = credit amount, paid
installments in order from #1, and a paid amount whose implied yearly rate jumps more than MAX_RATE_STEP from
the one before (a charge is missing or doubled).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MAX_RATE_STEP = 0.02
ACTION = "loan_actuals"
Row = Tuple[str, int, float]          # YYYY-MM, installment number, payment in the loan currency


class Invalid(ValueError):
    pass


def credit_rows(c: dict) -> Tuple[List[Tuple[str, int, float, str]], List[str]]:
    """((month, no, payment, kind) per installment, problems). Pure."""
    who, bad = f"credit {c['credit']}", []
    sch = [(int(n), dt.date.fromisoformat(d), float(p)) for n, d, p in c["schedule"]]
    paid = {int(n): (dt.date.fromisoformat(d), float(t)) for n, d, t in c["paid"]}
    notice = {int(n): float(t) for n, t in c.get("notice", {}).items()}
    if [n for n, _, _ in sch] != list(range(1, len(sch) + 1)):
        bad.append(f"{who}: schedule numbers have gaps")
    if abs(sum(p for _, _, p in sch) - float(c["amount"])) > 0.011:
        bad.append(f"{who}: scheduled principal is not the credit amount")
    if sorted(paid) != list(range(1, len(paid) + 1)) or len(paid) != len(c["paid"]):
        bad.append(f"{who}: paid installments are not #1 to #{len(paid)} once each")
    if set(notice) & set(paid):
        bad.append(f"{who}: an announced installment is already paid")
    if not 0.01 <= float(c["rate"]) <= 0.40:
        bad.append(f"{who}: current rate {c['rate']} is not a yearly rate")
    out, bal, prev, last_rate = [], float(c["amount"]), dt.date.fromisoformat(c["opened"]), None
    for n, due, principal in sch:
        day, days = paid[n][0] if n in paid else due, 0
        days = (day - prev).days
        if days <= 0:
            bad.append(f"{who} #{n}: date is not after the one before")
            days = 1
        if n in paid:
            total, kind = paid[n][1], "paid"
            r = (total - principal) / bal / days * 360
            if not 0.01 <= r <= 0.40 or (last_rate is not None and abs(r - last_rate) > MAX_RATE_STEP):
                bad.append(f"{who} #{n}: {total:,.2f} implies {r:.2%} a year"
                           + (f" after {last_rate:.2%}" if last_rate is not None else "") + " - a charge missing or doubled?")
            else:
                last_rate = r
        elif n in notice:
            total, kind = notice[n], "notice"
        else:
            total, kind = round(principal + bal * float(c["rate"]) * days / 360, 2), "projected"
        out.append((due.strftime("%Y-%m"), n, total, kind))
        bal, prev = bal - principal, day
    return out, bad


def loan_rows(loan: dict) -> Tuple[List[Row], Dict[str, int]]:
    """(one row per month, installments per kind); raises Invalid with every problem. Pure."""
    by: Dict[str, list] = {}
    kinds: Dict[str, int] = {}
    problems: List[str] = []
    for i, c in enumerate(loan["credits"]):
        rows, bad = credit_rows(c)
        problems += bad
        for m, n, total, kind in rows:
            if m < loan.get("from", "0000-00"):
                continue
            kinds[kind] = kinds.get(kind, 0) + 1
            e = by.setdefault(m, [None, 0, 0.0])
            if i == 0:
                e[0] = max(e[0] or 0, n)
            e[1] = max(e[1], n)
            e[2] += total
    if problems:
        raise Invalid("; ".join(problems))
    share = float(loan.get("share", 1))
    return [(m, e[0] or e[1], round(e[2] * share, 2)) for m, e in sorted(by.items())], kinds


def sql_replace(loan: dict, rows: List[Row], detail: str, user: str) -> str:
    """UPDATE of every month (the row's own rate values a USD loan); fails if a month is missing. Pure."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    lid, usd = q(loan["loan_id"]), loan["currency"].upper() != "MXN"
    left, vals = sum(r[2] for r in rows), []
    for m, n, pay in rows:
        left = round(left - pay, 2)
        vals.append(f"(DATE '{m}-01', {n}, {pay:.2f}, {max(left, 0):.2f})")
    fx = "s.xr" if usd else "1"
    return ("UPDATE loan_schedule s SET installment_no = v.n,"
            + (" payment_ccy = v.pay," if usd else "")
            + f" payment_mxn = round(v.pay * {fx}, 2), due_after_mxn = round(v.due * {fx}, 2)"
            " FROM (VALUES\n" + ",\n".join(vals) + f") AS v(m, n, pay, due) WHERE s.loan_id = {lid} AND s.ref_month = v.m;\n"
            f"DO $$ BEGIN IF (SELECT count(*) FROM loan_schedule WHERE loan_id = {lid}) <> {len(rows)} OR"
            f" (SELECT sum({'payment_ccy' if usd else 'payment_mxn'}) FROM loan_schedule WHERE loan_id = {lid})"
            f" IS DISTINCT FROM {sum(r[2] for r in rows):.2f} THEN RAISE EXCEPTION 'loan % does not match the file', {lid};"
            " END IF; END $$;\n"
            "INSERT INTO finance_audit (username, plant_key, loan_id, action, detail)"
            f" SELECT {q(user)}, plant_key, loan_id, {q(ACTION)}, {q(detail)} FROM loan WHERE loan_id = {lid};\n")


def main(argv=None) -> int:
    from argia.store.pgq import psql_exec, psql_rows
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file")
    ap.add_argument("--source", default="bank movements", help="said in the audit rows")
    ap.add_argument("--user", default="argia-v426")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    sql, bad = "", []
    for loan in json.loads(Path(a.file).read_text(encoding="utf-8")):
        lid, usd = loan["loan_id"], loan["currency"].upper() != "MXN"
        try:
            rows, kinds = loan_rows(loan)
        except Invalid as e:
            bad.append(f"{lid}: {e}")
            continue
        have = {r[0]: float(r[1]) for r in psql_rows(
            f"SELECT to_char(ref_month, 'YYYY-MM'), {'payment_ccy' if usd else 'payment_mxn'} FROM loan_schedule"
            f" WHERE loan_id = '{lid}' ORDER BY 1;")}
        if set(have) != {m for m, _, _ in rows}:
            bad.append(f"{lid}: months differ from the stored ones: {sorted(set(have) ^ {m for m, _, _ in rows})[:6]}")
            continue
        new = sum(r[2] for r in rows)
        text = (f"{a.source}: {kinds.get('paid', 0)} paid, {kinds.get('notice', 0)} announced by the bank, "
                f"{kinds.get('projected', 0)} projected at the current rate; total {sum(have.values()):,.2f} -> {new:,.2f} {loan['currency']}")
        print(f"{lid:10} {len(rows):3} months; {text}")
        sql += sql_replace(loan, rows, text, a.user)
    if bad:
        print("REFUSED, nothing written:\n  " + "\n  ".join(bad))
        return 2
    if not a.apply:
        print("DRY RUN: nothing written")
        return 0
    psql_exec("BEGIN;\n" + sql + "COMMIT;\n")
    print("written; the database checked every loan against the file")
    return 0


if __name__ == "__main__":
    sys.exit(main())
