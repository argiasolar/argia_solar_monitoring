"""v412 - the Prologis maintenance and completion program, one file per site (Tomasz, 4 Dec 2026):

"please modify our Prologis portal according to these rules, make sure we have system that will support these
projects, let me know if there is anything missing, I would like to keep all details for these plant under one
click, where they can see status, documentation, reports etc, prepare something that could be a best market
standard".

The rules: cleaning, thermography the next working day (with the completion survey), then preventive maintenance;
each report 10 working days after its visit, each quotation 3 working days after the survey; working days Mon-Fri
without the LFT holidays and without 24 and 31 December; Prologis accepts reports and approves quotations; money
only for Prologis managers and ARGIA. All data invented.
"""
from __future__ import annotations

import datetime as dt
import importlib
import io
import json
import pathlib
import sqlite3
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2))

from argia.prologis import program as PG            # noqa: E402
from argia.prologis import registry as R            # noqa: E402

D = dt.date.fromisoformat
FIX = V2 / "tests" / "fixtures" / "prologis" / "registry.json"


def _prog() -> dict:
    return {"program": "pmtest", "title": "Test program", "end": "2027-03-31", "sites": [
        {"code": "TST001", "market": "Mexico City", "team": "Centro", "priority": "P1", "in_pm": True, "in_completion": True,
         "services": ["cleaning", "thermography", "pm", "survey"], "pl_stage": "Commissioning and closeout", "energy_id": "SLTST1",
         "fm_ticket": "AM-0000000001", "fm_status": "En progreso", "price": {"pm": 100000, "thermography": 30000, "cleaning": 50000},
         "invoice_due": "2026-12-07",
         "plan": {"cleaning": ["2026-12-07", "2026-12-08"], "thermography": ["2026-12-09", "2026-12-09"],
                  "survey": ["2026-12-09", "2026-12-09"], "pm": ["2026-12-10", "2026-12-11"]}},
        {"code": "TST002", "market": "Monterrey", "team": "Norte", "priority": "P2", "in_pm": True, "in_completion": False,
         "services": ["thermography", "pm"], "price": {"pm": 90000, "thermography": 29000}, "invoice_due": "2026-12-15",
         "plan": {"thermography": ["2027-01-11", "2027-01-11"], "pm": ["2027-01-12", "2027-01-13"]}},
        {"code": "NEW001", "market": "Reynosa", "team": "Norte", "in_pm": False, "in_completion": True, "services": ["survey"],
         "pl_stage": "Construction and installation", "plan": {"survey": ["2027-01-20", "2027-01-20"]}}],
        "new_sites": [{"code": "NEW001", "name": "Parque Ficticio Bldg 9", "park": "Parque Ficticio", "city": "Reynosa",
                       "state": "Tamaulipas", "address": "Calle Ficticia 9", "kwp": 0, "pto": "to confirm", "status": "pre_pto",
                       "lat": 26.01, "lon": -98.21, "geo_approx": True}]}


def _db():
    from argia.prologis import store as S
    return S.connect(":memory:")


# ------------------------------------------------------------------ working days
class TestWorkingDays:
    @pytest.mark.parametrize("d, ok", [("2026-12-23", True), ("2026-12-24", False), ("2026-12-25", False), ("2026-12-26", False),
                                       ("2026-12-31", False), ("2027-01-01", False), ("2027-02-01", False), ("2027-02-02", True)])
    def test_the_plan_s_days_off(self, d, ok):
        assert PG.is_workday(D(d)) is ok

    @pytest.mark.parametrize("last, due", [("2026-12-15", "2027-01-04"), ("2026-12-11", "2026-12-29"), ("2026-12-23", "2027-01-12"),
                                           ("2027-01-29", "2027-02-15")])
    def test_reports_due_10_working_days_after_the_visit(self, last, due):
        """The FM ticket sheet's SLA dates (MXC00603: 9-15 Dec -> 4 Jan; MXC02801: 7-11 Dec -> 29 Dec)."""
        assert PG.add_workdays(D(last), PG.REPORT_WORKDAYS) == D(due)

    def test_workdays_between(self):
        assert PG.workdays_between(D("2026-12-18"), D("2026-12-28")) == 4      # 21, 22, 23, 28
        assert PG.workdays_between(D("2026-12-28"), D("2026-12-18")) == 0


# ------------------------------------------------------------------ the rules
def _site(c, code="TST001"):
    return PG.site_row(c, "pmtest", code)


def _seeded():
    c = _db()
    PG.seed(c, _prog())
    return c


def _views(c, code, today):
    return PG.evaluate(_site(c, code), PG.step_rows(c, "pmtest", code).get(code, {}), D(today), D("2027-03-31"))


class TestRules:
    def test_steps_follow_the_programs(self):
        c = _seeded()
        assert PG.steps_for(_site(c)) == ["ticket", "invoice", "cleaning", "thermography", "survey", "pm", "rep_cleaning",
                                          "rep_thermography", "rep_pm", "quote", "approval", "work", "closeout"]
        assert PG.steps_for(_site(c, "TST002")) == ["ticket", "invoice", "thermography", "pm", "rep_thermography", "rep_pm"]
        assert PG.steps_for(_site(c, "NEW001")) == ["survey", "quote", "approval", "work", "closeout"]

    def test_due_dates(self):
        c = _seeded()
        by = {v.key: v for v in _views(c, "TST001", "2026-12-01")}
        assert by["rep_cleaning"].due == D("2026-12-22")           # 8 Dec + 10 wd
        assert by["rep_pm"].due == D("2026-12-29")                 # 11 Dec + 10 wd (24, 25 Dec off)
        assert by["quote"].due == D("2026-12-14")                  # survey 9 Dec + 3 wd
        assert by["invoice"].due == D("2026-12-07") and by["ticket"].due == D("2026-12-07")
        assert by["closeout"].due == D("2027-03-31")
        assert by["ticket"].ref == "AM-0000000001" and by["cleaning"].state == "planned"

    def test_phases_through_the_life_of_a_site(self):
        c = _seeded()
        s = _site(c)
        ph = lambda today: PG.site_phase(s, _views(c, "TST001", today), D(today))       # noqa: E731
        assert ph("2026-12-01") == "scheduled"
        assert ph("2026-12-08") == "in_field"
        for k, d in (("cleaning", "2026-12-08"), ("thermography", "2026-12-09"), ("survey", "2026-12-09"), ("pm", "2026-12-11")):
            PG.record_step(c, "pmtest", s, k, d, "op", today=D("2026-12-11"))
        assert ph("2026-12-14") == "reporting"
        by = {v.key: v for v in _views(c, "TST001", "2026-12-23")}
        assert by["rep_cleaning"].state == "late" and by["rep_cleaning"].late_days == 1 and by["quote"].state == "late"
        for k in ("rep_cleaning", "rep_thermography", "rep_pm"):
            PG.record_step(c, "pmtest", s, k, "2026-12-21", "op", ref=f"PLD-TST001-{k}", doc_id=7, today=D("2026-12-21"))
        assert ph("2026-12-21") == "quote"
        PG.record_step(c, "pmtest", s, "quote", "2026-12-21", "op", ref="Q-1", amount="45000", doc_id=8, today=D("2026-12-21"))
        assert ph("2026-12-21") == "approval"
        assert {v.key: v for v in _views(c, "TST001", "2026-12-28")}["approval"].late_days == 3        # 22, 23, 28
        PG.decide(c, "pmtest", s, True, "manager")
        assert ph("2026-12-28") == "work"
        PG.record_step(c, "pmtest", s, "work", "2027-01-15", "op", today=D("2027-01-15"))
        PG.record_step(c, "pmtest", s, "closeout", "2027-01-15", "op", today=D("2027-01-15"))
        assert ph("2027-01-15") == "billing"
        PG.record_step(c, "pmtest", s, "invoice", "2026-12-05", "op", ref="F-1", amount="180000", today=D("2027-01-15"))
        PG.record_step(c, "pmtest", s, "ticket", "2026-12-01", "op", ref="AM-0000000001", today=D("2027-01-15"))
        assert ph("2027-01-15") == "complete"
        by = {v.key: v for v in _views(c, "TST001", "2027-01-15")}
        assert by["rep_cleaning"].late_days == 0 and by["rep_pm"].late_days == 0 and by["quote"].late_days == 5

    def test_reports_and_quotations_need_their_evidence(self):
        c = _seeded()
        s = _site(c)
        with pytest.raises(PG.Invalid, match="attach the report"):
            PG.record_step(c, "pmtest", s, "rep_pm", "2026-12-20", "op", today=D("2026-12-21"))
        with pytest.raises(PG.Invalid, match="attach the quotation"):
            PG.record_step(c, "pmtest", s, "quote", "2026-12-20", "op", amount=10, today=D("2026-12-21"))
        with pytest.raises(PG.Invalid, match="amount"):
            PG.record_step(c, "pmtest", s, "quote", "2026-12-20", "op", doc_id=3, today=D("2026-12-21"))
        with pytest.raises(PG.Invalid, match="future"):
            PG.record_step(c, "pmtest", s, "pm", "2026-12-30", "op", today=D("2026-12-21"))
        with pytest.raises(PG.Invalid, match="does not apply"):
            PG.record_step(c, "pmtest", _site(c, "TST002"), "cleaning", "2027-01-11", "op", today=D("2027-01-12"))
        with pytest.raises(PG.Invalid, match="not approved"):
            PG.record_step(c, "pmtest", s, "work", "2026-12-20", "op", today=D("2026-12-21"))
        with pytest.raises(PG.Invalid, match="Prologis decides"):
            PG.record_step(c, "pmtest", s, "approval", "2026-12-20", "op", today=D("2026-12-21"))

    def test_prologis_decides_once_a_new_quotation_reopens_the_decision(self):
        c = _seeded()
        s = _site(c)
        with pytest.raises(PG.Invalid, match="no quotation"):
            PG.decide(c, "pmtest", s, True, "manager")
        PG.record_step(c, "pmtest", s, "quote", "2026-12-14", "op", amount=45000, doc_id=8, today=D("2026-12-14"))
        with pytest.raises(PG.Invalid, match="say why"):
            PG.decide(c, "pmtest", s, False, "manager")
        PG.decide(c, "pmtest", s, False, "manager", note="too expensive")
        assert PG.site_phase(s, _views(c, "TST001", "2026-12-15"), D("2026-12-15")) != "complete"
        assert {v.key: v for v in _views(c, "TST001", "2026-12-15")}["approval"].state == "declined"
        with pytest.raises(PG.Invalid, match="already decided"):
            PG.decide(c, "pmtest", s, True, "manager")
        with pytest.raises(PG.Invalid, match="already decided on"):
            PG.undo_step(c, "pmtest", s, "quote", "op")
        PG.record_step(c, "pmtest", s, "quote", "2026-12-16", "op", ref="Q-1 rev 1", amount=39000, doc_id=9, today=D("2026-12-16"))
        assert {v.key: v for v in _views(c, "TST001", "2026-12-16")}["approval"].state == "waiting"
        PG.decide(c, "pmtest", s, True, "manager")
        a = PG.step_rows(c, "pmtest", "TST001")["TST001"]["approval"]
        assert (a["outcome"], a["accepted_by"]) == ("approved", "manager")
        acts = [r[0] for r in c.execute("SELECT action FROM audit WHERE action LIKE 'program_%' ORDER BY id")]
        assert acts == ["program_seed", "program_done", "program_quote_declined", "program_done", "program_quote_approved"]

    def test_accepting_a_report(self):
        c = _seeded()
        s = _site(c)
        with pytest.raises(PG.Invalid, match="not been delivered"):
            PG.accept(c, "pmtest", s, "rep_pm", "manager")
        PG.record_step(c, "pmtest", s, "rep_pm", "2026-12-20", "op", doc_id=4, today=D("2026-12-21"))
        PG.accept(c, "pmtest", s, "rep_pm", "manager")
        with pytest.raises(PG.Invalid, match="already accepted"):
            PG.accept(c, "pmtest", s, "rep_pm", "manager")
        PG.record_step(c, "pmtest", s, "rep_pm", "2026-12-22", "op", ref="Rev. 1", doc_id=5, today=D("2026-12-22"))
        assert PG.step_rows(c, "pmtest", "TST001")["TST001"]["rep_pm"]["accepted_by"] == ""     # a new revision is accepted again
        with pytest.raises(PG.Invalid, match="only reports"):
            PG.accept(c, "pmtest", s, "pm", "manager")

    def test_findings(self):
        c = _seeded()
        s = _site(c)
        fid = PG.add_finding(c, "pmtest", s, "pm", "Inverter 2", "DC SPD red, replaced", "high", "argia", "", "op")
        PG.add_finding(c, "pmtest", s, "pm", "Roof north", "Drain blocked", "low", "prologis", "2027-02-01", "op")
        with pytest.raises(PG.Invalid):
            PG.add_finding(c, "pmtest", s, "painting", "", "x x x", "high", "argia", "", "op")
        with pytest.raises(PG.Invalid):
            PG.add_finding(c, "pmtest", s, "pm", "", "x x x", "urgent", "argia", "", "op")
        assert [f["severity"] for f in PG.findings(c, "pmtest", "TST001")] == ["high", "low"]
        assert PG.set_finding(c, "pmtest", fid, "fixed", "op") == "TST001"
        assert [f["status"] for f in PG.findings(c, "pmtest", "TST001")] == ["open", "fixed"]
        sv = PG.build([s], PG.step_rows(c, "pmtest"), PG.findings(c, "pmtest"), D("2026-12-01"))[0]
        assert sv.open_findings == {"low": 1}


class TestSeedAndKpis:
    def test_seed_never_overwrites_what_was_recorded(self):
        c = _seeded()
        s = _site(c)
        PG.record_step(c, "pmtest", s, "cleaning", "2026-12-08", "op", today=D("2026-12-08"))
        d = _prog()
        d["sites"][0]["plan"]["cleaning"] = ["2026-12-14", "2026-12-15"]      # moved in the file after the visit
        d["sites"][0]["plan"]["pm"] = ["2026-12-16", "2026-12-17"]
        n = PG.seed(c, d)
        rows = PG.step_rows(c, "pmtest", "TST001")["TST001"]
        assert rows["cleaning"]["planned_from"] == "2026-12-07" and rows["cleaning"]["done_date"] == "2026-12-08"
        assert rows["pm"]["planned_from"] == "2026-12-16" and n == {"sites_new": 0, "sites_updated": 3, "plans": 1}

    @pytest.mark.parametrize("bad, why", [({"services": ["painting"]}, "unknown service"), ({"in_pm": False, "in_completion": False}, "neither"),
                                          ({"plan": {"pm": ["2026-12-11", "2026-12-10"]}}, "ends before"), ({"invoice_due": "Dec 7"}, "invoice_due"),
                                          ({"in_completion": True, "services": ["pm"]}, "without a survey")])
    def test_bad_files_are_refused(self, bad, why):
        d = _prog()
        d["sites"][0].update(bad)
        with pytest.raises(ValueError, match=why):
            PG.seed(_db(), d)

    def test_kpis(self):
        c = _seeded()
        s = _site(c)
        PG.record_step(c, "pmtest", s, "thermography", "2026-12-09", "op", today=D("2026-12-09"))
        PG.record_step(c, "pmtest", s, "rep_thermography", "2026-12-30", "op", doc_id=2, today=D("2026-12-30"))   # due 23 Dec: late
        PG.record_step(c, "pmtest", s, "quote", "2026-12-10", "op", amount=12000, doc_id=3, today=D("2026-12-10"))
        vs = PG.build(PG.load_sites(c, "pmtest"), PG.step_rows(c, "pmtest"), [], D("2026-12-30"))
        k = PG.kpis(vs)
        assert (k["sites"], k["pm_sites"], k["completion_sites"]) == (3, 2, 2)
        assert k["service"]["thermography"] == {"planned": 2, "done": 1} and k["service"]["survey"] == {"planned": 2, "done": 0}
        assert (k["reports_done"], k["reports_on_time"], k["on_time_pct"]) == (1, 0, 0.0)
        assert (k["quotes_waiting"], k["quotes_waiting_mxn"]) == (1, 12000.0)
        assert k["contract_mxn"] == 180000 + 119000 and k["by_market"]["Reynosa"]["sites"] == 1

    def test_csv_hides_money_from_viewers_and_ics_lists_visits(self):
        c = _seeded()
        vs = PG.build(PG.load_sites(c, "pmtest"), PG.step_rows(c, "pmtest"), [], D("2026-12-01"))
        names = {"TST001": "Parque Norte Bldg 1"}
        assert "AM-0000000001" not in PG.to_csv(vs, names, money=False) and "180000" not in PG.to_csv(vs, names, money=False)
        assert "AM-0000000001" in PG.to_csv(vs, names, money=True)
        ics = PG.ics(vs, names, "20261201T000000Z")
        assert ics.count("BEGIN:VEVENT") == 7 and "DTSTART;VALUE=DATE:20261207" in ics and "DTEND;VALUE=DATE:20261209" in ics

    def test_new_sites_merge_into_the_registry(self):
        reg = json.loads(FIX.read_text(encoding="utf-8"))
        merged, added = PG.merge_sites(reg, _prog()["new_sites"] + [dict(reg["sites"][0])])
        assert added == ["NEW001"] and len(merged["sites"]) == len(reg["sites"]) + 1
        s = R.parse(merged).site("NEW001")
        assert s.kwp == 0 and not s.operating                     # size to confirm, before PTO only
        bad = dict(merged, sites=merged["sites"][:-1] + [dict(merged["sites"][-1], status="operating")])
        with pytest.raises(ValueError, match="kwp"):
            R.parse(bad)


# ------------------------------------------------------------------ the portal
pytest.importorskip("flask", reason="flask not installed here")


@pytest.fixture
def env(tmp_path, monkeypatch):
    reg, _ = PG.merge_sites(json.loads(FIX.read_text(encoding="utf-8")), _prog()["new_sites"])
    (tmp_path / "registry.json").write_text(json.dumps(reg), encoding="utf-8")
    (tmp_path / "program.json").write_text(json.dumps(_prog()), encoding="utf-8")
    monkeypatch.setenv("ARGIA_PL_DIR", str(tmp_path))
    monkeypatch.setenv("ARGIA_PL_DB", str(tmp_path / "pl.db"))
    monkeypatch.setenv("ARGIA_PL_FILES", str(tmp_path / "files"))
    monkeypatch.setenv("ARGIA_PL_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.setenv("ARGIA_PL_PROGRAM", str(tmp_path / "program.json"))
    monkeypatch.setenv("ARGIA_PL_PROGRAM_ID", "pmtest")
    monkeypatch.setenv("ARGIA_PL_INSECURE_COOKIE", "1")
    sys.path.insert(0, str(V2 / "server" / "bundle"))
    import prologis_app
    mod = importlib.reload(prologis_app)
    mod.app.config["TESTING"] = True
    from argia.prologis import store as S
    c = S.connect(str(tmp_path / "pl.db"))
    pws = {r: S.create_user(c, r, r.title() + " User", f"{r}@x.test", "Prologis", r, "test") for r in S.ROLES}
    c.close()
    return mod, pws, tmp_path


def _sign_in(mod, role, pws, tmp):
    from tests.unit.test_prologis_app import sign_in
    return sign_in(mod, role, pws[role], tmp)


def _csrf(h):
    from tests.unit.test_prologis_app import _csrf as f
    return f(h)


def _load(mod, tmp):
    assert mod.main(["x", "--seed-program", str(tmp / "program.json")]) == 0           # dry run: nothing written
    from argia.prologis import store as S
    assert not PG.active(S.connect(str(tmp / "pl.db")), "pmtest")
    assert mod.main(["x", "--seed-program", str(tmp / "program.json"), "--apply"]) == 0


def test_no_program_no_menu(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    assert "/program/" not in cl.get("/").get_data(as_text=True)
    assert cl.get("/program/").status_code == 404
    assert 'id="program"' not in cl.get("/sites/TST001/").get_data(as_text=True)


def test_seed_cli_adds_the_new_site_to_the_registry_once(env):
    mod, pws, tmp = env
    reg0 = json.loads((tmp / "registry.json").read_text(encoding="utf-8"))
    reg0["sites"] = [x for x in reg0["sites"] if x["code"] != "NEW001"]
    (tmp / "registry.json").write_text(json.dumps(reg0), encoding="utf-8")
    _load(mod, tmp)
    assert [x["code"] for x in json.loads((tmp / "registry.json").read_text(encoding="utf-8"))["sites"]].count("NEW001") == 1
    assert (tmp / "registry.json.bak_v412").exists()
    assert mod.main(["x", "--seed-program", str(tmp / "program.json"), "--apply"]) == 0               # twice: no change
    assert [x["code"] for x in json.loads((tmp / "registry.json").read_text(encoding="utf-8"))["sites"]].count("NEW001") == 1


def test_viewer_sees_status_and_reports_but_no_money(env):
    mod, pws, tmp = env
    _load(mod, tmp)
    cl = _sign_in(mod, "viewer", pws, tmp)
    h = cl.get("/program/").get_data(as_text=True)
    for needle in ("Test program", "Parque Norte Bldg 1", "Parque Ficticio Bldg 9", "Needs action", "Progress by market", 'href="/program/"'):
        assert needle in h, needle
    assert "Contract value" not in h and "MXN" not in h
    s = cl.get("/sites/TST001/").get_data(as_text=True)
    for needle in ('id="program"', 'id="findings"', 'id="documents"', 'id="tickets"', 'id="equipment"', 'id="location"',
                   "Print site file", "Thermography report", "Prologis approval", "Commissioning and closeout"):
        assert needle in s, needle
    assert "AM-0000000001" not in s and "Commercial" not in s and 'action="/program/TST001/step"' not in s
    assert "kWp to confirm" in cl.get("/sites/NEW001/").get_data(as_text=True)
    csv_ = cl.get("/program/export.csv").get_data(as_text=True)
    assert "TST001" in csv_ and "AM-0000000001" not in csv_
    assert cl.get("/program/visits.ics").get_data(as_text=True).count("BEGIN:VEVENT") == 7
    tok = _csrf(s) or _csrf(cl.get("/password").get_data(as_text=True))
    assert cl.post("/program/TST001/step", data={"step": "pm", "action": "done", "done": "2026-12-01", "csrf": tok}).status_code == 403
    assert cl.post("/program/TST001/decide", data={"approve": "1", "csrf": tok}).status_code == 403


def test_operator_records_the_visit_and_the_report_manager_accepts_and_approves(env, monkeypatch):
    mod, pws, tmp = env
    _load(mod, tmp)
    monkeypatch.setattr(mod, "today_mx", lambda: D("2026-12-21"))
    op = _sign_in(mod, "operator", pws, tmp)
    h = op.get("/sites/TST001/").get_data(as_text=True)
    assert 'action="/program/TST001/step"' in h and "AM-0000000001" in h and "Commercial" in h
    tok = _csrf(h)
    r = op.post("/program/TST001/step", data={"step": "rep_pm", "action": "done", "done": "2026-12-20", "csrf": tok})
    assert r.status_code == 302 and "perr=1" in r.headers["Location"]                       # no PDF: refused
    pdf = b"%PDF-1.4\n" + b"0" * 2000
    r = op.post("/program/TST001/step", data={"step": "rep_pm", "action": "done", "done": "2026-12-20", "ref": "PLD-TST001-PM-01",
                                              "csrf": tok, "file": (io.BytesIO(pdf), "pm_report.pdf")}, content_type="multipart/form-data")
    assert r.status_code == 302 and "perr" not in r.headers["Location"]
    r = op.post("/program/TST001/step", data={"step": "quote", "action": "done", "done": "2026-12-20", "ref": "Q-77", "amount": "45000",
                                              "csrf": tok, "file": (io.BytesIO(pdf), "quote.pdf")}, content_type="multipart/form-data")
    assert "perr" not in r.headers["Location"]
    r = op.post("/program/TST001/step", data={"step": "pm", "action": "plan", "from": "2026-12-15", "to": "2026-12-14", "csrf": tok})
    assert "perr=1" in r.headers["Location"]
    assert op.post("/program/TST001/finding", data={"source": "pm", "severity": "high", "owner": "argia", "text": "DC SPD red on inverter 2",
                                                    "csrf": tok}, content_type="multipart/form-data").status_code == 302
    s = op.get("/sites/TST001/").get_data(as_text=True)
    assert "pm_report.pdf" in s and "PLD-TST001-PM-01" in s and "DC SPD red on inverter 2" in s and "Waiting for Prologis" in s
    assert op.post("/program/TST001/decide", data={"approve": "1", "csrf": tok}).status_code == 403          # ARGIA never approves
    mg = _sign_in(mod, "manager", pws, tmp)
    h = mg.get("/program/").get_data(as_text=True)
    assert "Approve or decline the quotation" in h and "Accept the pm report" in h and "Contract value" in h
    s = mg.get("/sites/TST001/").get_data(as_text=True)
    assert "Accept report" in s and "Approve quotation" in s and "MXN 45,000.00" in s
    tok = _csrf(s)
    assert "perr" not in mg.post("/program/TST001/accept", data={"step": "rep_pm", "csrf": tok}).headers["Location"]
    assert "perr" not in mg.post("/program/TST001/decide", data={"approve": "1", "csrf": tok}).headers["Location"]
    s = mg.get("/sites/TST001/").get_data(as_text=True)
    assert "Accepted by manager" in s and "Approve quotation" not in s
    acts = [x[0] for x in sqlite3.connect(str(tmp / "pl.db")).execute("SELECT action FROM audit WHERE action LIKE 'program_%' OR action LIKE 'finding_%' ORDER BY id")]
    assert acts == ["program_seed", "program_done", "program_done", "finding_new", "program_accept", "program_quote_approved"]


def test_next_is_the_most_urgent_step_and_an_fm_ticket_counts_as_done():
    c = _seeded()
    by = {v.key: v for v in _views(c, "TST001", "2026-12-01")}
    assert by["ticket"].state == "done"                                        # AM-0000000001 exists
    assert PG.next_action(list(by.values())).key == "invoice"                  # due 7 Dec, the earliest date
    PG.record_step(c, "pmtest", _site(c), "invoice", "2026-12-02", "op", ref="F-1", today=D("2026-12-02"))
    assert PG.next_action(_views(c, "TST001", "2026-12-02")).key == "cleaning"
    v = PG.next_action(_views(c, "TST001", "2026-12-23"))                      # nothing recorded since: most overdue first
    assert (v.key, v.state) == ("cleaning", "late") and v.late_days == 11      # 9-11, 14-18, 21-23 Dec
    assert PG.next_action(_views(c, "TST002", "2026-12-01")).key == "ticket"   # no FM ticket yet: ARGIA opens it


def test_argia_notes_stay_with_argia_and_due_items_show_for_operators(env, monkeypatch):
    mod, pws, tmp = env
    d = _prog()
    d["sites"][0]["note"] = "internal: confirm before invoicing"
    (tmp / "program.json").write_text(json.dumps(d), encoding="utf-8")
    _load(mod, tmp)
    monkeypatch.setattr(mod, "today_mx", lambda: D("2026-12-03"))
    mg = _sign_in(mod, "manager", pws, tmp)
    assert "confirm before invoicing" not in mg.get("/sites/TST001/").get_data(as_text=True)
    op = _sign_in(mod, "operator", pws, tmp)
    assert "confirm before invoicing" in op.get("/sites/TST001/").get_data(as_text=True)
    h = op.get("/program/").get_data(as_text=True)
    assert "Invoice</b> due 07 Dec" in h                                      # the upfront invoice, due at the first visit


# ------------------------------------------------------------------ v413: the two Prologis lists, TBC, DEMO
class TestLists:
    def test_placement(self):
        c = _seeded()
        assert PG.placement(None) == PG.Placement(("tbc",))
        assert PG.placement(_site(c, "TST002")).lists == ("om",)                   # maintenance only: handed over
        assert PG.placement(_site(c, "NEW001")).lists == ("epc",)                  # completion only: still EPC
        both = PG.placement(_site(c))
        assert both.lists == ("om", "epc") and both.pending and PG.PROPOSED == "om"   # cross match: both sides, to confirm
        assert PG.placement(_site(c), {"choice": "om", "decided_by": "manager"}) == PG.Placement(("om",), False, "om", "manager", "", "")
        assert PG.placement(_site(c), {"choice": "both"}).lists == ("om", "epc") and not PG.placement(_site(c), {"choice": "both"}).pending

    def test_confirm_and_undo_audited(self):
        c = _seeded()
        PG.confirm_list(c, "pmtest", _site(c), "om", "manager", note="handed over in October")
        assert PG.list_choices(c, "pmtest")["TST001"]["choice"] == "om"
        with pytest.raises(PG.Invalid):
            PG.confirm_list(c, "pmtest", _site(c), "lighting", "manager")
        PG.confirm_list(c, "pmtest", _site(c), "", "manager")
        assert PG.list_choices(c, "pmtest") == {}
        det = [r[0] for r in c.execute("SELECT detail FROM audit WHERE action='program_list' ORDER BY id")]
        assert det == ["from the source lists -> om (handed over in October)", "om -> from the source lists"]

    def test_counts(self):
        c = _seeded()
        places = {s.code: PG.placement(s) for s in PG.load_sites(c, "pmtest")}
        places["TST009"] = PG.placement(None)
        assert PG.list_counts(places) == {"om": 2, "epc": 2, "both": 1, "tbc": 1, "pending": 1}


def test_lists_tabs_tbc_and_confirmation_on_the_portal(env):
    mod, pws, tmp = env
    d = _prog()
    d["lists"] = {"om": {"owner": "Ficticio Uno", "source": "PM list"}, "epc": {"owner": "Ficticio Dos", "source": "Portfolio"}}
    (tmp / "program.json").write_text(json.dumps(d), encoding="utf-8")
    _load(mod, tmp)
    n_reg = len(json.loads((tmp / "registry.json").read_text(encoding="utf-8"))["sites"])
    vw = _sign_in(mod, "viewer", pws, tmp)
    h = vw.get("/program/").get_data(as_text=True)
    for needle in ('data-l="om"', 'data-l="epc"', 'data-l="both"', 'data-l="tbc"', "Ficticio Uno", "Ficticio Dos", "On no list - TBC",
                   "on both lists - to confirm", "proposed: O&M"):
        assert needle in h, needle
    assert h.count('<tr data-l="tbc"') == n_reg - 3                           # every registry site not in the program
    assert 'data-l="om epc both"' in h
    s = vw.get("/sites/").get_data(as_text=True)
    assert 'id="stab_tabs"' in s and "DEMO" in s
    assert "On no Prologis list - TBC" in vw.get("/sites/TST003/").get_data(as_text=True)
    site = vw.get("/sites/TST001/").get_data(as_text=True)
    assert "DEMO · not actual data" in site and "Where does this site stay?" not in site
    tok = _csrf(site) or _csrf(vw.get("/password").get_data(as_text=True))
    assert vw.post("/program/TST001/list", data={"choice": "om", "csrf": tok}).status_code == 403
    mg = _sign_in(mod, "manager", pws, tmp)
    site = mg.get("/sites/TST001/").get_data(as_text=True)
    assert "Where does this site stay?" in site
    r = mg.post("/program/TST001/list", data={"choice": "om", "note": "handed over", "csrf": _csrf(site)})
    assert r.status_code == 302 and "perr" not in r.headers["Location"]
    h = mg.get("/program/").get_data(as_text=True)
    assert "confirmed by manager" in h and 'data-l="om epc both"' not in h
