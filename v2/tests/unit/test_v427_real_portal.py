"""v427 - the platform with measured plants: no DEMO anywhere, no simulated number, and what Prologis does not see.
Invented plants (the test registry) and an invented Hark."""
import dataclasses
import datetime as dt
import importlib
import io
import json
import pathlib
import re
import sys
import zipfile

import pytest

pytest.importorskip("flask")
V2 = pathlib.Path(__file__).resolve().parents[2]
FIX = V2 / "tests" / "fixtures" / "prologis" / "registry.json"

from argia.prologis import hark as H                         # noqa: E402
from argia.prologis import measured as MS                    # noqa: E402
from argia.prologis import metering as M                     # noqa: E402
from argia.prologis import registry as R                     # noqa: E402
from argia.prologis import strings as STR                    # noqa: E402
from tests.unit.test_v427_hark import DAY, FakeHark          # noqa: E402

NOW = dt.datetime.combine(DAY, dt.time(14, 0))
PAGES = ["/", "/map/", "/sites/", "/sites/TST001/", "/sites/TST002/", "/sites/TST003/", "/sites/TST008/", "/reports/"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    rows = json.loads(FIX.read_text(encoding="utf-8"))
    rows["sites"][0]["kwp"] = 400.0
    (tmp_path / "registry.json").write_text(json.dumps(rows), encoding="utf-8")
    for k, v in dict(ARGIA_PL_DIR=tmp_path, ARGIA_PL_DB=tmp_path / "pl.db", ARGIA_PL_FILES=tmp_path / "files",
                     ARGIA_PL_REGISTRY=tmp_path / "registry.json", ARGIA_PL_INSECURE_COOKIE="1").items():
        monkeypatch.setenv(k, str(v))
    sys.path.insert(0, str(V2 / "server" / "bundle"))
    import prologis_app
    mod = importlib.reload(prologis_app)
    mod.app.config["TESTING"] = True
    monkeypatch.setattr(mod, "now_mx", lambda: NOW)
    monkeypatch.setattr(mod, "today_mx", lambda: DAY)
    from argia.prologis import store as S
    c = S.connect(str(tmp_path / "pl.db"))
    pws = {r: S.create_user(c, r, r.title() + " User", f"{r}@x.test", "Prologis", r, "test") for r in S.ROLES}
    c.close()
    now = H.day_start(DAY) + 14 * 3600
    f = FakeHark(now)
    f.sites[0]["name"], f.sites[1]["name"] = "TST001", "TST002-1"
    f.eq.append(("w8", "s8", "weather_station", [], {}, {}))
    sites = R.load(str(tmp_path / "registry.json")).sites
    hc = H.connect(str(tmp_path / "hark.db"))
    api = f.client()
    H.inventory(hc, api, [s.code for s in sites], log=lambda m: None)
    MS.derive(hc, sites, H.backfill(hc, api, DAY - dt.timedelta(days=1), DAY, log=lambda m: None), now)
    H.read_alarms(hc, api)
    H.set_meta(hc, "refresh_ts", now)
    hc.close()
    yield mod, pws, tmp_path
    M.set_provider(None)


def _in(env, role):
    from tests.unit.test_prologis_app import sign_in
    mod, pws, tmp = env
    return sign_in(mod, role, pws[role], tmp)


def _get(cl, u, code=200):
    r = cl.get(u)
    assert r.status_code == code, (u, r.status_code)
    return r.get_data(as_text=True)


@pytest.mark.parametrize("role", ["viewer", "manager", "operator", "admin"])
@pytest.mark.parametrize("lang", ["en", "es"])
def test_no_page_says_demo(env, role, lang):
    cl = _in(env, role)
    cl.set_cookie("pl_lang", lang)
    for u in PAGES + (["/alarms/", "/alarms/review", "/reports/2026-12/", "/reports/2026-12/TST001/", "/availability/", "/availability/annual",
                       "/sites/meters/", "/sites/meters/?m=2026-12&site=TST001", "/sites/TST001/strings"] if role in ("operator", "admin") else ["/availability/"]):
        h = _get(cl, u)
        for w in ("DEMO", "SAMPLE", "MUESTRA", "simulated", "simulados", ">nan", "None kW", "None%"):
            assert w not in re.sub(r"<script.*?</script>", "", h, flags=re.S), (u, w)


def test_the_numbers_on_the_page_are_the_measured_ones(env):
    cl = _in(env, "viewer")
    p = MS.provider(str(env[2] / "hark.db"))
    y = p.day("TST001", 400.0, DAY - dt.timedelta(days=1))
    today = p.day("TST001", 400.0, DAY)
    h = _get(cl, "/sites/TST001/")
    assert f"{today.kwh:,.0f} kWh" in h and f"{y.kwh / 400:,.0f} kWh/kWp" in h and "days with data: 1" in h
    assert "21 °C" in h and "Since 09 Dec" in _get(cl, "/")
    n = len([1 for s in json.loads((env[2] / "registry.json").read_text())["sites"] if s["status"] == "operating"])
    assert f"1 of {n} plants sending data" in _get(cl, "/")                    # TST002 went silent at 12:00


def test_prologis_sees_the_high_level_picture_only(env):
    cl = _in(env, "manager")
    home, one, lst = _get(cl, "/"), _get(cl, "/sites/TST001/"), _get(cl, "/sites/")
    for h in (home, one, lst, _get(cl, "/map/")):
        t = re.sub(r"<script.*?</script>", "", h, flags=re.S)
        for w in ("Inverter fault", "Not producing", "Communication loss", "inverter_4", "Open alarms in Hark", 'href="/alarms/"', "live alerts"):
            assert w not in t, w
    assert "ARGIA is checking" in one and "No data" in lst and "Weather at the plants" in home and "The plants now" in home
    assert '"inverter_fault", "' not in _get(cl, "/map/").split("var P=")[1].split("];")[0]
    assert 'href="/sites/meters/"' not in lst and 'href="/sites/TST001/strings"' not in one
    for u in ("/alarms/", "/alarms/review", "/sites/meters/", "/sites/meters/energy.csv", "/sites/TST001/strings"):
        _get(cl, u, 403)


def test_argia_sees_the_details(env):
    cl = _in(env, "operator")
    h = _get(cl, "/sites/TST001/")
    assert "Inverter fault" in h and "At zero since 2026-12-09" in h and "Test rule" in h and "ARGIA only" in h
    assert "Live alerts" not in _get(cl, "/") and 'href="/alarms/"' in _get(cl, "/") and "Test rule" in _get(cl, "/alarms/")
    assert "Not connected yet" in _get(cl, "/sites/TST003/")


def test_alarm_run_uses_the_measurements(env, capsys):
    mod, _, tmp = env
    from argia.prologis import alarms as AL
    from argia.prologis import store as S
    c = S.connect(str(tmp / "pl.db"))
    assert mod.main(["prologis_app.py", "--alarm-run", NOW.isoformat()]) == 0
    a = {(x["site_code"], x["kind"]): x for x in AL.open_alarms(c)}
    assert ("TST001", "production_loss") in a and ("TST002", "comm_loss") in a
    assert not any(x["sample"] for x in a.values()) and all(k[0] in ("TST001", "TST002") for k in a)
    assert {r["status"] for r in c.execute("SELECT status FROM outbox")} <= {"dry_run", "no_recipient"}        # nothing is mailed


def test_monthly_report_counts_only_what_can_be_compared(env):
    mod, _, tmp = env
    mod.metering_source()
    from argia.prologis import monthly as MR
    from argia.prologis import store as S
    c = S.connect(str(tmp / "pl.db"))
    c.execute("INSERT INTO alarms (site_code, kind, severity, msa_class, detail, detected_utc, last_seen_utc, sample) VALUES ('TST001','comm_loss','critical','COMM_1','old demo','2026-12-05 10:00:00','2026-12-05 10:00:00',1)")
    d = MR.build(c, R.load(str(tmp / "registry.json")), "2026-12", DAY)
    by = {x["code"]: x for x in d["sites"]}
    assert d["source"] == "measured" and by["TST001"]["pr"] == pytest.approx(0.6, abs=0.01)
    assert by["TST002"]["pr"] is None and by["TST002"]["kwh"] > 0 and by["TST003"]["kwh"] == 0
    assert d["portfolio"]["pr"] == by["TST001"]["pr"] and d["portfolio"]["pr_sites"] == 1
    assert d["portfolio"]["cmp_kwh"] == by["TST001"]["kwh"]
    assert d["portfolio"]["msa_availability"] is None                     # no contract terms: no contract figure, not 100 %
    assert not any("old demo" in x["text"] for x in d["log"])
    json.dumps(d)


def test_zero_export_shows_no_performance_ratio(env):
    mod, pws, tmp = env
    r = json.loads((tmp / "registry.json").read_text())
    r["sites"][0]["scheme"] = "ZERO EXPORT"
    (tmp / "registry.json").write_text(json.dumps(r))
    h = _get(_in(env, "viewer"), "/sites/TST001/")
    assert "limited output" in h and "PR 60%" not in h


def test_export_says_measured(env):
    cl = _in(env, "manager")
    z = zipfile.ZipFile(io.BytesIO(cl.get("/export.zip").data))
    t = z.read("daily_energy_90d.csv").decode()
    assert "measured" in t and "sample" not in t and "source=measured" in z.read("README.txt").decode()


def test_end_demo_keeps_a_copy_and_only_removes_demo_rows(env, capsys):
    mod, _, tmp = env
    from argia.prologis import store as S
    c = S.connect(str(tmp / "pl.db"))
    a = S.create_ticket(c, "TST001", "demo", "x", "OTHER", "t", sample=True)
    b = S.create_ticket(c, "TST001", "real", "x", "OTHER", "t")
    assert mod.main(["x", "--end-demo"]) == 0 and c.execute("SELECT count(*) FROM tickets").fetchone()[0] == 2     # dry run
    assert mod.main(["x", "--end-demo", "--apply"]) == 0
    assert [r["number"] for r in c.execute("SELECT number FROM tickets")] == [b["number"]]
    assert c.execute("SELECT count(*) FROM ticket_events WHERE ticket_id=?", (a["id"],)).fetchone()[0] == 0
    f = list((tmp / "_attic").glob("demo_rows_*.json"))
    assert len(f) == 1 and json.loads(f[0].read_text())["tickets"][0]["title"] == "demo"


def test_end_demo_is_refused_without_measured_data(env, capsys):
    mod, _, tmp = env
    (tmp / "hark.db").unlink()
    assert mod.main(["x", "--end-demo", "--apply"]) == 1


def test_an_instance_without_hark_keeps_the_marked_demo(env):
    mod, _, tmp = env
    (tmp / "hark.db").unlink()
    h = _get(_in(env, "viewer"), "/")
    assert "DEMO" in h and 'href="/alarms/"' in h


def test_real_strings():
    rows = [("Inverter 1", i, 8.0, 8.5) for i in range(1, 9)] + [("Inverter 1", 9, 0.0, 7.0), ("Inverter 1", 10, 0.0, 0.0), ("Inverter 1", 11, 6.5, 8.0)]
    rows += [("Inverter 2", i, 0.2, 6.0) for i in range(1, 9)]                        # too dark to judge
    sv = STR.measured(rows)
    assert {(x.input, x.cls) for x in sv if x.cls != STR.SL.OK} == {(9, STR.SL.ZERO), (11, STR.SL.LOW)}
    assert 10 not in {x.input for x in sv} and {x.inverter for x in sv} == {1}


def test_view_state_fields():
    x = M.LiveState("A", "measured", "inverter_fault", 1.0, 1.0, 1.0, None, None)
    assert dataclasses.replace(x, status="review").status == "review"
