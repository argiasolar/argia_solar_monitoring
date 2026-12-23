"""v422 - a bank amortization table loaded as a loan (Tomasz, 23 Dec 2026: Pirelli's new BanBajio credit).

Invented table in the bank's layout; the real one lives only on the server."""
from __future__ import annotations

import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "tools"))
import bank_schedule as B  # noqa: E402

HEAD = """                                  Amortizaciones Futuras
          Crédito 12345678                                                            Elaborado al 16/10/26
         Sucursal 97-demo                                                            Fecha de Alta 01/10/26
          Cliente 1-*DEMO SA DE CV                                                    F. Vencimiento 29/03/27
    Importe del
                1,000.00
       Crédito
          Moneda 2-DOLARES EUA COMPRA DLLS
 No.       Fecha de                                                      IVA de       Importe     Importe
"""
ROWS = [
    "    1       03/11/26              0.00        0.00      10.00   0.00          0.00        10.00        0.00",
    "    2       01/12/26            250.00        0.00       9.00   0.00          0.00       259.00        0.00",
    "    3       04/01/27            250.00        0.00       7.00   0.00          0.00       257.00        0.00",
    "    4       01/03/27            250.00        0.00       5.00   0.00          0.00       255.00        0.00",
    "    5       29/03/27            250.00        0.00       1.00   0.00          0.00       251.00        0.00",
]


def table(rows=ROWS):
    return HEAD + "\n".join(rows) + "\n"


def test_parse_header_and_rows():
    h, rows = B.parse(table())
    assert h["credit"] == "12345678" and h["amount"] == "1,000.00" and h["maturity"] == "29/03/27"
    assert [r.no for r in rows] == [1, 2, 3, 4, 5] and rows[1].payment == 259.0


def test_two_installments_in_one_month_become_one_row():
    h, rows = B.parse(table())
    ms = B.months(rows, B.validate(h, rows))
    assert [m.ref_month for m in ms] == ["2026-11", "2026-12", "2027-01", "2027-03"]
    last = ms[-1]
    assert last.parts == (4, 5) and last.installment_no == 5 and last.payment_ccy == 506.0 and last.balance_after_ccy == 0
    assert ms[0].balance_after_ccy == 1000.0 and ms[1].balance_after_ccy == 750.0


@pytest.mark.parametrize("bad,msg", [
    (ROWS[:4] + [ROWS[4].replace("251.00", "252.00")], "payment 252.00 != parts"),
    (ROWS[:4], "amortizations add up to 750.00"),
    ([ROWS[0], ROWS[2], ROWS[3], ROWS[4]], "not numbered"),
])
def test_tables_that_do_not_add_up_are_refused(bad, msg):
    h, rows = B.parse(table(bad))
    with pytest.raises(B.Invalid, match=msg):
        B.validate(h, rows)


def test_sql_one_transaction_derived_span_and_audit():
    h, rows = B.parse(table())
    ms = B.months(rows, B.validate(h, rows))
    sql = B.sql_load("DEMO1-L2", "DEMO1", "Demo's roof", "BanBajio", "USD", 1000.0, 18.0, ms, "12345678", "argia-v422")
    assert sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;")
    assert "(\'DEMO1-L2\', DATE '2027-03-01', 5, 9108.00, 506.00, 18.0000, 0.00)" in sql
    assert "(\'DEMO1-L2\', DATE '2026-11-01', 1, 180.00, 10.00, 18.0000, 18000.00)" in sql
    assert "18000.00, 4," in sql                                          # principal_mxn, months
    assert "Demo''s roof" in sql and "'loan_load'" in sql and "UPDATE loan SET total_installments = s.n" in sql


def test_dry_run_default():
    src = (V2 / "tools/bank_schedule.py").read_text(encoding="utf-8")
    assert 'add_argument("--apply", action="store_true")' in src and "already exists - nothing done" in src
    assert chr(0x2014) not in src and chr(0x2013) not in src
