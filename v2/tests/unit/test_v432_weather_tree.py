"""v432 - "Weather at the plants" as a tree: city > park > plant, measured against estimated, and the alerts for ARGIA only."""
import dataclasses
import datetime as dt
import re

import pytest

pytest.importorskip("flask")
from argia.prologis import metering as M                             # noqa: E402
from tests.unit.test_v427_real_portal import NOW, _get, _in, env     # noqa: E402,F401


def _card(h):
    return h.split('id="weather"')[1].split("</table>")[0]


def _rows(h):
    out = {}
    for key, r in re.findall(r'<tr data-p="([^"]+)">(.*?)</tr>', _card(h), flags=re.S):
        out[key] = [re.sub(r"<[^>]+>", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", r, flags=re.S)]
    return out


def test_measured_plain_and_estimate_marked(env):                     # noqa: F811
    rows = _rows(_get(_in(env, "operator"), "/"))
    one = next(v for k, v in rows.items() if k.endswith("/TST001"))
    other = next(v for k, v in rows.items() if k.endswith("/TST003"))
    city = next(v for k, v in rows.items() if "/" not in k)
    assert one[0] == "21 °C" and city[0] == "21 °C"
    assert other[0] == "≈ 21 °C" and other[5] == "-"                  # not connected: the city's estimate, no energy


@pytest.mark.parametrize("lang,word", [("en", "Collapse all"), ("es", "Contraer todo")])
def test_alerts_column_is_for_argia_only(env, lang, word):            # noqa: F811
    for role, cols in (("operator", 7), ("manager", 6)):
        cl = _in(env, role)
        cl.set_cookie("pl_lang", lang)
        h = _get(cl, "/")
        assert word in h and {len(v) for v in _rows(h).values()} == {cols}, role


def test_the_place_filter_keeps_only_its_plants(env):                 # noqa: F811
    cl = _in(env, "operator")
    keys = list(_rows(_get(cl, "/")))
    park = next(k for k in keys if k.count("/") == 1 and any(x.startswith(k + "/") and x.endswith("/TST001") for x in keys))
    assert set(_rows(_get(cl, "/?at=" + park))) == {k for k in keys if k == park.split("/")[0] or k == park or k.startswith(park + "/")}


def test_old_weather_is_pending_not_shown(env):                       # noqa: F811
    mod = env[0]
    ts = (NOW - M.MX_OFFSET).replace(tzinfo=dt.timezone.utc).timestamp()
    n = dict(weather_ts=ts - 4 * 3600, temp=20.0, wind=1.0, humidity=50.0, sun_today=None, irr=500.0, age_min=90)
    x = M.LiveState("A", "measured", "producing", 1.0, 1.0, 1.0, None, None, now=n)
    w = mod.weather_of(x, NOW)
    assert w["stale"] and not w["fresh"] and all(w[k] is None for k in mod.WX)
    w = mod.weather_of(dataclasses.replace(x, now=dict(n, weather_ts=ts - 60, age_min=5)), NOW)
    assert (w["temp"], w["sun_now"], w["stale"]) == (20.0, 500.0, False)
    assert not mod.weather_of(dataclasses.replace(x, now=None), NOW)["stale"]
