#!/usr/bin/env python3
"""Load a bank amortization table ("Amortizaciones Futuras", Banco del Bajio Sistema de Cartera) as a new loan (v422).

Tomasz, 23 Dec 2026: "pirelli bank loan extension please match the numbers - I want to have financing report
reflecting correct loan". The table comes as a PDF; its text (``pdftotext -layout``) is the input.

    bank_schedule.py TABLE.txt --loan-id LGTO1-L2 --plant LGTO1 --project "..." --xr 17.98     # dry run
    ... --apply                                                                                  # writes + audit

What it writes: one ``loan`` row and one ``loan_schedule`` row per calendar month (the table's primary key is
loan + month): payment in the loan currency (amortization + interest + insurance + VAT on interest),
payment_mxn = payment x xr, due_after_mxn = principal still owed after that month x xr. Two bank installments
in the same month (Bajio's last one is due on the maturity day) become one row with both payments; the row
carries the higher installment number. The total, first and last month of the loan are derived from the
schedule (the loans doctrine: never store what can be derived).

Checks before anything is written (all at once): every row's payment = its parts; installments numbered
1..n without gaps; amortizations add up to the credit amount; the loan id is new. Dry run by default; one
transaction; a finance_audit row says what was loaded and from which credit.

v423 (Tomasz, 23 Dec 2026: "make sure the sums ... are matching the contracts and loans and bank
expectations"): MXN credits (``--currency MXN``: payment_mxn is the bank's figure, no FX columns, exactly like
the loans migrated from v1); a printout made after the first installments were paid starts at #k - those
earlier installments are given with ``--prior YYYY-MM=PAYMENT`` (interest only, said in the audit row); the
loan's total is the bank's installment count (the highest number), not the row count (two installments in
one month are one row: Pirelli's credit has 72 installments in 71 months).
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

ACTION = "loan_load"
_ROW = re.compile(r"^\s*(\d+)\s+(\d{2}/\d{2}/\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+"
                  r"([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*$")


class Invalid(ValueError):
    """The table does not add up, or the loan cannot be loaded as asked."""


@dataclass(frozen=True)
class Installment:
    no: int
    date: dt.date
    amortization: float
    refinanced: float
    interest: float
    insurance: float
    vat: float
    payment: float
    prepayment: float


def _n(s: str) -> float:
    return float(s.replace(",", ""))


def _d(s: str) -> dt.date:
    return dt.datetime.strptime(s, "%d/%m/%y").date()


def parse(text: str) -> Tuple[Dict[str, str], List[Installment]]:
    """(header, installments) from the table's ``pdftotext -layout`` text. Pure."""
    head = {}
    for key, rx in (("credit", r"Cr[eé]dito\s+(\d+)"), ("opened", r"Fecha de Alta\s+(\d{2}/\d{2}/\d{2})"),
                    ("maturity", r"F\. Vencimiento\s+(\d{2}/\d{2}/\d{2})"), ("currency", r"Moneda\s+(\S.*?)\s*$"),
                    ("amount", r"^\s*([\d,]+\.\d{2})\s*$")):
        m = re.search(rx, text, flags=re.M)
        if m:
            head[key] = m.group(1).strip()
    rows = []
    for ln in text.splitlines():
        m = _ROW.match(ln)
        if m:
            g = m.groups()
            rows.append(Installment(int(g[0]), _d(g[1]), *(_n(x) for x in g[2:])))
    return head, rows


def validate(head: Dict[str, str], rows: List[Installment], tol: float = 0.011) -> float:
    """The credit amount; raises Invalid listing every problem. Pure."""
    problems = []
    if not rows:
        raise Invalid("no installment rows found")
    if "amount" not in head:
        problems.append("credit amount not found in the header")
    start = rows[0].no
    if start < 1 or [r.no for r in rows] != list(range(start, start + len(rows))):
        problems.append("installments are not numbered k..n without gaps")
    for r in rows:
        parts = r.amortization + r.interest + r.insurance + r.vat
        if abs(parts - r.payment) > tol:
            problems.append(f"#{r.no}: payment {r.payment:,.2f} != parts {parts:,.2f}")
        if r.refinanced or r.prepayment:
            problems.append(f"#{r.no}: refinanced / prepayment not supported")
    if [r.date for r in rows] != sorted(r.date for r in rows):
        problems.append("dates are not in order")
    amount = _n(head["amount"]) if "amount" in head else 0.0
    if amount and abs(sum(r.amortization for r in rows) - amount) > tol:
        problems.append(f"amortizations add up to {sum(r.amortization for r in rows):,.2f}, credit is {amount:,.2f}")
    if problems:
        raise Invalid("; ".join(problems))
    return amount


@dataclass(frozen=True)
class MonthRow:
    ref_month: str            # YYYY-MM
    installment_no: int
    payment_ccy: float
    balance_after_ccy: float
    parts: Tuple[int, ...]


def months(rows: List[Installment], amount: float) -> List[MonthRow]:
    """One row per calendar month: payments added up, principal still owed after the month. Pure."""
    by: Dict[str, List[Installment]] = {}
    for r in rows:
        by.setdefault(r.date.strftime("%Y-%m"), []).append(r)
    out, owed = [], amount
    for ym in sorted(by):
        rs = by[ym]
        owed -= sum(r.amortization for r in rs)
        out.append(MonthRow(ym, max(r.no for r in rs), round(sum(r.payment for r in rs), 2),
                            round(max(owed, 0.0), 2), tuple(r.no for r in rs)))
    return out


def with_prior(rows: List[MonthRow], prior: List[Tuple[str, float]], amount: float) -> List[MonthRow]:
    """v423: installments the printout no longer shows (paid before it was printed) put in front, numbered
    1..k-1, interest only (nothing owed was repaid yet). Refuses if they do not fit in front. Pure."""
    if not prior:
        return rows
    first_no = min(rows[0].parts)
    if len(prior) != first_no - 1:
        raise Invalid(f"the table starts at #{first_no}: give exactly {first_no - 1} earlier installment(s)")
    if [m for m, _ in prior] != sorted(m for m, _ in prior) or prior[-1][0] >= rows[0].ref_month:
        raise Invalid("earlier installments must be in order and before the table's first month")
    return [MonthRow(m, i + 1, round(p, 2), round(amount, 2), (i + 1,)) for i, (m, p) in enumerate(prior)] + rows


def sql_load(loan_id: str, plant: str, project: str, bank: str, currency: str, amount: float, xr: float,
             rows: List[MonthRow], credit: str, user: str, note: str = "") -> str:
    """One transaction: the loan, its months, the derived span, an audit row. Pure.
    MXN credits store the bank's figure in payment_mxn and leave payment_ccy / xr empty (as v1 did)."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    mxn = currency.upper() == "MXN"
    if mxn:
        xr = 1.0
    vals = ",\n".join(f"({q(loan_id)}, DATE '{r.ref_month}-01', {r.installment_no}, {r.payment_ccy * xr:.2f}, "
                      + ("NULL, NULL, " if mxn else f"{r.payment_ccy:.2f}, {xr:.4f}, ")
                      + f"{r.balance_after_ccy * xr:.2f})" for r in rows)
    detail = (f"BanBajio credit {credit}: {currency} {amount:,.2f}, {len(rows)} months {rows[0].ref_month} to "
              f"{rows[-1].ref_month}, total paid {sum(r.payment_ccy for r in rows):,.2f} {currency}"
              + ("" if mxn else f", xr {xr:.4f}") + (f"; {note}" if note else ""))
    return ("BEGIN;\n"
            f"INSERT INTO loan (loan_id, plant_key, project_name, bank, currency, principal_mxn, total_installments,"
            f" first_month, last_month) VALUES ({q(loan_id)}, {q(plant)}, {q(project)}, {q(bank)}, {q(currency)},"
            f" {amount * xr:.2f}, {len(rows)}, DATE '{rows[0].ref_month}-01', DATE '{rows[-1].ref_month}-01');\n"
            "INSERT INTO loan_schedule (loan_id, ref_month, installment_no, payment_mxn, payment_ccy, xr,"
            " due_after_mxn) VALUES\n" + vals + ";\n"
            f"UPDATE loan SET total_installments = s.n, first_month = s.f, last_month = s.l FROM (SELECT max(installment_no) AS n,"
            f" min(ref_month) AS f, max(ref_month) AS l FROM loan_schedule WHERE loan_id = {q(loan_id)}) s"
            f" WHERE loan.loan_id = {q(loan_id)};\n"
            "INSERT INTO finance_audit (username, plant_key, loan_id, action, detail) VALUES "
            f"({q(user)}, {q(plant)}, {q(loan_id)}, {q(ACTION)}, {q(detail)});\n"
            "COMMIT;\n")


def _psql(sql: str) -> List[List[str]]:
    r = subprocess.run(["psql", "-X", "-q", "-d", os.environ.get("PGDATABASE", "argia_mont"), "-v", "ON_ERROR_STOP=1",
                        "-A", "-t", "-F", "\t", "-c", sql], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"psql failed: {r.stderr[-400:]}")
    return [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("table", help="pdftotext -layout text of the bank table")
    ap.add_argument("--loan-id", required=True)
    ap.add_argument("--plant", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--bank", default="BanBajio")
    ap.add_argument("--currency", default="USD")
    ap.add_argument("--xr", type=float, default=0.0, help="MXN per unit of the loan currency (projection); "
                    "required unless --currency MXN")
    ap.add_argument("--prior", action="append", default=[], metavar="YYYY-MM=PAYMENT",
                    help="an installment paid before the printout (interest only); repeat in order")
    ap.add_argument("--user", default="argia-v423")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if a.currency.upper() != "MXN" and a.xr <= 0:
        raise Invalid("--xr is required for a foreign-currency credit")
    if a.currency.upper() == "MXN":
        a.xr = 1.0
    head, rows = parse(open(a.table, encoding="utf-8").read())
    amount = validate(head, rows)
    prior = []
    for p_ in a.prior:
        m_, _, v_ = p_.partition("=")
        if not re.fullmatch(r"\d{4}-\d{2}", m_):
            raise Invalid(f"--prior {p_!r}: expected YYYY-MM=PAYMENT")
        prior.append((m_, _n(v_)))
    ms = with_prior(months(rows, amount), prior, amount)
    note = (f"{len(prior)} earlier installment(s) not on the printout entered by hand: "
            + ", ".join(f"{m_} {v_:,.2f}" for m_, v_ in prior)) if prior else ""
    print(f"credit {head.get('credit')} opened {head.get('opened')} maturity {head.get('maturity')}: "
          f"{a.currency} {amount:,.2f}, {len(rows)} installments in {len(ms)} months "
          f"({ms[0].ref_month} to {ms[-1].ref_month}), interest {sum(r.interest for r in rows):,.2f}, "
          f"paid in all {sum(r.payment for r in rows):,.2f}")
    for m in ms:
        if len(m.parts) > 1:
            print(f"  {m.ref_month}: installments {', '.join(map(str, m.parts))} in one month -> one row "
                  f"{m.payment_ccy:,.2f}")
    for m in ms[:3] + ms[-2:]:
        print(f"  {m.ref_month} #{m.installment_no}: {m.payment_ccy:,.2f} {a.currency} = "
              f"{m.payment_ccy * a.xr:,.2f} MXN, owed after {m.balance_after_ccy:,.2f}")
    if _psql(f"SELECT count(*) FROM loan WHERE loan_id = '{a.loan_id}';")[0][0] != "0":
        raise Invalid(f"loan {a.loan_id} already exists - nothing done")
    if not a.apply:
        print("DRY RUN: nothing written")
        return 0
    _psql(sql_load(a.loan_id, a.plant, a.project, a.bank, a.currency, amount, a.xr, ms, head.get("credit", "?"),
                   a.user, note))
    col = "payment_mxn" if a.currency.upper() == "MXN" else "payment_ccy"
    back = _psql(f"SELECT count(*), sum({col}) FROM loan_schedule WHERE loan_id = '{a.loan_id}';")[0]
    ok = int(back[0]) == len(ms) and abs(float(back[1]) - sum(m.payment_ccy for m in ms)) < 0.05
    print(f"written: {back[0]} months, {float(back[1]):,.2f} {a.currency}; read back "
          + ("matches the table" if ok else "DOES NOT MATCH"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Invalid as e:
        print(f"REFUSED: {e}")
        sys.exit(2)
