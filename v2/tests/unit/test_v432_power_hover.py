"""v432 - the power curve of the overview reads the power (kW) of the moment under the mouse."""
import html
import json
import re

import pytest

pytest.importorskip("flask")
from argia.prologis import metering as M                             # noqa: E402
from argia.prologis import registry as R                             # noqa: E402
from argia.prologis import measured as MS                            # noqa: E402
from tests.unit.test_v427_real_portal import DAY, _get, _in, env     # noqa: E402,F401


@pytest.mark.parametrize("lang,name", [("en", "Power"), ("es", "Potencia")])
def test_the_box_reads_the_measured_power_in_kw(env, lang, name):     # noqa: F811
    cl = _in(env, "viewer")
    cl.set_cookie("pl_lang", lang)
    h = _get(cl, "/")
    c = re.search(r'<div class="pcurve".*?</div></div></div>', h, flags=re.S).group(0)
    got = [(p[0], p[3]) for p in json.loads(html.unescape(re.search(r'data-p="([^"]*)"', c).group(1)))]
    sites = [s["code"] for s in json.loads((env[2] / "registry.json").read_text())["sites"] if s["status"] == "operating"]
    assert got == MS.provider(str(env[2] / "hark.db")).portfolio_series(sites, DAY) and any(v for _, v in got)
    assert 'data-unit="kW"' in c and f'<div class="pc-n">{name}</div>' in c


def test_a_gap_has_no_value(env):                                     # noqa: F811
    svg = env[0].UI.area_chart([("10:00", 5.0), ("10:05", None), ("10:10", 7.0)], tip=("Power", "No data", "Time"))
    p = json.loads(html.unescape(re.search(r'data-p="([^"]*)"', svg).group(1)))
    assert p[1][2:] == [None, None] and p[2][3] == 7.0
    assert "pcurve" not in env[0].UI.area_chart([("10:00", 5.0)])


def test_the_plant_page_reads_its_own_power(env):                     # noqa: F811
    h = _get(_in(env, "viewer"), "/sites/TST001/")
    p = json.loads(html.unescape(re.search(r'data-p="([^"]*)"', h).group(1)))
    day = MS.provider(str(env[2] / "hark.db")).day("TST001", 400.0, DAY)
    want = {a: None if v is None else round(v, 1) for a, v in day.series}
    assert p and all(want[a] == v for a, _x, _y, v in p) and any(v for *_x, v in p)
    assert 'data-unit="kW"' in h


def _day(env, sites, **k):
    reg = {s.code: s for s in R.load(str(env[2] / "registry.json")).sites}
    of = [reg[c] for c in sites]
    return MS.provider(str(env[2] / "hark.db")).portfolio_today(of, DAY, k.pop("sun", of), k.pop("city", lambda s: "X"), **k)


def test_expected_is_the_measured_sun_and_energy_ends_at_the_counter(env):        # noqa: F811
    d = _day(env, ["TST001"])
    p = MS.provider(str(env[2] / "hark.db"))
    day, sun = p.day("TST001", 400.0, DAY), dict(p.irradiance(R.load(str(env[2] / "registry.json")).site("TST001"), DAY))
    assert (d["compared"], d["estimated"]) == (1, 0)
    t, kw, kwh, exp = next(x for x in d["slots"] if x[0] == "12:00")
    assert exp == pytest.approx(400.0 * M.PR_TARGET * sun[t] / 1000, abs=0.1)
    assert kw / exp == pytest.approx(0.75, abs=0.02)                              # one of its four inverters is dead
    assert d["kwh"] / d["expected_kwh"] == pytest.approx(0.75, abs=0.02)
    run = [x[2] for x in d["slots"]]
    assert run == sorted(run) and run[-1] == pytest.approx(day.kwh, abs=0.2)


def test_only_like_is_compared_with_like(env):                                    # noqa: F811
    two = _day(env, ["TST001", "TST002"])                                         # TST002: no sun sensor, silent since 12:00
    assert (two["compared"], two["estimated"]) == (2, 1)
    apart = _day(env, ["TST001", "TST002"], city=lambda s: s.code)                # no sensor in its city: not compared
    one = _day(env, ["TST001"])
    assert apart["compared"] == 1 and (apart["kwh"], apart["expected_kwh"]) == (one["kwh"], one["expected_kwh"])
    for a, b in zip(apart["slots"], one["slots"]):                                # ... and it stands at its real power in the curve
        if a[3] is not None and b[3] is not None:
            assert a[3] - a[1] == pytest.approx(b[3] - b[1], abs=0.21)
    held = _day(env, ["TST001"], skip=["TST001"])
    assert held["compared"] == 0 and held["expected_kwh"] == 0 and all(x[3] is None for x in held["slots"])
    assert _day(env, [])["slots"] == []


def test_every_inverter_is_expected_to_produce_silent_or_not(env):                # noqa: F811
    two, one = _day(env, ["TST001", "TST002"]), _day(env, ["TST001"])
    kwp = R.load(str(env[2] / "registry.json")).site("TST002").kwp
    a, b = ({x[0]: x for x in d["slots"]}["13:00"] for d in (two, one))
    assert a[1] == b[1] and a[2] > b[2]                                           # TST002 sends nothing since 12:00 ...
    assert a[3] - b[3] == pytest.approx(kwp * b[3] / 400.0, rel=0.01)             # ... and is expected in full, with the sun of its city
    alone = _day(env, ["TST002"], sun=[R.load(str(env[2] / "registry.json")).site("TST001")])
    assert alone["compared"] == 1 and alone["expected_kwh"] == pytest.approx(two["expected_kwh"] - one["expected_kwh"], abs=0.2)
    none = _day(env, ["TST001", "TST003"])                                        # TST003 is not in Hark
    assert none["compared"] == 1 and none["expected_kwh"] == one["expected_kwh"]
    h = _get(_in(env, "operator"), "/")
    assert "1 plant" in h and "not sending data" in h
    assert "not sending data" not in _get(_in(env, "manager"), "/")


@pytest.mark.parametrize("role,sees", [("operator", True), ("admin", True), ("manager", False), ("viewer", False)])
def test_energy_for_everybody_expected_for_argia(env, role, sees):                # noqa: F811
    h = _get(_in(env, role), "/")
    assert "produced so far" in h and "<span>Energy so far</span>" in h
    p = json.loads(html.unescape(re.search(r'data-p="([^"]*)"', h).group(1)))
    assert {len(x) for x in p} == {6 if sees else 5} and p[-1][-1].endswith("Wh")
    assert ("<span>Expected</span>" in h) is sees and ("of expected" in h) is sees and ("stroke-dasharray" in h.split('class="pcurve"')[1].split("</svg>")[0]) is sees
