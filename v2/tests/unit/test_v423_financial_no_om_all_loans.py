"""v423 - the financial report without O&M, every active loan shown, bank tables loaded as they are.

Tomasz, 23 Dec 2026 (screenshot of /report/financial/): "please remove the O&M costs as they are added
manually without any math behind - make sure the sums and averages are matching the contracts and loans and
bank expectations".

* the page's daily atoms carry revenue and debt service only; net = revenue - debt; DSCR = revenue / debt
  (sum-based, never an average of ratios);
* the loan column shows every credit active in the month of the selected end date with the bank's
  installment count (Pirelli: two credits, the new one has 72 installments in 71 month rows);
* bank_schedule.py loads MXN credits and printouts that start after #1.

All figures are invented; the real tables live only on the server."""
from __future__ import annotations

import ast
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
SRC = (V2 / "server" / "bundle" / "report_gen.py").read_text(encoding="utf-8")
sys.path.insert(0, str(V2 / "tools"))
import bank_schedule as B  # noqa: E402

NODE = shutil.which("node")


# ------------------------------------------------------------------ source: no O&M left on the page
def _fin_body():
    return SRC[SRC.index("def financial_body():"):SRC.index("def landing_page():")]


class TestNoOandM:
    def test_atoms_have_no_om_field(self):
        assert "atoms = []  # [date, asset, actual_rev, expected_rev, debt]" in SRC
        seg = SRC[SRC.index("atoms = []"):SRC.index("sched_no = {}")]
        assert "om" not in re.findall(r"\b\w+\b", seg.split("\n", 1)[1].replace("# ", ""))
        assert "plants[k]['om']" not in SRC

    def test_page_script_never_touches_om(self):
        body = _fin_body()
        assert ".om" not in body and "om:0" not in body
        assert "O&M MXN" not in body and "O&M costs" not in body

    def test_dscr_and_net_are_revenue_over_debt(self):
        body = _fin_body()
        assert "(100*T.exp/T.debt)" in body and "(100*T.act/T.debt)" in body
        assert "fmt(T.act-T.debt)" in body
        assert "pill(p.exp/p.debt)" in body and "pill(T.act/T.debt)" in body

    def test_audit_text_says_why_in_both_languages(self):
        body = _fin_body()
        assert "flat 3,000 MXN per PPA plant" not in body
        assert "No O&M cost:" in body and "Sin costo O&M:" in body
        assert "manual setting, not a calculation" in body
        # the LaaS fee is no longer a hard-coded (stale) number in the text
        assert "15,233 USD" not in body and "26,750 USD" not in body

    def test_print_block_still_landscape(self):
        blk = SRC.split("the mailed PDF is this page printed", 1)[1].split("</style>", 1)[0]
        assert "@page{{size:A4 landscape" in blk and "eight since v423" in blk


# ------------------------------------------------------------------ loan positions (pure function)
def _loan_ns(loans, sched_no):
    tree = ast.parse(SRC)
    wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("loan_positions", "_months")]
    assert len(wanted) == 2
    ns = {"loans": loans, "sched_no": sched_no}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), "rg_loans", "exec"), ns)
    return ns


def _sched(first_ym, first_no, n, skip_last=False):
    y, m = int(first_ym[:4]), int(first_ym[5:])
    out = {}
    for i in range(n):
        out[f"{y:04d}-{m:02d}"] = first_no + i
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if skip_last:                                   # two installments in the last month: one row, higher number
        last = max(out)
        out[last] += 1
    return out


LOANS = {"P": [{"id": "P-L1", "total": 72, "first": "2025-07-01", "last": "2031-06-01"},
               {"id": "P-L2", "total": 71, "first": "2026-11-01", "last": "2032-09-01"}],
         "S": [{"id": "S-L1", "total": 24, "first": "2024-06-01", "last": "2026-05-01"},
               {"id": "S-L3", "total": 84, "first": "2026-06-01", "last": "2032-04-01"}],
         "N": []}
SCHED = {"P-L1": _sched("2025-07", 1, 72), "P-L2": _sched("2026-11", 1, 71, skip_last=True),
         "S-L1": _sched("2024-06", 1, 24), "S-L3": _sched("2026-06", 14, 71)}


class TestLoanPositions:
    def test_two_active_credits_both_shown_with_bank_total(self):
        lp = _loan_ns(LOANS, SCHED)["loan_positions"]
        assert lp("P", "2026-12") == "L1 18/72 · L2 2/72"     # the new credit: 72, not its 71 rows

    def test_single_credit_before_the_second_starts(self):
        lp = _loan_ns(LOANS, SCHED)["loan_positions"]
        assert lp("P", "2026-10") == "16/72"

    def test_finished_credit_drops_out_and_takeover_keeps_bank_numbering(self):
        lp = _loan_ns(LOANS, SCHED)["loan_positions"]
        assert lp("S", "2026-05") == "24/24"
        assert lp("S", "2026-12") == "20/84"                  # bank #20, not row 7

    def test_no_loan_is_a_dash(self):
        ns = _loan_ns(LOANS, SCHED)
        assert ns["loan_positions"]("N", "2026-12") == " - "
        assert ns["loan_positions"]("P", "2025-01") == " - "  # before the first installment

    def test_months_helper_crosses_years(self):
        assert list(_loan_ns(LOANS, SCHED)["_months"]("2026-11", "2027-02")) == [
            "2026-11", "2026-12", "2027-01", "2027-02"]


# ------------------------------------------------------------------ the page's JavaScript, run for real
def _fin_js():
    body = _fin_body()
    seg = body[body.index("const META={meta_js};"):body.index("function preset(w)")]
    # the page is a (non-raw) f-string: un-double the braces and the backslashes as Python would
    return seg.replace("{{", "{").replace("}}", "}").replace("\\\\", "\\")


DOM = r"""
class El{constructor(id){this.id=id;this.textContent='';this._h='';this.value='';}
 set innerHTML(h){this._h=h;this.textContent=h.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim();}
 get innerHTML(){return this._h;}}
const els={};['d0','d1','ndays','hdr_range','k_exp','k_act','k_net','k_de','k_da','tbl_exp','tbl_act','tbl_assets']
 .forEach(i=>els[i]=new El(i));
const document={getElementById:i=>els[i]||null};
const localStorage={getItem:()=>null};
"""


def run_page(meta, atoms, d0, d1, tmp_path):
    js = (DOM + _fin_js().replace("{meta_js}", json.dumps(meta)).replace("{atoms_js}", json.dumps(atoms))
          .replace("{asof}", d1)
          + f"\nels.d0.value='{d0}';els.d1.value='{d1}';compute();\n"
          + "const o={};for(const i in els)o[i]=els[i].textContent;console.log(JSON.stringify(o));")
    p = tmp_path / "fin.js"
    p.write_text(js, encoding="utf-8")
    r = subprocess.run([NODE, str(p)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


META = {"A1": {"name": "Plant A", "type": "PPA", "kwp": 500, "lp": {"2026-11": "5/84", "2026-12": "6/84"}},
        "B1": {"name": "Tenant B", "type": "LaaS", "kwp": None, "lp": {"2026-12": "L1 18/72 · L2 2/72"}}}


def _atoms(days):
    out = []
    for d in days:
        out.append([d, "A1", 1000.0, 1200.0, 800.0])     # act, exp, debt per day
        out.append([d, "B1", 3000.0, 3000.0, 2000.0])
    return out


@pytest.mark.skipif(not NODE, reason="node not available")
class TestPageEngine:
    def test_tiles_are_revenue_minus_debt_and_sum_ratios(self, tmp_path):
        days = [f"2026-12-{i:02d}" for i in range(1, 11)]
        o = run_page(META, _atoms(days), "2026-12-01", "2026-12-10", tmp_path)
        assert o["k_exp"] == "42,000" and o["k_act"] == "40,000"
        assert o["k_net"] == "12,000"                  # 40,000 - 28,000, no O&M deducted
        assert o["k_de"] == "150%" and o["k_da"] == "143%"   # 42/28 and 40/28: sums, not an average
        assert "O&M" not in o["tbl_exp"] and "O&M" not in o["tbl_assets"]
        assert "Net cash after debt service 14,000" in o["tbl_exp"]

    def test_loan_column_follows_the_selected_end_month(self, tmp_path):
        nov = [f"2026-11-{i:02d}" for i in range(20, 31)]
        o = run_page(META, _atoms(nov), "2026-11-20", "2026-11-30", tmp_path)
        assert "5/84" in o["tbl_assets"] and "6/84" not in o["tbl_assets"]
        o = run_page(META, _atoms(nov + ["2026-12-01"]), "2026-11-20", "2026-12-01", tmp_path)
        assert "6/84" in o["tbl_assets"] and "L1 18/72 · L2 2/72" in o["tbl_assets"]

    def test_per_asset_dscr(self, tmp_path):
        days = ["2026-12-01"]
        o = run_page(META, _atoms(days), "2026-12-01", "2026-12-01", tmp_path)
        assert "150% 125%" in o["tbl_assets"]          # Plant A: 1200/800 expected, 1000/800 actual


# ------------------------------------------------------------------ bank_schedule: MXN and late printouts
HEAD = """                                  Amortizaciones Futuras
          Crédito 87654321                                                            Elaborado al 13/07/26
          Cliente 1-*DEMO SA DE CV                                                    F. Vencimiento 03/03/27
    Importe del
                1,200.00
       Crédito
          Moneda 1-MONEDA NACIONAL M.N.
"""
ROWS = [  # printed after #1 was paid: starts at #2
    "    2       03/08/26              0.00        0.00      12.00   0.00          0.00        12.00        0.00",
    "    3       03/09/26            400.00        0.00      11.00   0.00          0.00       411.00        0.00",
    "    4       05/10/26            400.00        0.00       7.00   0.00          0.00       407.00        0.00",
    "    5       03/11/26            400.00        0.00       3.00   0.00          0.00       403.00        0.00",
]


def test_printout_starting_at_k_is_valid():
    h, rows = B.parse(HEAD + "\n".join(ROWS) + "\n")
    assert B.validate(h, rows) == 1200.0 and rows[0].no == 2


def test_gap_in_numbering_still_refused():
    h, rows = B.parse(HEAD + "\n".join([ROWS[0], ROWS[2], ROWS[3]]) + "\n")
    with pytest.raises(B.Invalid, match="k..n"):
        B.validate(h, rows)


def test_prior_installment_goes_in_front_interest_only():
    h, rows = B.parse(HEAD + "\n".join(ROWS) + "\n")
    ms = B.with_prior(B.months(rows, 1200.0), [("2026-07", 11.5)], 1200.0)
    assert [m.ref_month for m in ms] == ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    assert (ms[0].installment_no, ms[0].payment_ccy, ms[0].balance_after_ccy) == (1, 11.5, 1200.0)
    assert ms[-1].installment_no == 5 and ms[-1].balance_after_ccy == 0.0


def test_prior_must_fill_exactly_the_gap_and_come_first():
    h, rows = B.parse(HEAD + "\n".join(ROWS) + "\n")
    ms = B.months(rows, 1200.0)
    with pytest.raises(B.Invalid, match="exactly 1"):
        B.with_prior(ms, [("2026-06", 1.0), ("2026-07", 1.0)], 1200.0)
    with pytest.raises(B.Invalid, match="before the table"):
        B.with_prior(ms, [("2026-08", 1.0)], 1200.0)


def test_mxn_sql_stores_the_bank_figure_without_fx():
    h, rows = B.parse(HEAD + "\n".join(ROWS) + "\n")
    ms = B.with_prior(B.months(rows, 1200.0), [("2026-07", 11.5)], 1200.0)
    sql = B.sql_load("X1-L2", "X1", "Demo", "BanBajio", "MXN", 1200.0, 1.0, ms, "87654321", "t", "1 earlier")
    assert "('X1-L2', DATE '2026-09-01', 3, 411.00, NULL, NULL, 800.00)" in sql
    assert ", xr " not in sql                                   # no FX in the audit text of an MXN credit
    assert "SELECT max(installment_no) AS n" in sql            # bank count, not rows
    assert "1 earlier" in sql and sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;")


def test_usd_sql_unchanged_except_the_total():
    h, rows = B.parse(HEAD.replace("1-MONEDA NACIONAL M.N.", "2-DOLARES") + "\n".join(ROWS) + "\n")
    ms = B.months(rows, 1200.0)
    sql = B.sql_load("X1-L3", "X1", "Demo", "BanBajio", "USD", 1200.0, 18.0, ms, "1", "t")
    assert "('X1-L3', DATE '2026-09-01', 3, 7398.00, 411.00, 18.0000, 14400.00)" in sql
    assert "xr 18.0000" in sql


def test_cli_refuses_usd_without_xr(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text(HEAD + "\n".join(ROWS) + "\n", encoding="utf-8")
    with pytest.raises(B.Invalid, match="--xr"):
        B.main([str(p), "--loan-id", "X", "--plant", "X", "--project", "X", "--currency", "USD"])
