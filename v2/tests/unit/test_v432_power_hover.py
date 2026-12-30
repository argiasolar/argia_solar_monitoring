"""v432 - the power curve of the overview reads the power (kW) of the moment under the mouse."""
import html
import json
import re

import pytest

pytest.importorskip("flask")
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
    assert 'data-unit="kW"' in c and f'<div class="pc-n">{name}</div>' in c and "kWh" not in c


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
