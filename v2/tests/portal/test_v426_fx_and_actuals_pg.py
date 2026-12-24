"""v426 - the daily rate job and the loan tool against a real (throwaway) PostgreSQL, invented loans."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
for d in ("scripts", "tools"):
    sys.path.insert(0, str(V2 / d))
import fx_sync as S          # noqa: E402
import loan_actuals as A     # noqa: E402
from tests.unit.test_v426_fx_and_loan_actuals import credit, history, recent   # noqa: E402

SETUP = """
INSERT INTO loan (loan_id, plant_key, currency) VALUES ('U-L1', 'GTO1', 'USD'), ('M-L1', 'GTO1', 'MXN');
INSERT INTO loan_schedule VALUES ('U-L1','2030-11-01',1,1798,100,17.98,3596), ('U-L1','2030-12-01',2,1798,100,17.98,1798),
 ('U-L1','2031-01-01',3,1798,100,17.98,0),
 ('M-L1','2030-01-01',1,9,NULL,NULL,0), ('M-L1','2030-03-01',2,9,NULL,NULL,0), ('M-L1','2030-04-01',3,9,NULL,NULL,0);
INSERT INTO fx_rate VALUES ('2030-11-28','USD/MXN',18.42,'demo') ON CONFLICT DO NOTHING;
"""


@pytest.fixture
def db(fresh_db, psql, monkeypatch):
    for k in ("PATH", "PGHOST", "PGPORT", "PGUSER"):
        monkeypatch.setenv(k, fresh_db[k])
    psql(SETUP)
    monkeypatch.setattr(S, "SLEEP", lambda s: None)
    monkeypatch.setattr(S, "month_now", lambda: "2030-12")
    return psql


def pages(monkeypatch, r=None, h=None):
    seen = []

    def fake(url, timeout=0):
        seen.append(url)
        page = r if url == S.FX.URL_RECENT else h
        if page is None:
            raise OSError("no answer")
        return page
    monkeypatch.setattr(S, "fetch", fake)
    return seen


U = "SELECT to_char(ref_month,'YYYY-MM'), xr, payment_mxn, payment_ccy, due_after_mxn FROM loan_schedule WHERE loan_id='U-L1' ORDER BY 1"


def test_first_run_reads_the_history_and_prices_every_month(db, monkeypatch, capsys):
    pages(monkeypatch, recent(), history())
    assert S.main([]) == 0 and "DRY RUN" in capsys.readouterr().out
    assert db(U)[0][1] == "17.9800"                                    # a dry run writes nothing
    assert S.main(["--apply"]) == 0
    assert db(U) == [["2030-11", "19.1000", "1910.00", "100.00", "3820.00"], ["2030-12", "19.6000", "1960.00", "100.00", "1960.00"],
                     ["2031-01", "19.7000", "1970.00", "100.00", "0.00"]]
    assert db("SELECT rate, source FROM fx_rate WHERE rate_date='2030-11-28'") == [["19.000000", "banxico"]]
    assert db("SELECT count(*) FROM loan_schedule WHERE loan_id <> 'U-L1' AND xr > 1")[0][0] == "0"     # MXN loans untouched
    n = db("SELECT count(*) FROM finance_audit")[0][0]
    seen = pages(monkeypatch, recent(), None)
    assert S.main(["--apply"]) == 0 and seen == [S.FX.URL_RECENT]      # the next day the short page is enough
    assert db("SELECT count(*) FROM finance_audit")[0][0] == n         # and nothing changed, nothing logged


@pytest.mark.parametrize("r, h", [(None, None), ("<html>Mantenimiento</html>", None)])
def test_banxico_down_changes_nothing_and_says_so(db, monkeypatch, capsys, r, h):
    pages(monkeypatch, recent(), history())
    S.main(["--apply"])
    before = db(U)
    pages(monkeypatch, r, h)
    assert S.main(["--apply"]) == 2 and "nothing changed" in capsys.readouterr().out
    assert db(U) == before


def test_loan_tool_replaces_payments_or_nothing(db, tmp_path, capsys):
    f = tmp_path / "loans.json"
    good = {"loan_id": "M-L1", "currency": "MXN", "credits": [credit()]}
    usd = {"loan_id": "U-L1", "currency": "USD", "credits": [credit(
        amount=300, opened="2030-10-01", schedule=[[1, "2030-11-01", 100], [2, "2030-12-02", 100], [3, "2031-01-02", 100]],
        paid=[[1, "2030-11-01", 103.0]], notice={"2": 102.0})]}
    f.write_text(json.dumps([good, {**usd, "loan_id": "NOPE"}]))
    assert A.main([str(f), "--apply"]) == 2 and "nothing written" in capsys.readouterr().out
    assert db("SELECT sum(payment_mxn) FROM loan_schedule WHERE loan_id='M-L1'") == [["27.00"]]
    f.write_text(json.dumps([good, usd]))
    assert A.main([str(f)]) == 0 and db("SELECT sum(payment_mxn) FROM loan_schedule WHERE loan_id='M-L1'") == [["27.00"]]
    assert A.main([str(f), "--apply"]) == 0
    assert db("SELECT installment_no, payment_mxn, due_after_mxn FROM loan_schedule WHERE loan_id='M-L1' ORDER BY 1") == [
        ["1", "10.00", "1015.00"], ["2", "510.00", "505.00"], ["3", "505.00", "0.00"]]
    assert db("SELECT payment_ccy, payment_mxn FROM loan_schedule WHERE loan_id='U-L1' ORDER BY ref_month")[0] == ["103.00", "1851.94"]
    assert db("SELECT count(*) FROM finance_audit WHERE action='loan_actuals'") == [["2"]]
