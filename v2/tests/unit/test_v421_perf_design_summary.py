"""v421 - Performance and Design (EPI) pages (Tomasz, 23 Dec 2026).

Performance: PR_STC column removed; PPA and CAPEX each get a summary row above the fleet total;
"Expected kWh" (weather-adjusted: design or kWp x sun x factor) and "Contract kWh" (contract curve for
the same days) side by side, each header carrying a tooltip that says where the number comes from.
Design (EPI): a summary row under the plants. Taigene and the ARGIA Clean designs are data (server-only
file), not code - nothing customer-specific is in the repo or in these tests.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re

import pytest

from tests.unit.test_v242_qa_mirek import MON, _mon_ns

V2 = pathlib.Path(__file__).resolve().parents[2]


def _perf_ns():
    ns = _mon_ns()
    seg = MON[MON.index("def cov_note(cov):"):MON.index("CONTRACT30 = contract_window(")]
    exec(compile(seg, "mon_v421", "exec"), ns)
    return ns


PLANTS = {"DEMO1": {"portfolio": "PPA", "kwp": 200.0, "customer": "Demo Roof"},
          "DEMO2": {"portfolio": "PPA", "kwp": 600.0, "customer": "Demo Big"},
          "DEMO3": {"portfolio": "CAPEX", "kwp": 100.0, "customer": "Demo Capex"}}
PERF = {"DEMO1": {"pr": 0.80, "avail": 1.0, "coverage": 1.0, "prod": 9000.0, "exp": 10000.0},
        "DEMO2": {"pr": 0.70, "avail": 0.98, "coverage": 1.0, "prod": 30000.0, "exp": 30000.0},
        "DEMO3": {"pr": 0.60, "avail": 0.90, "coverage": 0.5, "prod": 2000.0, "exp": 4000.0}}


def _cells(tr):
    return [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr)]


class TestContractWindow:
    def test_monthly_contract_spread_over_the_days(self):
        ns = _perf_ns()
        rows = [("DEMO1", "2026-11-29"), ("DEMO1", "2026-11-30"), ("DEMO1", "2026-12-01")]
        c = {("DEMO1", 2026, 11): 30000.0, ("DEMO1", 2026, 12): 31000.0}
        assert ns["contract_window"](rows, c)["DEMO1"] == pytest.approx(1000.0 * 2 + 1000.0)

    def test_a_day_without_contract_gives_none_never_a_partial_sum(self):
        ns = _perf_ns()
        rows = [("DEMO1", "2026-11-30"), ("DEMO1", "2026-12-01"), ("DEMO3", "2026-12-01")]
        out = ns["contract_window"](rows, {("DEMO1", 2026, 11): 30000.0})
        assert out == {"DEMO1": None, "DEMO3": None}

    def test_bad_rows_are_skipped(self):
        ns = _perf_ns()
        assert ns["contract_window"]([("DEMO1",), ("DEMO1", "not a date")], {}) == {}


class TestPerformanceRows:
    def rows(self, contract30=None):
        ns = _perf_ns()
        con = {"DEMO1": 9500.0, "DEMO2": 32000.0} if contract30 is None else contract30
        return ns["perf_table_rows"](PLANTS, PERF, con, lambda pk: f"/m/{pk}/", lambda pk: "")

    def test_order_section_rows_then_fleet(self):
        r = self.rows()
        labels = [_cells(x)[0] for x in r]
        assert labels == ["PPA", "Demo Roof DEMO1", "Demo Big DEMO2", "PPA total (2 plants)",
                          "CAPEX", "Demo Capex DEMO3", "CAPEX total (1 plant)", "FLEET TOTAL / kWp-weighted avg"]

    def test_section_summary_adds_energy_and_weighs_by_kwp(self):
        ppa = _cells(self.rows()[3])
        # kWp, PR (kWp-weighted), trend, availability, production, expected, vs exp, contract, vs contract
        assert ppa[1:] == ["800", f"{(0.8 * 200 + 0.7 * 600) / 800:.3f}", "", f"{100 * (200 + 0.98 * 600) / 800:,.1f}%",
                           "39,000", "40,000", "98%", "41,500", "94%"]

    def test_capex_has_no_contract_and_its_summary_says_so(self):
        r = self.rows()
        assert _cells(r[5])[-2:] == ["-", "-"] and _cells(r[6])[-2:] == ["-", "-"]

    def test_fleet_vs_contract_counts_only_plants_with_a_contract(self):
        fleet = _cells(self.rows()[-1])
        assert fleet[5:8] == ["41,000", "44,000", "93%"]
        assert fleet[8:] == ["41,500", "94%"]          # 39,000 / 41,500: the CAPEX energy is not compared to nothing
        assert "data 94% of the time" in self.rows()[-1]   # kWp-weighted coverage (800 + 0.5 x 100) / 900, below 95 %

    def test_one_plant_without_contract_in_a_section(self):
        r = self.rows({"DEMO1": 9500.0})
        assert _cells(r[2])[-2:] == ["-", "-"]
        assert _cells(r[3])[-2:] == ["9,500", "95%"]

    def test_one_kind_of_plant_only_no_section_total(self):
        ns = _perf_ns()
        only = {k: v for k, v in PLANTS.items() if v["portfolio"] == "PPA"}
        r = ns["perf_table_rows"](only, PERF, {}, lambda pk: "", lambda pk: "")
        assert [_cells(x)[0] for x in r] == ["PPA", "Demo Roof DEMO1", "Demo Big DEMO2", "FLEET TOTAL / kWp-weighted avg"]

    def test_ten_columns_everywhere(self):
        for tr in self.rows():
            n = len(re.findall(r"<td", tr))
            assert n == 10 or 'colspan="10"' in tr


class TestPerformancePageSource:
    seg = MON[MON.index("def performance_page(skin='old'):"):MON.index("def ", MON.index("def performance_page(") + 10)]

    def test_pr_stc_column_gone(self):
        assert "PR_STC" not in self.seg and "pr_stc" not in MON[MON.index("def cov_note"):MON.index("def performance_page(")]

    def test_expected_and_contract_headers_explain_their_source(self):
        ns = _perf_ns()
        tips = ns["PERF_TIPS"]
        assert "HelioScope design" in tips["exp"][0] and "kWp x measured sun" in tips["exp"][0]
        assert "contract" in tips["con"][0].lower() and "without a contract curve shows -" in tips["con"][0]
        for en, es in tips.values():                  # the demo site shows no portfolio words (v281)
            assert not re.search(r"\b(PPA|CAPEX)\b", en + es)
        assert "diseño HelioScope" in tips["exp"][1] and "contrato" in tips["con"][1]
        th = ns["_perf_th"]("Expected kWh", "Esperado kWh", tips["exp"])
        assert 'data-title-es="' in th and 'data-title-en="' in th and 'class="ti"' in th
        for key in ("PERF_TIPS['exp']", "PERF_TIPS['vsexp']", "PERF_TIPS['con']", "PERF_TIPS['vscon']"):
            assert key in self.seg

    def test_old_rules_kept(self):
        assert "a day above 1.05 is an input error" in self.seg
        assert "CONTRACT30 = contract_window(q(" in MON and "FROM contract_monthly WHERE contract_kwh IS NOT NULL" in MON

    def test_no_em_or_en_dash_added(self):
        seg = MON[MON.index("# v421 (Tomasz, 23 Dec 2026)"):MON.index("def performance_page(")]
        assert chr(0x2014) not in seg and chr(0x2013) not in seg

    def test_tooltips_follow_the_language(self):
        chrome = (V2 / "server/bundle/portal_chrome.py").read_text(encoding="utf-8")
        set_lang = chrome[chrome.index("function setLang(l,save){"):]
        set_lang = set_lang[:set_lang.index("\n}\n")]
        assert "data-title-es" in set_lang and "titleEn" in set_lang


# ------------------------------------------------------------------ Design (EPI) summary row
from tests.unit.test_v370_design_baseline import DM, DV, TODAY, daily, design  # noqa: E402  (skips if no portal_chrome)

DPLANTS = {"DEMO1": {"portfolio": "PPA", "kwp": 180.0}, "DEMO4": {"portfolio": "PPA", "kwp": 180.0}}
DNAME = {"DEMO1": "Demo Roof", "DEMO4": "Demo Late"}.get


def _summary(designs, data, contract):
    return DV.summary_table(designs, data, contract, DPLANTS, TODAY, DNAME, lambda k: f"/m/{k}/")


class TestDesignSummaryRow:
    def test_total_row_adds_up_and_weighs_epi_by_energy(self):
        d1 = design()
        d4 = design(cod="2026-08-04")
        designs = {"DEMO1": d1, "DEMO4": d4}
        data = {"DEMO1": daily(d1, 0.90), "DEMO4": daily(d4, 1.00)}
        contract = {(k, 2026, m): 20000.0 for k in designs for m in range(1, 13)}
        h = _summary(designs, data, contract)
        tr = h[h.index("All PPA plants with a design (2)"):]
        tr = tr[:tr.index("</tr>")]
        cells = _cells("<td>" + tr)
        dy = d1.design_kwh_year(2026) + d4.design_kwh_year(2026)      # each aged from its own cod
        assert cells[1] == f"{dy / 1000:,.1f}"
        assert cells[2] == "480.0"
        assert cells[3] == f"{(dy / 480000 - 1) * 100:+,.1f}%"
        # last 30 days: both plants operating, same design and sun -> (0.90 + 1.00) / 2
        e1 = DM.epi(d1, [x for x in data["DEMO1"] if x[0] >= TODAY - dt.timedelta(days=30)], 180.0)
        e4 = DM.epi(d4, [x for x in data["DEMO4"] if x[0] >= TODAY - dt.timedelta(days=30)], 180.0)
        want = (e1.actual_kwh + e4.actual_kwh) / (e1.expected_kwh + e4.expected_kwh)
        assert cells[4].startswith(f"{want * 100:,.1f}%")

    def test_ytd_counts_a_late_plant_only_from_its_cod(self):
        d1 = design()
        d4 = design(cod="2026-08-04")
        designs = {"DEMO1": d1, "DEMO4": d4}
        data = {"DEMO1": daily(d1, 1.00), "DEMO4": daily(d4, 0.50)}      # DEMO4 low before its cod would drag
        before = [x for x in data["DEMO4"] if x[0] < d4.cod]
        data["DEMO4"] = [(x, e * 2, s) for x, e, s in before] + [x for x in data["DEMO4"] if x[0] >= d4.cod]
        h = _summary(designs, data, {})
        tr = h[h.index("All PPA plants with a design (2)"):]
        ytd = _cells("<td>" + tr[:tr.index("</tr>")])[-1]
        assert not ytd.startswith("100.0%")             # DEMO4 at 50 % from its cod pulls it down
        assert "in line" not in ytd

    def test_partial_contract_is_labelled(self):
        d1 = design()
        designs = {"DEMO1": d1, "DEMO4": design(cod="2026-08-04")}
        contract = {("DEMO1", 2026, m): 20000.0 for m in range(1, 13)}
        h = _summary(designs, {"DEMO1": daily(d1, 1.0)}, contract)
        assert "240.0 <span class=\"muted\">(1 of 2)</span>" in h

    def test_no_designs_no_total_row(self):
        h = _summary({}, {}, {})
        assert "All PPA plants with a design" not in h
