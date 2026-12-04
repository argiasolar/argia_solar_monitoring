"""v414 - the two modules of the client manual that the live portal did not have yet, as DEMO pages (Tomasz, 4 Dec 2026:
"I have a feeling we lost couple important features ... if we are missing live portal functionality added it"):

* module 12, energy per meter: each Prologis meter day by day and per month, reconciled with the rooftop's inverters;
* module 15, string-level monitoring: every string on a picture of the roof, coloured by health or by inverter.

Both say DEMO (sample values) until onboarding. All data invented.
"""
from __future__ import annotations

import datetime as dt
import importlib
import json
import sys
import pathlib

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2))

from argia.analytics import string_layout as SL     # noqa: E402
from argia.prologis import meters as MT             # noqa: E402
from argia.prologis import registry as R            # noqa: E402
from argia.prologis import strings as ST            # noqa: E402

D = dt.date.fromisoformat
FIX = V2 / "tests" / "fixtures" / "prologis" / "registry.json"


# ------------------------------------------------------------------ meters (pure)
class _S:
    def __init__(self, meters=()):
        self.meters = meters


class TestMeters:
    def test_default_is_one_interconnection_meter(self):
        assert MT.meters_of(_S()) == [MT.Meter("M1", "CFE", "interconnection", 1.0)]

    def test_shares_are_normalised_and_unknown_kinds_become_building(self):
        ms = MT.meters_of(_S(({"id": "A", "name": "Bldg A", "kind": "tenant", "share": 3}, {"id": "B", "name": "Bldg B", "kind": "nope", "share": 1})))
        assert [m.share for m in ms] == [0.75, 0.25]
        assert [m.kind for m in ms] == ["tenant", "building"]

    def test_zero_shares_split_evenly(self):
        ms = MT.meters_of(_S(({"id": "A"}, {"id": "B"})))
        assert [m.share for m in ms] == [0.5, 0.5]

    def test_sample_day_is_inverters_less_a_small_loss(self):
        ms = MT.meters_of(_S())
        for d in MT.month_days("2026-11", D("2026-11-30")):
            r = MT.sample_day("TST001", ms, 1000.0, d)
            assert 980.0 <= r["M1"] <= 998.0                     # loss 0.6-1.4 %, wobble +-0.4 %

    def test_about_one_rooftop_in_twenty_has_a_two_day_gap(self):
        ms = MT.meters_of(_S())
        n = sum(bool(MT.gap_days(f"X{i:04d}", ms, "2026-11")) for i in range(2000))
        assert 60 <= n <= 140
        assert MT.gap_days("TST001", ms, "2026-11") == {}                    # the fixture sites the pages use: no gap

    def test_a_gap_is_no_reading_and_makes_the_month_a_check(self):
        ms = MT.meters_of(_S())
        code = next(f"X{i:04d}" for i in range(2000) if MT.gap_days(f"X{i:04d}", ms, "2026-11"))
        d1, d2 = MT.gap_days(code, ms, "2026-11")["M1"]
        assert d2 == d1 + 1 and 3 <= d1 <= 22
        assert MT.sample_day(code, ms, 1000.0, D(f"2026-11-{d1:02d}")) == {"M1": None}
        rows, tot, inv = MT.table(code, ms, [(d, 1000.0) for d in MT.month_days("2026-11", D("2026-11-30"))])
        assert sum(r["M1"] is None for _, r, _ in rows) == 2
        assert MT.reconcile(tot, inv).status == "check"                     # -2/30 days = about -7.6 %
        assert MT.gap_days(code, ms, "2026-11") == MT.gap_days(code, ms, "2026-11")

    def test_sample_is_deterministic(self):
        ms = MT.meters_of(_S())
        assert MT.sample_day("TST001", ms, 1000.0, D("2026-11-05")) == MT.sample_day("TST001", ms, 1000.0, D("2026-11-05"))

    @pytest.mark.parametrize("meters, inv, status", [({"a": 970.0}, 1000.0, "ok"), ({"a": 1030.0}, 1000.0, "ok"), ({"a": 969.0}, 1000.0, "check"),
                                                     ({"a": 500.0, "b": 520.0}, 1000.0, "ok"), ({"a": 10.0}, 0.0, "no_data")])
    def test_reconcile(self, meters, inv, status):
        assert MT.reconcile(meters, inv).status == status

    def test_month_days_stop_at_the_last_closed_day(self):
        assert len(MT.month_days("2026-12", D("2026-12-03"))) == 3
        assert len(MT.month_days("2026-11", D("2026-12-03"))) == 30
        assert MT.month_days("2027-01", D("2026-12-03")) == []

    def test_table_totals_add_up_and_reconcile_ok(self):
        ms = MT.meters_of(_S(({"id": "A", "share": 0.6}, {"id": "B", "share": 0.4})))
        days = [(d, 2000.0) for d in MT.month_days("2026-11", D("2026-11-30"))]
        rows, tot, inv = MT.table("TST001", ms, days)
        assert len(rows) == 30 and inv == 60000.0
        assert tot["A"] == pytest.approx(sum(r["A"] for _, r, _ in rows), abs=0.2)
        assert MT.reconcile(tot, inv).status == "ok"


# ------------------------------------------------------------------ strings (pure)
class TestStrings:
    @pytest.mark.parametrize("kwp, n", [(0, 1), (110, 1), (111, 2), (619.4, 6), (1000, 10)])
    def test_layout(self, kwp, n):
        assert ST.layout(kwp) == [ST.STRINGS_PER_INVERTER] * n

    def test_sample_has_one_very_low_and_one_low_string_and_the_rest_ok(self):
        sv = ST.sample("TST001", 619.4, D("2026-12-14"))
        assert len(sv) == 6 * 12
        cls = [x.cls for x in sv]
        assert cls.count(SL.VLOW) == 1 and cls.count(SL.LOW) == 1
        assert cls.count(SL.ZERO) <= 1
        assert cls.count(SL.OK) == len(sv) - 2 - cls.count(SL.ZERO)

    def test_same_strings_all_week_others_next_week(self):
        def bad(day):
            return {x.label for x in ST.sample("TST001", 619.4, day) if x.cls != SL.OK}
        assert bad(D("2026-12-14")) == bad(D("2026-12-18"))               # Mon and Fri, same ISO week
        weeks = {frozenset(bad(D("2026-12-14") + dt.timedelta(weeks=k))) for k in range(6)}
        assert len(weeks) > 1

    def test_summary_counts_every_string(self):
        sv = ST.sample("TST003", 517.0, D("2026-12-14"))
        summ = ST.summary(sv)
        assert sorted(summ) == list(range(1, 6))
        assert sum(sum(d.values()) for d in summ.values()) == len(sv)

    def test_label(self):
        assert ST.StringView(2, 6, 0.68, SL.VLOW).label == "INV2-S6"


# ------------------------------------------------------------------ registry: the meters mapping
def test_registry_reads_the_meters_mapping(tmp_path):
    r = json.loads(FIX.read_text(encoding="utf-8"))
    r["sites"][0]["meters"] = [{"id": "A", "name": "Bldg A", "kind": "building", "share": 1}]
    p = tmp_path / "r.json"
    p.write_text(json.dumps(r), encoding="utf-8")
    rg = R.load(p)
    assert rg.sites[0].meters[0]["name"] == "Bldg A"
    assert rg.sites[1].meters == ()


# ------------------------------------------------------------------ the pages
flask = pytest.importorskip("flask")


@pytest.fixture
def env(tmp_path, monkeypatch):
    r = json.loads(FIX.read_text(encoding="utf-8"))
    r["sites"][0]["meters"] = [{"id": "A", "name": "Bldg A", "kind": "building", "share": 0.7},
                               {"id": "B", "name": "Bldg B", "kind": "tenant", "share": 0.3}]
    (tmp_path / "registry.json").write_text(json.dumps(r), encoding="utf-8")
    monkeypatch.setenv("ARGIA_PL_DIR", str(tmp_path))
    monkeypatch.setenv("ARGIA_PL_DB", str(tmp_path / "pl.db"))
    monkeypatch.setenv("ARGIA_PL_FILES", str(tmp_path / "files"))
    monkeypatch.setenv("ARGIA_PL_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.setenv("ARGIA_PL_INSECURE_COOKIE", "1")
    sys.path.insert(0, str(V2 / "server" / "bundle"))
    import prologis_app
    mod = importlib.reload(prologis_app)
    mod.app.config["TESTING"] = True
    from argia.prologis import store as S
    c = S.connect(str(tmp_path / "pl.db"))
    pws = {r_: S.create_user(c, r_, r_.title() + " User", f"{r_}@x.test", "Prologis", r_, "test") for r_ in S.ROLES}
    c.close()
    return mod, pws, tmp_path


def _sign_in(mod, role, pws, tmp):
    from tests.unit.test_prologis_app import sign_in
    return sign_in(mod, role, pws[role], tmp)


def test_pages_need_a_sign_in(env):
    mod, _, _ = env
    cl = mod.app.test_client()
    for u in ("/sites/meters/", "/sites/meters/energy.csv", "/sites/TST001/strings"):
        assert cl.get(u).status_code in (302, 303), u


@pytest.mark.parametrize("role", ["viewer", "manager", "operator", "admin"])
def test_meters_page_every_role_sees_it_marked_demo(env, role):
    mod, pws, tmp = env
    cl = _sign_in(mod, role, pws, tmp)
    h = cl.get("/sites/meters/?m=2026-11").get_data(as_text=True)
    assert "Energy per meter" in h and "DEMO" in h
    assert "Bldg A" in h and "Bldg B" in h and "CFE" in h                      # mapped site and the default meter
    assert 'href="/sites/meters/"' in cl.get("/sites/").get_data(as_text=True)  # the Sites tab


def test_meters_page_site_detail_and_reconciled(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "manager", pws, tmp)
    h = cl.get("/sites/meters/?m=2026-11&site=TST001").get_data(as_text=True)
    assert 'id="detail"' in h and "Bldg A kWh" in h
    assert "Check<" not in h                                                   # the sample reconciles within 3 %


def test_meters_page_rejects_a_bad_month(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    assert cl.get("/sites/meters/?m=nov").status_code == 400
    assert cl.get("/sites/meters/energy.csv?m=2026-1").status_code == 400


def test_meters_csv_is_marked_demo_and_has_a_row_per_meter_and_day(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    rv = cl.get("/sites/meters/energy.csv?m=2026-11&site=TST001")
    assert rv.status_code == 200 and "_DEMO.csv" in rv.headers["Content-Disposition"]
    lines = rv.get_data(as_text=True).lstrip("﻿").strip().splitlines()
    assert lines[0] == "sample,site,meter_id,meter,kind,day,kwh"
    assert len(lines) == 1 + 2 * 30
    assert all(x.startswith("DEMO,TST001,") for x in lines[1:])


def test_strings_page(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    h = cl.get("/sites/TST001/strings").get_data(as_text=True)
    assert "String-level monitoring" in h and "DEMO" in h
    assert h.count('data-h="') == 72                                           # 6 inverters x 12 strings
    assert "Out of line today" in h and "Strings per inverter" in h
    assert 'href="/sites/TST001/strings"' in cl.get("/sites/TST001/").get_data(as_text=True)


def test_strings_page_unknown_or_not_operating_site(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    assert cl.get("/sites/NOPE01/strings").status_code == 404
    assert cl.get("/sites/TST008/strings").status_code == 404                  # pre_pto: no strings yet


def test_spanish(env):
    mod, pws, tmp = env
    cl = _sign_in(mod, "viewer", pws, tmp)
    cl.set_cookie("pl_lang", "es")
    assert "Energía por medidor" in cl.get("/sites/meters/?m=2026-11").get_data(as_text=True)
    assert "Monitoreo a nivel de cadena" in cl.get("/sites/TST001/strings").get_data(as_text=True)

