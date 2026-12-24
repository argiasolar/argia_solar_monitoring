"""v426 - Banxico's FIX for every USD month; loans with the payments the bank really charged.

Tomasz, 23 Dec 2026: "update the exchange rate to whatever value you consider correct ... automatic exchange
rate updates" and the loans overview taken from the bank movements. Invented figures; the pages imitate
Banxico's layout."""
from __future__ import annotations

import copy
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "tools"))
sys.path.insert(0, str(V2 / "scripts"))
import loan_actuals as A                  # noqa: E402
import fx_sync as S                       # noqa: E402
from argia.finance import fx as FX        # noqa: E402

DAYS = [("28/11/2030", "19.0000"), ("29/11/2030", "19.2000"), ("30/11/2030", "N/E"),
        ("02/12/2030", "19.5000"), ("03/12/2030", "19.7000")]


def recent(rows=(("03/12/2030", "19.7000", "19.5000", "19.2000"), ("02/12/2030", "19.5000", "19.2000", "19.0000"),
                 ("01/12/2030", "N/E", "N/E", "19.0000"))):
    body = "".join("<tr class='renglonPar'><td>\r\n  %s\r\n</td><td>\r\n %s\r\n</td><td> %s </td><td> %s </td>"
                   "<!--td> 99.9999 </td--></tr>" % r for r in rows)
    return f"<html><p>Consulta del 24/12/2030</p><table><tr><td>Fecha</td><td>FIX 2/</td></tr>{body}</table></html>"


def history(days=DAYS):
    col = lambda xs: "<table>" + "".join(f"<tr><td>\r\n{x}\r\n</td></tr>" for x in xs) + "</table>"   # noqa: E731
    v = [x for _, x in days]
    return "<td>Fecha</td>" + col([d for d, _ in days]) + col(v) + col(["N/E"] + v[:-1]) + col(["N/E", "N/E"] + v[:-2])


class TestPages:
    def test_recent_takes_the_fix_not_the_later_columns(self):
        assert FX.parse_recent(recent()) == {"2030-12-03": 19.7, "2030-12-02": 19.5}

    def test_history_columns_are_put_back_together(self):
        assert FX.parse_history(history()) == {"2030-11-28": 19.0, "2030-11-29": 19.2, "2030-12-02": 19.5, "2030-12-03": 19.7}

    def test_old_days_are_not_needed_and_not_judged(self):
        old = [("01/08/2008", "9.9705")] + DAYS
        assert min(FX.parse_history(history(old))) == "2030-11-28"

    @pytest.mark.parametrize("page", ["", "<html>Mantenimiento</html>", "<td>03/12/2030</td>"])
    def test_a_page_without_the_table_is_refused(self, page):
        for f in (FX.parse_recent, FX.parse_history):
            with pytest.raises(FX.BadPage):
                f(page)

    def test_a_missing_column_is_refused(self):
        with pytest.raises(FX.BadPage, match="three values per date"):
            FX.parse_history(history().replace("19.7000", ""))

    @pytest.mark.parametrize("bad, why", [("1.9700", "outside"), ("29.7000", "away from")])
    def test_a_slipped_decimal_or_a_jump_is_refused(self, bad, why):
        with pytest.raises(FX.BadPage, match=why):
            FX.parse_history(history(DAYS[:-1] + [("03/12/2030", bad)]))


class TestRule:
    FIX = {"2030-11-28": 19.0, "2030-11-29": 19.2, "2030-12-02": 19.5, "2030-12-03": 19.7}

    def test_closed_current_future(self):
        assert FX.rate_for("2030-11", self.FIX) == 19.1      # average of the month
        assert FX.rate_for("2030-12", self.FIX) == 19.6      # average so far
        assert FX.rate_for("2031-01", self.FIX) == 19.7      # latest
        assert FX.rate_for("2035-06", self.FIX) == 19.7

    def test_first_days_of_a_month_without_a_fix_use_the_latest(self):
        assert FX.rate_for("2030-12", {"2030-11-29": 19.2}) == 19.2

    def test_a_month_before_the_data_is_an_error_not_a_guess(self):
        with pytest.raises(KeyError):
            FX.rate_for("2030-10", self.FIX)

    def test_only_months_with_another_rate_change(self):
        rows = [("2030-11", 19.1), ("2030-11", 17.98), ("2030-12", 19.6), ("2031-01", 17.98)]
        assert S.rate_changes(rows, self.FIX) == {"2030-11": 19.1, "2031-01": 19.7}

    def test_audit_only_for_closed_months(self):
        assert "finance_audit" not in S.sql_loans({"2030-12": 19.6, "2031-01": 19.7}, "2030-12")
        assert "2030-11 19.1000" in S.sql_loans({"2030-11": 19.1, "2030-12": 19.6}, "2030-12")


def credit(**kw):
    c = {"credit": "1", "amount": 1000, "opened": "2030-01-01", "rate": 0.12,
         "schedule": [[1, "2030-01-31", 0], [2, "2030-03-02", 500], [3, "2030-04-01", 500]],
         "paid": [[1, "2030-01-31", 10.0]], "notice": {"2": 510.0}}
    c.update(kw)
    return c


def loan(*credits, **kw):
    return {"loan_id": "X1-L1", "currency": "MXN", "credits": list(credits) or [credit()], **kw}


class TestLoanActuals:
    def test_paid_then_announced_then_projected(self):
        rows, kinds = A.loan_rows(loan())
        # last: 500 principal + 500 x 12 % x 30/360 = 5
        assert rows == [("2030-01", 1, 10.0), ("2030-03", 2, 510.0), ("2030-04", 3, 505.0)]
        assert kinds == {"paid": 1, "notice": 1, "projected": 1}

    def test_half_share_from_a_later_month_keeps_the_bank_numbers(self):
        rows, _ = A.loan_rows(loan(share=0.5, **{"from": "2030-03"}))
        assert rows == [("2030-03", 2, 255.0), ("2030-04", 3, 252.5)]

    def test_two_credits_add_up_under_the_first_ones_number(self):
        b = credit(credit="2", schedule=[[1, "2030-03-05", 0], [2, "2030-04-05", 1000]], paid=[], notice={"1": 20.0},
                   opened="2030-02-03")
        rows, _ = A.loan_rows(loan(credit(), b))
        assert rows[1] == ("2030-03", 2, 530.0) and rows[2][1] == 3

    @pytest.mark.parametrize("change, why", [
        ({"amount": 1100}, "not the credit amount"),
        ({"schedule": [[1, "2030-01-31", 0], [3, "2030-04-01", 1000]]}, "gaps"),
        ({"paid": [[2, "2030-03-02", 510.0]], "notice": {}}, "not #1 to"),
        ({"notice": {"1": 10.0}}, "already paid"),
        ({"rate": 12}, "not a yearly rate"),
        ({"schedule": [[1, "2030-01-31", 0], [2, "2030-01-31", 500], [3, "2030-04-01", 500]]}, "not after"),
    ])
    def test_files_that_do_not_add_up_are_refused(self, change, why):
        with pytest.raises(A.Invalid, match=why):
            A.loan_rows(loan(credit(**change)))

    def test_a_missing_charge_is_caught_by_the_implied_rate(self):
        """The bank file of 23 Dec 2026 had one: three charges in a day, two of them in the sheet."""
        c = credit(paid=[[1, "2030-01-31", 10.0], [2, "2030-03-02", 505.0]], notice={})
        with pytest.raises(A.Invalid, match="charge missing or doubled"):
            A.loan_rows(loan(c))

    def test_sql_checks_itself_and_leaves_a_trail(self):
        rows, _ = A.loan_rows(loan())
        s = A.sql_replace(loan(), rows, "why", "t")
        assert "RAISE EXCEPTION" in s and "finance_audit" in s and "payment_ccy" not in s
        assert "(DATE '2030-04-01', 3, 505.00, 0.00)" in s
        usd = copy.deepcopy(loan(currency="USD"))
        assert "payment_mxn = round(v.pay * s.xr, 2)" in A.sql_replace(usd, rows, "why", "t")


class TestPageAndSetup:
    RG = (V2 / "server/bundle/report_gen.py").read_text(encoding="utf-8")
    SA = (V2 / "server/bundle/setup_app.py").read_text(encoding="utf-8")

    def test_page_says_where_rate_and_payments_come_from(self):
        for s in ("Banxico\\'s official FIX" if "Banxico\\'s official FIX" in self.RG else "Banxico's official FIX", "FIX oficial de Banxico",
                  "what BanBajio really charged", "lo que BanBajío realmente cobró", "a projection, the rates are variable"):
            assert s in self.RG, s
        for gone in ("last known rate 17.98", "about 10% more than what was really paid"):
            assert gone not in self.RG

    def test_nobody_can_type_a_rate_that_the_job_would_overwrite(self):
        assert "/finance/fx" not in self.SA and "Exchange rate: automatic, Banxico FIX (daily)" in self.SA
