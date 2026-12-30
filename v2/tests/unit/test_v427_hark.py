"""v427 - the Hark reader and what the platform makes of it. Invented plants and numbers only; no network."""
import datetime as dt
import gzip
import importlib.util
import json
import math
import pathlib
import types
import urllib.parse

import pytest

from argia.prologis import alarms as AL
from argia.prologis import hark as H
from argia.prologis import measured as MS
from argia.prologis import metering as M

V2 = pathlib.Path(__file__).resolve().parents[2]
DAY = dt.date(2026, 12, 10)
UTC = dt.timezone.utc


def site(code="AAA00001", kwp=400.0, lat=19.6, lon=-99.2, **kw):
    d = dict(code=code, name=code, kwp=kwp, lat=lat, lon=lon, status="operating", operating=True, scheme="", market="TEST", city="Test")
    return types.SimpleNamespace(**{**d, **kw})


@pytest.fixture(autouse=True)
def _no_provider():
    M.set_provider(None)
    yield
    M.set_provider(None)


# ------------------------------------------------------------ an invented Hark
class FakeHark:
    """Two plants. AAA00001: 4 inverters (one dead), sensors, weather. BBB00002-1: silent since 12:00."""

    def __init__(self, end: float, dead=("inverter_4",), limit=100.0):
        self.end, self.dead, self.limit, self.calls = end, dead, limit, []
        self.now = 0.0
        self.sites = [{"id": "s1", "name": "AAA00001 ", "customMetadata": {"energyManagement": "zeroExportLimit"}},
                      {"id": "s2", "name": "BBB00002-1", "customMetadata": {}}, {"id": "s9", "name": "Z - Demo", "customMetadata": {}}]
        self.eq = [("i%d" % k, "s1", f"inverter_{k}", ["inverter"], {}, {"MaxActivePower": 100000}) for k in range(1, 5)]
        self.eq += [("arr", "s1", "pv_array", ["inverter"], {}, {}), ("old", "s1", "inverter_1(old)", ["inverter"], {}, {}),
                    ("ghi", "s1", "pyranometer_GHI_1", ["irradiance"], {"surfaceTilt": 0}, {}),
                    ("poa", "s1", "pyranometer_POA_1", ["irradiance"], {"surfaceTilt": 10}, {}),
                    ("w", "s1", "weather_station", ["weather"], {}, {}), ("j1", "s2", "Inverter 1", ["inverter"], {}, {"MaxActivePower": 100000}),
                    ("z", "s9", "inverter_1", ["inverter"], {}, {})]
        self.pts = {"inverter": ["acActivePower", "acActiveEnergyExported", "dynamic_active_power_limit", "pvInverterOperatingState"],
                    "py": ["irradiance", "status"], "w": ["air_temperature", "relative_humidity", "wind_speed", "precipitation_intensity"]}

    def sun(self, ts):
        t = (dt.datetime.fromtimestamp(ts, UTC) + H.MX).replace(tzinfo=None)
        return 0.9 * M.clear_sky_ghi(M.sun_elevation(19.6, -99.2, t))

    def value(self, dev, pt, ts):
        if dev.startswith("j") and ts > H.day_start(DAY) + 12 * 3600:
            return None
        if pt == "irradiance":
            return self.sun(ts) if self.sun(ts) > 0 else -2.0
        if pt == "acActivePower":
            return 0.0 if f"inverter_{dev[1:]}" in self.dead and dev[0] == "i" else 100.0 * 0.8 * self.sun(ts)
        if pt == "acActiveEnergyExported":
            return 5e6 + (0.0 if f"inverter_{dev[1:]}" in self.dead and dev[0] == "i" else self.energy(ts))
        if pt == "dynamic_active_power_limit":
            return self.limit
        return {"air_temperature": 21.0, "relative_humidity": 30.0, "wind_speed": 2.0, "precipitation_intensity": 0.0}.get(pt)

    _e = {}

    def energy(self, ts):
        """Wh since the day before the test day, minute by minute."""
        if not FakeHark._e:
            s, t = 0.0, H.day_start(DAY - dt.timedelta(days=1))
            for k in range(3 * 1440 + 1):
                FakeHark._e[t + k * 60] = s
                s += 100.0 * 0.8 * max(0.0, self.sun(t + k * 60)) / 60.0
        return FakeHark._e[ts - ts % 60]

    def open(self, req, timeout):
        assert req.get_header("X-api-key") == "k"
        u = urllib.parse.urlsplit(req.full_url)
        q = urllib.parse.parse_qs(u.query)
        p = u.path.replace("/public-api", "")
        self.calls.append(p)
        if p == "/v1/sites":
            out = {"items": self.sites}
        elif p == "/v1/equipment":
            n, k = int(q["pageNumber"][0]), int(q["pageSize"][0])
            rows = [{"id": a, "siteId": b, "name": c_, "tags": d, "metadata": e, "customMetadata": f} for a, b, c_, d, e, f in self.eq]
            out = {"items": rows[(n - 1) * k:n * k]}
        elif p.endswith("/points"):
            d = p.split("/")[3]
            out = [{"id": x} for x in self.pts["w" if d == "w" else ("py" if d in ("ghi", "poa") else "inverter")]]
        elif p.endswith("/metrics"):
            d = p.split("/")[3]
            a, b = (H._epoch(q[k][0]) for k in ("fromUtc", "toUtc"))
            assert b - a <= H.MAX_DAYS * 86400 and len(q["pointId"]) <= H.MAX_POINTS
            out = []
            for pt in q["pointId"]:
                rows = [{"ts": H._iso(t).replace("Z", ".000Z"), "v": self.value(d, pt, t)} for t in range(a - a % 60, int(min(b, self.end)), 60)]
                rows = [r for r in rows if r["v"] is not None]
                if rows:
                    out.append({"pointId": pt, "data": rows[::-1]})
        elif p == "/v1/alarms":
            out = {"items": [{"id": "a1", "subject": {"siteId": "s1", "equipmentName": "inverter_4"}, "alarmRuleName": "Test rule", "severity": "critical",
                              "openedUtc": "2026-12-01T10:00:00Z"}, {"id": "a2", "subject": {"siteId": "s9"}}]}
        else:
            return 404, {}, b""
        return 200, {"Content-Encoding": "gzip"}, gzip.compress(json.dumps(out).encode())

    def client(self):
        return H.Client("k", opener=self.open, pause=0, sleep=lambda s: None)


SITES = [site(), site("BBB00002", 100.0), site("CCC00003", 200.0)]


def loaded(tmp_path, hour=14.0, **kw):
    now = H.day_start(DAY) + int(hour * 3600)
    f = FakeHark(now, **kw)
    path = str(tmp_path / "hark.db")
    c = H.connect(path)
    api = f.client()
    H.inventory(c, api, [s.code for s in SITES], log=lambda m: None)
    t = H.backfill(c, api, DAY - dt.timedelta(days=1), DAY, log=lambda m: None)
    # the store reads the real clock for "now": limit to the invented one
    MS.derive(c, SITES, t, now)
    c.close()
    return path, now, f


# ------------------------------------------------------------ the client
def test_client_waits_after_429_and_gives_up_on_401():
    slept, seq = [], [(429, {"RateLimit-Reset": "7"}, b""), (200, {}, b"[1]")]
    c = H.Client("k", opener=lambda r, t: seq.pop(0), pause=0, sleep=slept.append)
    assert c.get("/x") == [1] and 7 in slept
    n = []
    c = H.Client("k", opener=lambda r, t: (n.append(1), (401, {}, b""))[1], pause=0, sleep=lambda s: None)
    with pytest.raises(H.HarkError) as e:
        c.get("/x")
    assert len(n) == 1 and "401" in str(e.value) and "k" not in str(e.value).split()      # one try, the key is not in the message


def test_client_keeps_under_the_limit():
    t = [0.0]
    c = H.Client("k", opener=lambda r, x: (200, {}, b"[]"), pause=0.66, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    for _ in range(100):
        c.get("/x")
    assert t[0] >= 60.0                                   # 100 requests never within one minute


def test_paging_stops_when_the_page_number_is_ignored():
    page = [{"id": i} for i in range(100)]
    c = H.Client("k", opener=lambda r, t: (200, {}, json.dumps({"items": page}).encode()), pause=0, sleep=lambda s: None)
    assert len(c.pages("/v1/equipment")) == 100 and c.calls == 2


def test_no_key_no_client():
    with pytest.raises(H.HarkError):
        H.Client("")


# ------------------------------------------------------------ names and codes
@pytest.mark.parametrize("name,tilt,kind", [
    ("inverter_1", None, "inverter"), ("Inverter 12", None, "inverter"), ("Leader Inverter", None, "inverter"), ("inverter_3(old)", None, ""),
    ("inverter_12_alarms", None, ""), ("pv_array", None, ""), ("Pv_array", None, ""), ("pyranometer_POA_2", 10, "poa"), ("pyranometer__POA_2", None, "poa"),
    ("pyranometer_GHI_1", 0, "ghi"), ("pyranometer_1", 0, "ghi"), ("pyranometer_2", 8, "poa"), ("pyranometer_2", None, "sun"), ("test_pyra", 0, ""),
    ("weather_station", None, "weather"), ("dust_iq", None, "soiling"), ("AAA00001_SOLAREDGE_GEN_METER_T1", None, "gen_meter"),
    ("AAA00001_PHX_CLIENT_LOAD_METER_X_T1", None, "client_meter"), ("AAA00001_JANITZA_LOAD_METER_T1", None, "load_meter"), ("Demo PV", None, "")])
def test_kind_of(name, tilt, kind):
    assert H.kind_of(name, [], tilt) == kind


def test_match_code():
    codes = ["AAA00001", "BBB00002-1", "BBB00002-2", "CCC00003"]
    assert H.match_code("aaa00001 ", codes) == "AAA00001"
    assert H.match_code("BBB00002-1", codes) == "BBB00002-1" and H.match_code("BBB00002-2", codes) == "BBB00002-2"
    assert H.match_code("CCC00003-1", codes) == "CCC00003"
    assert H.match_code("CCC00003-2", codes) == "" and H.match_code("Z - Demo", codes) == ""


# ------------------------------------------------------------ slots
def test_slots_mean_last_and_mexico_city_day():
    t = H.day_start(DAY)
    assert dt.datetime.fromtimestamp(t, UTC).hour == 6
    s = H.to_slots([(t + 60, 10.0), (t, 20.0), (t + 299, 30.0), (t + 300, 5.0), (t - 1, 7.0), (t + 400, float("nan"))], False)
    assert s == {(DAY, 0): 20.0, (DAY, 1): 5.0, (DAY - dt.timedelta(days=1), 287): 7.0}
    assert H.to_slots([(t + 60, 10.0), (t, 20.0)], True) == {(DAY, 0): 10.0}


def test_a_slot_read_again_is_replaced_not_added(tmp_path):
    c = H.connect(str(tmp_path / "x.db"))
    for v in (100.0, 250.0):
        H.put(c, 1, "acActivePower", {(DAY, 100): v})
    a = H.get(c, 1, "acActivePower", DAY)
    assert a[100] == 250.0 and sum(x == x for x in a) == 1


def test_a_big_counter_keeps_every_wh():
    v = [float("nan")] * 288
    v[5] = 141238463.0
    assert H.unpack(H.pack(v, "acActiveEnergyExported"), "acActiveEnergyExported")[5] == 141238463.0


# ------------------------------------------------------------ energy from the counter
def _nan():
    return [H.NAN] * 288


def test_counter_day_starts_at_the_evening_before():
    p, d = _nan(), _nan()
    p[287], d[0], d[150], d[287] = 1000e3, 1000e3, 1200e3, 1300e3
    assert MS.counter_kwh(p, d) == pytest.approx(300.0)


def test_counter_reset_and_jump_are_not_energy():
    d = _nan()
    d[100], d[101], d[102], d[103] = 900e3, 905e3, 0.0, 5e3            # replaced inverter: 5 + 5
    assert MS.counter_kwh(_nan(), d) == pytest.approx(10.0)
    d[104] = 900e3                                                    # back to the old counter: impossible in 5 minutes
    assert MS.counter_kwh(_nan(), d) == pytest.approx(10.0)


def test_an_old_reading_is_not_the_evening_before():
    p, d = _nan(), _nan()
    p[140], d[120], d[121] = 1000e3, 1400e3, 1401e3                   # nothing between yesterday 11:40 and today 10:00
    assert MS.counter_kwh(p, d) == pytest.approx(1.0)
    assert MS.counter_kwh(p, _nan()) is None


# ------------------------------------------------------------ sun
def test_negative_night_values_and_a_dead_sensor():
    clear = MS.clear_sky(19.6, -99.2, DAY)
    good = [0.9 * x if x > 0 else -3.0 for x in clear]
    part = [v if i < 130 else H.NAN for i, v in enumerate(good)]
    m = MS.merge_sun([good, part], clear, 288)
    assert m[0] == 0.0 and m[144] == pytest.approx(good[144])          # the half-day sensor is not averaged in
    assert MS.merge_sun([part], clear, 288) is None
    assert MS.sun_check(good, good, clear, 288) == ""
    assert MS.sun_check([0.4 * x for x in good], good, clear, 288) == "poa_ghi"
    assert MS.sun_check(None, [1.4 * x for x in clear], clear, 288) == "ghi_high"
    assert MS.sun_check([0.0] * 288, None, clear, 288) == "zero"


def test_down_needs_a_whole_hour_of_known_sunny_zeros():
    sun = [True] * 20
    assert MS.down_since([0.0] * 12, sun[:12])
    assert not MS.down_since([0.0] * 11, sun[:11])
    assert not MS.down_since([0.0] * 11 + [500.0], sun[:12])
    assert not MS.down_since([0.0] * 6 + [H.NAN] * 6, sun[:12])       # no reading is not a zero
    assert not MS.down_since([0.0] * 12, [False] * 12)                # nor is the night


# ------------------------------------------------------------ the whole way
def test_from_hark_to_the_platform(tmp_path):
    path, now, f = loaded(tmp_path)
    m = MS.provider(path)
    y = m.day("AAA00001", 400.0, DAY - dt.timedelta(days=1))
    exp = 3 * f.energy(H.day_start(DAY) - 60) / 1000
    assert y.has_data and y.kwh == pytest.approx(exp, rel=0.005)
    assert y.availability == pytest.approx(0.75, abs=0.01)             # one inverter of four is dead
    assert y.pr == pytest.approx(0.6, abs=0.01)                        # 0.8 on three of four
    assert y.completeness == pytest.approx(1.0, abs=0.01) and y.irr_ok and not y.limited
    assert y.expected_kwh == pytest.approx(400 * 0.8 * y.irr_kwh_m2, abs=0.1)
    t = m.day("AAA00001", 400.0, DAY)
    assert 0 < t.kwh < y.kwh and t.series[-1][0] < "14:00"
    loc = (dt.datetime.fromtimestamp(now, UTC) + H.MX).replace(tzinfo=None)
    x = m.live(SITES[0], loc)
    assert x.status == "inverter_fault" and [d["n"] for d in x.now["down"]] == ["inverter_4"]
    assert x.now["down"][0]["since"] == (DAY - dt.timedelta(days=1)).isoformat() and x.now["temp"] == 21.0
    assert x.kw_now == pytest.approx(3 * 0.1 * 0.8 * f.sun(now - 60), rel=0.02)
    b = m.live(SITES[1], loc)                                          # silent since 12:00
    assert b.status == "comm_loss" and b.kw_now is None and b.last_seen == "12:00"
    assert m.live(SITES[2], loc).status == "not_connected"
    hz = {a["code"] for a in m.hark_alarms()}
    assert hz == set()
    c = H.connect(path)
    assert H.read_alarms(c, f.client()) == 1 and m.hark_alarms()[0]["device"] == "inverter_4"


def test_backfill_twice_gives_the_same_numbers(tmp_path):
    path, now, f = loaded(tmp_path)
    one = MS.provider(path).history("AAA00001", 400.0, DAY, 5)
    c = H.connect(path)
    MS.derive(c, SITES, H.backfill(c, f.client(), DAY - dt.timedelta(days=1), DAY, log=lambda m: None), now)
    two = MS.provider(path).history("AAA00001", 400.0, DAY, 5)
    assert one == two and [d.day for d in one] == [DAY - dt.timedelta(days=1), DAY]       # no day before the first reading


def test_refresh_continues_where_it_stopped(tmp_path):
    path, now, f = loaded(tmp_path, hour=12.0)
    later = now + 1200
    f.end = later
    c = H.connect(path)
    n0 = len(f.calls)
    t = H.refresh(c, f.client(), later, log=lambda m: None)
    MS.derive(c, SITES, t, later)
    assert t["AAA00001"] == {DAY} and len(f.calls) - n0 == 8            # 5 inverters, 2 sensors, 1 weather station: one request each
    whole, now2, _ = loaded(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, hour=12 + 1 / 3)
    a, b = (MS.provider(p).day("AAA00001", 400.0, DAY) for p in (path, whole))
    assert a.kwh == b.kwh and a.series == b.series                      # in pieces or at once: the same day


def test_refresh_stops_when_hark_refuses_everything(tmp_path):
    path, now, f = loaded(tmp_path)
    c = H.connect(path)
    bad = H.Client("k", opener=lambda r, t: (401, {}, b""), pause=0, sleep=lambda s: None)
    c.execute("UPDATE hk_dev SET name=name||hark_id")
    for i in range(20):
        c.execute("INSERT INTO hk_dev (hark_id, code, name, kind, points) VALUES (?,?,?,?,?)", (f"x{i}", "AAA00001", f"inverter_{i + 10}", "inverter", '["acActivePower"]'))
    with pytest.raises(H.HarkError):
        H.refresh(c, bad, now, log=lambda m: None)
    assert bad.calls == 10
    assert MS.provider(path).day("AAA00001", 400.0, DAY).has_data        # what was read stays


def test_a_limited_plant_is_marked(tmp_path):
    path, now, f = loaded(tmp_path, limit=40.0, dead=())
    M.set_provider(MS.provider(path))
    h = M.history(SITES[0], DAY, 2)
    assert all(d.limited for d in h) and M.summarize(SITES[0], h).limited
    row = M.site_stats(SITES[:1], dt.datetime.combine(DAY, dt.time(14)))[0]
    assert row["irr_kwp"] == 0 and M.selection_kpis([row])["pr_sites"] == 0      # its PR is not in the portfolio's


def test_held_at_zero_by_the_limit_is_not_a_dead_inverter(tmp_path):
    path, now, f = loaded(tmp_path, limit=0.0, dead=("inverter_1", "inverter_2", "inverter_3", "inverter_4"))
    m = MS.provider(path)
    loc = (dt.datetime.fromtimestamp(now, UTC) + H.MX).replace(tzinfo=None)
    x = m.live(SITES[0], loc)
    assert x.status == "not_producing" and all(d["held"] for d in x.now["down"])
    assert m.day("AAA00001", 400.0, DAY).availability is None              # ordered to stand still: neither up nor off
    x = AL.evaluate(m.snapshot(SITES[0], loc))[0][0]
    assert x.detail.startswith("held at 0 % by the output limit") and x.severity == "warning"      # v429: no critical mail for an order
    (tmp_path / "c").mkdir()
    path, now, f = loaded(tmp_path / "c", limit=55.0)
    d = MS.provider(path).now("AAA00001")["down"]                          # limited to 55 % but at zero: a fault
    assert [(i["n"], i["held"]) for i in d] == [("inverter_4", False)]


def test_last_heard_finds_the_date_of_a_silent_inverter(tmp_path):
    path, now, f = loaded(tmp_path)
    c = H.connect(path)
    c.execute("UPDATE hk_dev SET last_ts=NULL WHERE code='BBB00002'")
    c.commit()
    n0 = len(f.calls)
    assert H.last_heard(c, f.client(), now + 65 * 86400, log=lambda m: None) == 1 and len(f.calls) - n0 == 3     # third window back
    last = c.execute("SELECT last_ts FROM hk_dev WHERE code='BBB00002'").fetchone()[0]
    assert last == H.day_start(DAY) + 12 * 3600


# ------------------------------------------------------------ totals, alarms, no mixing
def test_a_day_without_data_is_not_zero(tmp_path):
    path, now, f = loaded(tmp_path)
    M.set_provider(MS.provider(path))
    h = M.history(SITES[2], DAY, 30)
    s = M.summarize(SITES[2], h)
    assert len(h) == 2 and s.days == 0 and s.pr is None and s.availability is None
    k = M.portfolio_kpis(SITES, dt.datetime.combine(DAY, dt.time(14)), 2)
    assert k["operating"] == 3 and k["reporting"] == 1 and k["pr_sites"] == 1 and k["alerts"] == 2
    assert k["availability_30d"] == pytest.approx((0.75 * 400 + 1.0 * 100) / 500, abs=0.01)


def test_measured_is_never_mixed_with_the_simulation(tmp_path):
    assert M.source_for(None) == "sample" and MS.provider(str(tmp_path / "none.db")) is None
    p = str(tmp_path / "empty.db")
    H.connect(p).close()
    M.set_provider(MS.provider(p))                                     # an empty store shows no data, not the simulation
    assert M.source_for(None) == "measured"
    assert not M.day_result("AAA00001", 19.6, -99.2, 400.0, DAY).has_data
    assert M.live(SITES[0], dt.datetime.combine(DAY, dt.time(12))).status == "not_connected"
    assert M.portfolio_kpis(SITES, dt.datetime.combine(DAY, dt.time(12)))["mwh_30d"] == 0


def test_alarm_snapshots(tmp_path):
    path, now, f = loaded(tmp_path)
    m = MS.provider(path)
    loc = (dt.datetime.fromtimestamp(now, UTC) + H.MX).replace(tzinfo=None)
    f1, ev = AL.evaluate(m.snapshot(SITES[0], loc))
    assert [x.kind for x in f1] == ["production_loss"] and "inverter_4 (at zero since 2026-12-09)" in f1[0].detail
    assert f1[0].kw_lost == pytest.approx(100 * 0.8 * f.sun(now) / 1000, rel=0.05)
    f2, _ = AL.evaluate(m.snapshot(SITES[1], loc))
    assert [x.kind for x in f2] == ["comm_loss"] and "no data since 10 Dec 2026 12:00" in f2[0].detail
    assert m.snapshot(SITES[2], loc) is None                            # not in Hark: nothing to judge
    s50 = m.snapshot(SITES[1], loc - dt.timedelta(minutes=65))          # 55 minutes of silence: not yet
    assert AL.evaluate(s50)[0] == []


def test_low_output_alone_raises_no_hourly_alarm():
    s = AL.Snapshot("X", 400.0, True, 20.0, 300.0, "clear_sky", 5.0, comm_limit_min=60.0)
    assert AL.evaluate(s)[0] == []


def test_job_runs_and_locks(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("prologis_hark", V2 / "scripts" / "prologis_hark.py")
    job = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(job)
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"sites": [dict(code=s.code, name=s.code, city="T", kwp=s.kwp, lat=s.lat, lon=s.lon, status="operating") for s in SITES]}))
    monkeypatch.setenv("ARGIA_PL_REGISTRY", str(tmp_path / "gone.json"))
    monkeypatch.setenv("ARGIA_PL_HARK", str(tmp_path / "hark.db"))
    assert job.main(["--refresh"]) == 0 and "skipped" in capsys.readouterr().out      # locked volume: no store is created
    assert not (tmp_path / "hark.db").exists()
    monkeypatch.setenv("ARGIA_PL_REGISTRY", str(reg))
    now = H.day_start(DAY) + 14 * 3600
    f = FakeHark(now)
    assert job.main(["--refresh"], client=f.client(), now=now) == 0
    out = capsys.readouterr().out
    assert "2 plants" in out and "0 errors" in out
    assert MS.provider(str(tmp_path / "hark.db")).day("AAA00001", 400.0, DAY).has_data
    monkeypatch.delenv("HARK_API_KEY", raising=False)
    assert job.main(["--refresh"]) == 1 and "no Hark API key" in capsys.readouterr().out
    assert math.isfinite(MS.provider(str(tmp_path / "hark.db")).day("AAA00001", 400.0, DAY).kwh)
