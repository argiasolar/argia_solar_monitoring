"""v430 - dirt, a locked export or a fault; and one summary at every level: city > park > building > plant.
Invented plants and numbers."""
import datetime as dt
import json
import re
import types
import zlib

import pytest

pytest.importorskip("flask")

from argia.prologis import alarms as AL                          # noqa: E402
from argia.prologis import diagnose as DG                        # noqa: E402
from argia.prologis import digestmail as DM                      # noqa: E402
from argia.prologis import hark as H                             # noqa: E402
from argia.prologis import metering as M                         # noqa: E402
from argia.prologis import monthly as MR                         # noqa: E402
from argia.prologis import perfmail as PM                        # noqa: E402
from argia.prologis import places as PL                          # noqa: E402
from argia.prologis import registry as R                         # noqa: E402
from tests.unit import test_v427_real_portal as T                # noqa: E402

env, NOW, DAY, _in, _get = T.env, T.NOW, T.DAY, T._in, T._get
KWP = 600.0
END = dt.date(2026, 12, 29)
SUN = [max(0.0, 900.0 * (1 - ((i - 146) / 55.0) ** 2)) for i in range(H.SLOTS)]          # a clear day, W/m2
SUNNY = [x > 150 for x in SUN]
WOB = [(i * 7919 % 13) / 13.0 for i in range(H.SLOTS)]                                   # a building's uneven use


def site(code="AAA00001", scheme="NET METERING", operating=True, **kw):
    d = dict(code=code, name=code, kwp=KWP, scheme=scheme, operating=operating, market="TESTCITY", city="Town", park="Park One")
    return types.SimpleNamespace(**{**d, **kw})


def facts(share=0.8, use=None, lim=100.0, grid=True, kwp=KWP):
    """One day: ``share`` of the sun's power, or what the building ``use``s (kW) when it is held."""
    free = [share * kwp * x / 1000 for x in SUN]
    load = [(use or 40.0) * (0.8 + 0.4 * w) for w in WOB]
    kw = free if use is None else [min(a, b) for a, b in zip(free, load)]
    g = [[b - a for a, b in zip(kw, load)]] if grid is True else ([] if grid is None else [[grid] * H.SLOTS])
    return DG.day_facts(kwp, kw, SUN, SUNNY, [[lim if use is None else lim * (0.8 + 0.4 * w) for w in WOB]] if lim is not None else [], g)


def days(fs, prs=None, s=None, end=END):
    """Finished days from their facts; the PR given, or 0.7."""
    prs = prs or [0.7] * len(fs)
    return [M.DayResult(end - dt.timedelta(days=len(fs) - 1 - i), KWP * 5.0 * p, 5.0, KWP * 4.0, 1.0, p, None, [], completeness=1.0,
                        mode=DG.mode_of(f, KWP), facts=f, limited=(f["lim"] or 100) < 99) for i, (f, p) in enumerate(zip(fs, prs))]


# ------------------------------------------------------------ one day
def test_a_dirty_plant_follows_the_sun_and_exports_a_held_one_does_not():
    dirty = facts(share=0.45)
    assert dirty["export"] > 0.8 and dirty["corr"] > 0.99 and DG.mode_of(dirty, KWP) == "free"
    held = facts(use=60.0, lim=9.0)
    assert held["export"] == 0 and abs(held["grid"]) < 1 and held["corr"] < 0.9 and DG.mode_of(held, KWP) == "building"
    assert dirty["load"] == pytest.approx(40, abs=5) and held["load"] == pytest.approx(60, abs=6)


def test_zero_export_is_seen_without_a_limit_reading():
    f = facts(use=60.0, lim=None)                                                        # inverters that report no limit
    assert f["lim"] is None and DG.mode_of(f, KWP) == "building"
    assert DG.mode_of(facts(lim=None), KWP) == "free"


def test_held_at_zero_a_fixed_limit_and_an_empty_building():
    zero = [0.0] * H.SLOTS
    imp = DG.day_facts(KWP, zero, SUN, SUNNY, [[0.0] * H.SLOTS], [[25 + w for w in WOB]])
    assert DG.mode_of(imp, KWP) == "held"                                                # the building buys 25 kW, the plant stands still
    empty = DG.day_facts(KWP, zero, SUN, SUNNY, [[0.0] * H.SLOTS], [[1 + 2 * w for w in WOB]])
    assert DG.mode_of(empty, KWP) == "building"                                          # nothing to feed: right
    wrong = DG.day_facts(KWP, zero, SUN, SUNNY, [[0.0] * H.SLOTS], [[-3 - 2 * w for w in WOB]])
    assert DG.mode_of(wrong, KWP) == "held"                                              # "exports" without producing: the meter is wrong
    fix = DG.day_facts(KWP, [60.0 if s else 0.0 for s in SUNNY], SUN, SUNNY, [[15.0] * H.SLOTS], [[H.NAN] * H.SLOTS])
    assert fix["fixed"] and fix["meter"] == "silent" and DG.mode_of(fix, KWP) == "fixed"


def test_a_stuck_meter_and_missing_data_prove_nothing():
    f = DG.day_facts(KWP, [0.7 * KWP * x / 1000 for x in SUN], [None] * H.SLOTS, SUNNY, [], [[-1.2] * H.SLOTS])
    assert f["meter"] == "stuck" and f["grid"] is None and DG.mode_of(f, KWP) is None
    gap = DG.day_facts(KWP, [None] * H.SLOTS, SUN, SUNNY, [], [])
    assert DG.mode_of(gap, KWP) is None and DG.mode_of(None, KWP) is None


# ------------------------------------------------------------ the verdict
def test_slow_decline_is_dirt():
    n = 20
    v = DG.verdict(site(), days([facts(0.75 - 0.01 * i) for i in range(n)], [0.75 - 0.01 * i for i in range(n)]))
    assert v.code == "gradual" and v.step is None and 0.15 < v.loss < 0.30 and v.lost_kwh > 200
    txt = " ".join(e for e, _ in v.evidence)
    assert "a little less every day" in txt and "not locked" in txt and "peak power fell too" in txt


def test_a_step_is_not_dirt():
    p = [0.72] * 12 + [0.60] * 8
    v = DG.verdict(site(), days([facts(x) for x in p], p))
    assert v.code == "step" and v.step_day == END - dt.timedelta(days=7) and "in one step" in v.evidence[0][0]


def test_only_the_pr_fell_so_the_sensor_is_the_suspect():
    p = [0.75 - 0.01 * i for i in range(20)]
    fs = [facts(0.75) for _ in p]
    for i, f in enumerate(fs):
        f["peak"] = 400.0 + 2 * (i * 37 % 20)                                                  # below the inverters' maximum, and not falling
    assert DG.verdict(site(), days(fs, p)).code == "sensor"
    for f in fs:
        f["peak"] = 400.0                                                                # always at the maximum: the peak cannot tell
    v = DG.verdict(site(), days(fs, p))
    assert v.code == "gradual" and v.peak is None


def test_export_locked_against_the_contract_with_its_date_and_the_buildings_use():
    fs = [facts() for _ in range(12)] + [facts(use=6.0, lim=1.5) for _ in range(8)]
    v = DG.verdict(site(), days(fs, [0.7] * 12 + [0.02] * 8))
    assert v.code == "locked" and v.since == END - dt.timedelta(days=7)
    txt = " ".join(e for e, _ in v.evidence)
    assert "nothing goes to the grid since 22 Dec" in txt and re.search(r"use fell too: about (39|40|41) kW before, 6 kW now", txt)
    assert DG.verdict(site(scheme="ZERO EXPORT"), days(fs)).code == "limited"            # as the contract says
    assert DG.verdict(site(), days(fs), connected=False).code == "not_interconnected"    # ARGIA knows better than the registry
    assert DG.verdict(site(operating=False, scheme=""), days(fs)).code == "not_interconnected"


def test_a_zero_export_plant_that_exports_and_one_with_an_active_limit():
    v = DG.verdict(site(scheme="ZERO EXPORT"), days([facts() for _ in range(10)]))
    assert v.code == "exports" and v.evidence[0][0].startswith("Registered as zero export")
    v = DG.verdict(site(scheme="ZERO EXPORT"), days([facts(lim=80.0) for _ in range(10)]))
    assert v.code == "limited"                                                           # limit in use: its PR is not judged


def test_stopped_silent_and_no_instruments():
    z = [0.0] * H.SLOTS
    dead = [DG.day_facts(KWP, z, SUN, SUNNY, [], []) for _ in range(5)]
    v = DG.verdict(site(), days([facts(lim=None)] * 5 + dead, [0.7] * 5 + [0.0] * 5))
    assert v.code == "stopped" and v.since == END - dt.timedelta(days=4)
    h = days([facts()] * 5)
    h[-1] = M.DayResult(END, 0.0, 0.0, 0.0, None, None, None, [], has_data=False, completeness=0.0)
    assert DG.verdict(site(), h).code == "no_data"
    blind = DG.day_facts(KWP, [300.0 * s for s in SUNNY], [None] * H.SLOTS, SUNNY, [], [])
    assert DG.verdict(site(), days([blind] * 8)).code == "unknown"


def test_the_neighbours_are_evidence():
    fall = [0.75 - 0.01 * i for i in range(20)]
    a, b, c = site("A"), site("B"), site("C", market="ELSEWHERE", city="Far")
    clean = [0.62] * 10 + [0.76] * 10
    va, vb, vc = (DG.verdict(s, days([facts(x) for x in p], p)) for s, p in ((a, fall), (b, clean), (c, fall)))
    assert vb.code == "ok" and len(vb.rises) == 1 and "typical after a cleaning" in " ".join(e for e, _ in vb.evidence)
    items = [(a, va), (b, vb), (c, vc)]
    DG.compare(items, PL.Places([a, b, c]).city_key)
    assert "B +23 %" in va.evidence[-1][0] and "Nearby" not in " ".join(e for e, _ in vc.evidence)
    p = [0.72] * 12 + [0.60] * 8
    v1, v2 = (DG.verdict(s, days([facts(x) for x in p], p)) for s in (a, b))
    DG.compare([(a, v1), (b, v2)], PL.Places([a, b]).city_key)
    assert "The same step on the same day at B" in v1.evidence[-1][0]


def test_every_verdict_has_words_in_both_languages():
    assert all(len(v) == 5 and all(v) for v in DG.TITLES.values())
    assert all(chr(0x2013) not in x and chr(0x2014) not in x for v in DG.TITLES.values() for x in v)


# ------------------------------------------------------------ alarms
def test_the_alarm_names_the_cause():
    fs = [facts() for _ in range(12)] + [facts(use=6.0, lim=1.5) for _ in range(8)]
    h = days(fs, [0.7] * 12 + [0.02] * 8)
    f, ok = AL.evaluate_measured_day(site(), h, DG.verdict(site(), h))
    assert ok and f.detail.startswith("Export locked: The registry says NET METERING") and DM.group_of({"kind": f.kind, "detail": f.detail}) == "setting"
    assert AL.evaluate_measured_day(site(), h, DG.verdict(site(), h, connected=False)) == (None, True)     # known: no alarm
    p = [0.75 - 0.012 * i for i in range(20)]
    h = days([facts(x) for x in p], p)
    f, _ = AL.evaluate_measured_day(site(), h, DG.verdict(site(), h))
    assert re.match(r"PR \d+ % now, \d+ % at its best this month. Dirt likely, about \d+ kWh a day less$", f.detail) and DM.group_of({"kind": f.kind, "detail": f.detail}) == "low"


# ------------------------------------------------------------ places
def reg():
    s = lambda code, name, park, city, market, st="operating": R.Site(code, name, park, city, "", "", 100.0, "Q1", st, 19.6, -99.2, market=market)      # noqa: E731
    return [s("X1", "Alpha Bldg 10", "Parque Álamo", "Izcalli", "MEXICO"), s("X2", "Alpha Bldg 2", "Parque Alamo", "Izcalli", ""),
            s("Y1-1", "Beta Ctr #4, system 1", "Beta Center", "Rey", "REYNOSA"), s("Y1-2", "Beta Ctr #4, system 2", "Beta Center", "Rey", "REYNOSA"),
            s("Z1", "Gamma 1", "", "Lonely Town", "", "pre_pto")]


def test_the_tree():
    pl = PL.Places(reg())
    assert [(c.name, [p.name for p in c.children]) for c in pl.root.children][1:] == [("Mexico City", ["Parque Alamo"]), ("Reynosa", ["Beta Center"])]
    assert [s.code for s in pl.find("mexico-city")[0].sites] == ["X2", "X1"]             # Bldg 2 before Bldg 10; a town takes its neighbours' market
    b, way = pl.find("reynosa/beta-center/Y1")
    assert b.level == "building" and b.name == "Beta Ctr #4" and [w.level for w in way] == ["all", "city", "park", "building"]
    assert pl.find("reynosa/nothing") is None and pl.find("")[0] is pl.root and pl.of("Y1-2").key == "reynosa/beta-center/Y1/Y1-2"
    assert sorted(s.code for c in pl.root.children for p in c.children for s in p.sites) == sorted(s.code for s in reg())      # nobody lost, nobody twice
    assert PL.grouped(reg(), ["Y1-1"]) == [("Reynosa", "Beta Center", ["Y1-1"])]


# ------------------------------------------------------------ the pages
def fill(env, fs, prs=None):
    """30 finished days for TST003 in the store."""
    c = H.connect(str(env[2] / "hark.db"))
    ser = zlib.compress(json.dumps([[None] * H.SLOTS, [None] * H.SLOTS]).encode())
    for d in days(fs, prs, end=DAY - dt.timedelta(days=1)):
        c.execute("INSERT OR REPLACE INTO pl_day (code, day, kwh, irr, avail, completeness, limited, series, updated) VALUES ('TST003',?,?,?,1,1,0,?,0)",
                  (d.day.isoformat(), d.kwh, 5.0, ser))
        c.execute("INSERT OR REPLACE INTO pl_diag VALUES ('TST003',?,?,?)", (d.day.isoformat(), d.mode or "", json.dumps(d.facts)))
    c.commit()
    c.close()


def tiles(h):
    return re.findall(r'<(?:div|span) class="v"[^>]*>([^<]*)<small>', h.split('class="hero"')[1].split('class="kpx"')[0].split("</div></div></div></div>")[0])


def total(h):
    return re.findall(r"<td[^>]*>(?:<b>)?([^<]*)", h.split('class="sum"')[1].split("</tr>")[0])


def test_the_summary_is_the_sum_of_its_lines_at_every_level(env):
    p = [0.60] * 9
    fill(env, [facts(x) for x in p], p)
    cl = _in(env, "operator")
    rg = R.load(str(env[2] / "registry.json"))
    pl = PL.Places(rg.sites)
    for at in [""] + [n.key for _, n in PL.lines(pl.root) if n.level != "plant"]:
        h = _get(cl, "/?at=" + at)
        n = pl.find(at)[0]
        rows = M.site_stats(n.sites, NOW)
        k = M.selection_kpis(rows)
        t = total(h)
        assert t[2] == f"{k['kwp']:,.0f}" and t[5] == f"{k['mwh_30d']:,.1f}", at
        assert (f"{k['pr_30d'] * 100:.1f}" if k["pr_sites"] else "-") in tiles(h) and t[8] == (f"{k['pr_30d'] * 100:.1f}%" if k["pr_sites"] else "-")
        for s in rg.sites:                                                               # its plants and no others
            assert (f'<a href="/sites/{s.code}/">' in h.split('id="ptree"')[1].split("</table>")[0]) == (s in n.sites), (at, s.code)
    assert cl.get("/?at=nowhere").status_code == 404
    r = cl.get("/?at=" + pl.of("TST001").key)
    assert r.status_code == 302 and r.headers["Location"].endswith("/sites/TST001/")


def test_the_plants_page_starts_with_its_performance(env):
    h = _get(_in(env, "operator"), "/sites/TST001/")
    assert h.index('class="pnav') < h.index('class="hero"') < h.index('id="monitoring"') < h.index("Power today") < h.index("Last 30 days") < h.index('id="tickets"') < h.index('id="location"')
    assert len(tiles(h)) == 6


def test_two_systems_on_one_roof_are_shown_line_by_line(env):
    f = env[2] / "registry.json"
    d = json.loads(f.read_text())
    d["sites"][2].update(code="TWN001-1", name="Twin Bldg, system 1")
    d["sites"][3].update(code="TWN001-2", name="Twin Bldg, system 2", park=d["sites"][2]["park"])
    f.write_text(json.dumps(d))
    cl = _in(env, "viewer")
    h = _get(cl, "/sites/TWN001-1/")
    t = h.split('id="ptree"')[1].split("</table>")[0]
    assert "system 1" in t and "system 2" in t and 'class="sum"' in t and 'class="here"' in t
    assert 'id="ptree"' not in _get(cl, "/sites/TST001/")


def test_argia_sees_the_finding_and_prologis_does_not(env):
    p = [0.75 - 0.03 * i for i in range(9)]
    fill(env, [facts(x) for x in p], p)
    cl = _in(env, "operator")
    home, one = _get(cl, "/"), _get(cl, "/sites/TST003/")
    assert "Why plants make less" in home and "Dirt likely" in home and "a little less every day" in one and 'id="why"' in one
    cl.set_cookie("pl_lang", "es")
    assert "Suciedad probable" in _get(cl, "/")
    cl = _in(env, "manager")
    for u in ("/", "/sites/TST003/", "/sites/", "/?at=mexico-city"):
        r = cl.get(u)
        if r.status_code == 404:
            continue
        h = r.get_data(as_text=True)
        assert not re.search(r"Dirt likely|Why plants make less|What the instruments|Export locked|/interconnection", h), u


def test_argia_marks_a_plant_as_not_interconnected(env):
    f = env[2] / "registry.json"
    d = json.loads(f.read_text())
    next(s for s in d["sites"] if s["code"] == "TST003")["scheme"] = "NET METERING"
    f.write_text(json.dumps(d))
    fill(env, [facts(use=30.0, lim=5.0) for _ in range(9)], [0.05] * 9)
    cl = _in(env, "operator")
    h = _get(cl, "/sites/TST003/")
    assert "Export locked" in h and "Mark: not interconnected yet" in h and "limited output" in h
    tok = re.search(r'name="_?csrf[^"]*" value="([^"]+)"', h)
    name = re.search(r'<input type="hidden" name="([^"]*csrf[^"]*)"', h).group(1)
    assert cl.post("/sites/TST003/interconnection", data={"off": "1"}).status_code in (400, 403)            # without the token
    assert cl.post("/sites/TST003/interconnection", data={"off": "1", name: tok.group(1)}).status_code == 302
    h = _get(cl, "/sites/TST003/")
    assert "Not interconnected yet" in h and "Export locked" not in h and "It is interconnected" in h
    m = _in(env, "manager")
    t2 = re.search(r'name="[^"]*csrf[^"]*" value="([^"]+)"', _get(m, "/tickets/new")).group(1)
    assert m.post("/sites/TST003/interconnection", data={"off": "", name: t2}).status_code == 403


def test_lists_and_reports_stand_under_their_city_and_park(env):
    cl = _in(env, "operator")
    rg = R.load(str(env[2] / "registry.json"))
    pl = PL.Places(rg.sites)
    for u in ("/sites/", "/sites/meters/?m=2026-12", "/availability/?m=2026-12", "/availability/annual", "/reports/2026-12/", "/alarms/review"):
        h = _get(cl, u)
        assert h.count('class="lv-city"') == 1 and h.count('class="lv-park"') == len({s.park for s in rg.sites}), u
        at = [h.index(f"<b>{n.name}</b>") for _, n in PL.lines(pl.root) if n.level == "park"]
        assert at == sorted(at), u
    h = _get(cl, "/reports/2026-12/")
    d = MR.build(_db(env), rg, "2026-12", DAY)
    assert total(h)[2] == f"{d['portfolio']['kwh']:,.0f}"
    z = MR.group_sum(d["sites"])
    assert z["kwh"] == pytest.approx(d["portfolio"]["kwh"], abs=0.5) and z["pr"] == d["portfolio"]["pr"] and z["irr_kwh_m2"] == d["portfolio"]["irr_kwh_m2"]
    sh = dict(MR.workbook_sheets(d, {}, rg.sites))
    assert sh["By location"][-1][0] == "TOTAL" and sum(r[5] for r in sh["By location"][1:-1] if r[2] == "SUBTOTAL" and not r[1]) == pytest.approx(z["kwh"], abs=1)


def _db(env):
    from argia.prologis import store as S
    return S.connect(str(env[2] / "pl.db"))


def test_a_plant_locked_in_mid_month_keeps_the_pr_of_its_free_days(env):
    fs = [facts(0.7)] * 5 + [facts(use=6.0, lim=1.5)] * 4
    fill(env, fs, [0.7] * 5 + [0.02] * 4)
    env[0].metering_source()
    s = R.load(str(env[2] / "registry.json")).site("TST003")
    m = M.summarize(s, M.history(s, DAY - dt.timedelta(days=1), 30))
    assert m.limited and m.pr == pytest.approx(0.7 * KWP / s.kwp, abs=0.01) and m.days == 9
    row = M.site_stats([s], NOW)[0]
    assert row["epr"] / row["irr_kwp"] == pytest.approx(m.pr)


# ------------------------------------------------------------ the e-mails
def test_the_performance_mail_is_a_tree_with_sums(env):
    env[0].metering_source()
    rg = R.load(str(env[2] / "registry.json"))
    d = PM.build(rg, DAY - dt.timedelta(days=1), NOW)
    assert sum(g["kwh"] or 0 for _, g, _ in d["tree"]) == pytest.approx(d["kwh"])
    for _, g, parks in d["tree"]:
        assert sum(p["plants"] for _, p, _ in parks) == g["plants"] and sum(p["kwh"] or 0 for _, p, _ in parks) == pytest.approx(g["kwh"] or 0)
    assert sum(len(xs) for _, _, parks in d["tree"] for _, _, xs in parks) == len(rg.operating)
    t, h = PM.text(d, "https://x"), PM.page(d, "https://x")
    assert t.index("Parque Lago - ") < t.index("Parque Lago Bldg 2") < t.index("Parque Norte - ") and f"Total, {len(rg.operating)} plants" in h


def test_the_digest_is_a_tree_with_a_summary(env):
    env[0].metering_source()
    c, rg = _db(env), R.load(str(env[2] / "registry.json"))
    for code, kind, det in (("TST003", "comm_loss", "x"), ("TST001", "underperformance", "Export locked: nothing goes out"), ("TST007", "underperformance", "PR 40 %")):
        c.execute("INSERT INTO alarms (site_code, kind, severity, msa_class, detail, detected_utc, last_seen_utc, sample) VALUES (?,?,'warning','OTHER',?,'2026-12-01 00:00:00','2026-12-01 00:00:00',0)", (code, kind, det))
    c.commit()
    d = DM.build(c, rg, NOW)
    assert [(city, [(p, len(r)) for p, r in parks]) for city, parks in DM.tree(d["known"])] == [(d["known"][0]["city"], [("Parque Norte", 2), ("Parque Sierra", 1)])]
    assert {k: n for k, _, _, n in DM.counts(d["known"])} == {"no_data": 1, "setting": 1, "low": 1}
    t, h = DM.text(d, "u"), DM.page(d, "https://x")
    assert t.index("Parque Norte\n") < t.index("Parque Norte Bldg 1") < t.index("Parque Norte Bldg 7") < t.index("Parque Sierra\n") and "Limit or contract to check" in h


def test_the_daily_read_stores_the_mode(env, monkeypatch):
    c = H.connect(str(env[2] / "hark.db"))
    s = R.load(str(env[2] / "registry.json")).site("TST001")
    y = DAY - dt.timedelta(days=1)
    assert DG.store(c, [s], [y, DAY - dt.timedelta(days=5)]) == 1                        # a day without data is not stored
    r = c.execute("SELECT mode, facts FROM pl_diag WHERE code='TST001'").fetchall()
    assert len(r) == 1 and r[0]["mode"] == "free" and json.loads(r[0]["facts"])["corr"] > 0.95
    c.execute("DROP TABLE pl_diag")                                                      # a store made before v430
    c.commit()
    env[0].metering_source()
    assert M.history(s, y, 2)[-1].mode is None


def test_an_empty_building_is_not_an_alarm(env):
    """Every inverter ordered to stand still, and the grid meter shows the building uses almost nothing."""
    c = H.connect(str(env[2] / "hark.db"))
    down = json.dumps([{"n": f"inverter_{k}", "since": "2026-12-08", "held": True} for k in range(1, 5)])
    c.execute("UPDATE pl_now SET down=?, silent='[]', n_inv=4 WHERE code='TST001'", (down,))
    y = (DAY - dt.timedelta(days=1)).isoformat()
    env[0].metering_source()
    s = R.load(str(env[2] / "registry.json")).site("TST001")
    for mode, st, alarm in (("held", "not_producing", True), ("building", "limited", False)):
        c.execute("INSERT OR REPLACE INTO pl_diag VALUES ('TST001',?,?,'{}')", (y, mode))
        c.commit()
        assert M.live(s, NOW).status == st
        assert bool(M.provider().snapshot(s, NOW).inverters_down) == alarm
    assert "Nothing to feed" in _get(_in(env, "viewer"), "/sites/")


def test_a_gain_lost_again_is_said():
    p = [0.62] * 6 + [0.80] * 4 + [0.79 - 0.02 * i for i in range(8)]
    v = DG.verdict(site(), days([facts(x) for x in p], p))
    assert v.code in ("gradual", "step") and v.rises and "lost that gain again within" in " ".join(e for e, _ in v.evidence)


def test_the_mail_treats_a_right_zero_export_day_as_producing():
    r = days([facts(use=30.0, lim=5.0)], [0.05])[0]
    assert r.mode == "building" and PM.day_status(r, True, KWP, "ZERO EXPORT") == "ok"
    r.kwh = 0.0
    assert PM.day_status(r, True, KWP, "ZERO EXPORT") == "ok" and PM.day_status(r, True, KWP, "NET METERING") == "checking"


def test_an_inverter_that_is_back_closes_its_alarm(env):
    """v431: on measured plants "inverters at zero" stayed open for ever, also after the repair."""
    env[0].metering_source()
    c, rg = _db(env), R.load(str(env[2] / "registry.json"))
    s = rg.site("TST001")
    hc = H.connect(str(env[2] / "hark.db"))
    is_open = lambda: any(a["kind"] == "production_loss" for a in AL.open_alarms(c, "TST001"))       # noqa: E731

    def run_(n):
        for _ in range(n):
            f, ev = AL.evaluate(M.provider().snapshot(s, NOW))
            AL.apply(c, M.provider().snapshot(s, NOW), "2026-12-10 20:00:00", f, ev, AL.RunResult())
    run_(1)
    assert is_open()                                                                     # inverter_4 is dead
    was = hc.execute("SELECT down, last_ts FROM pl_now WHERE code='TST001'").fetchone()
    hc.execute("UPDATE pl_now SET down='[]', last_ts=last_ts-7200 WHERE code='TST001'")
    hc.commit()
    run_(3)
    assert is_open()                                                                     # silent: nobody knows, it stays
    hc.execute("UPDATE pl_now SET last_ts=? WHERE code='TST001'", (was["last_ts"],))
    hc.commit()
    run_(1)
    assert is_open()                                                                     # one clean run is not enough
    run_(1)
    assert not is_open()
