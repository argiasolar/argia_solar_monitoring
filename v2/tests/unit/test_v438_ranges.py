"""v438 - the power card reads any range of days, in the detail that makes sense for it."""
import datetime as dt
import html
import json
import re

import pytest

pytest.importorskip("flask")
from argia.prologis import measured as MS                            # noqa: E402
from argia.prologis import registry as R                             # noqa: E402
from tests.unit.test_v427_real_portal import DAY, _get, _in, env     # noqa: E402,F401

YDAY = DAY - dt.timedelta(days=1)


def _card(h):
    return h.split('id="power"')[1].split("Where your energy is made")[0]


def _pts(h):
    return json.loads(html.unescape(re.search(r'data-p="([^"]*)"', _card(h)).group(1)))


def _on(h):
    return re.findall(r'id="rg-(\w+)" href="[^"]*" aria-current', _card(h))


@pytest.mark.parametrize("n,ok,usual", [(1, "5 15 30 60", "5"), (7, "15 30 60 d", "30"), (20, "60 d", "d")])
def test_the_detail_follows_the_range(env, n, ok, usual):            # noqa: F811
    a = dt.date(2026, 3, 1)
    assert env[0].span_steps(a, a + dt.timedelta(days=n - 1)) == (ok.split(), usual)


def test_months_and_years_need_more_than_one(env):                   # noqa: F811
    st = env[0].span_steps
    assert st(dt.date(2026, 3, 1), dt.date(2026, 6, 30)) == (["d", "m"], "m")
    assert st(dt.date(2025, 12, 20), dt.date(2026, 1, 10)) == (["60", "d", "m", "y"], "d")
    assert st(dt.date(2024, 1, 1), dt.date(2026, 6, 30)) == (["m", "y"], "m")


@pytest.mark.parametrize("q", [{}, {"range": "nope"}, {"from": "x", "to": "2026-01-01"}, {"from": "2026-01-01"}])
def test_an_unreadable_range_is_today(env, q):                       # noqa: F811
    sp = env[0].span_of(q, DAY, None)
    assert (sp.a, sp.b, sp.step, sp.today) == (DAY, DAY, "5", True)


def test_dates_stay_inside_the_measured_days(env):                   # noqa: F811
    first, f = DAY - dt.timedelta(days=10), env[0].span_of
    sp = f({"from": "2030-01-01", "to": "2020-01-01"}, DAY, first)                # swapped, and wider than the data
    assert (sp.a, sp.b, sp.step) == (first, DAY, "d")
    assert f({"range": "12m"}, DAY, first).a == first and f({"range": "yesterday"}, DAY, first)[1:3] == (YDAY, YDAY)
    assert f({"range": "7d", "step": "5"}, DAY, first).step == "30"               # a detail that is not offered


def test_every_step_adds_up_to_the_same_energy(env):                 # noqa: F811
    p = MS.provider(str(env[2] / "hark.db"))
    of = [s for s in R.load(str(env[2] / "registry.json")).sites if s.code in ("TST001", "TST002")]
    city = lambda s: "X"                                             # noqa: E731
    want = sum(p.day(s.code, s.kwp, d, series=False).kwh for s in of for d in (YDAY, DAY))
    e = p.energy_span(of, YDAY, DAY, "d", of, city)
    assert [x[0] for x in e["points"]] == [YDAY, DAY] and e["total"] == pytest.approx(want, abs=0.5)
    for m in (15, 30, 60):
        w = p.power_span(of, YDAY, DAY, m, of, city)
        assert w["total"] == pytest.approx(want, abs=0.5) and w["points"][-1][3] == pytest.approx(want, abs=0.5)
        assert all(x[1] % m == 0 for x in w["points"])
        assert w["compared"] == e["compared"] and w["expected_kwh"] == pytest.approx(e["expected_kwh"], rel=0.02)


def test_an_hour_is_the_mean_of_its_readings(env):                   # noqa: F811
    p = MS.provider(str(env[2] / "hark.db"))
    of = [s for s in R.load(str(env[2] / "registry.json")).sites if s.code == "TST001"]
    five = [v for t, v in p.portfolio_series(["TST001"], DAY) if t[:2] == "10"]
    hour = next(x for x in p.power_span(of, DAY, DAY, 60, of, lambda s: "X")["points"] if x[1] == 600)
    assert hour[2] == pytest.approx(sum(five) / len(five), abs=0.1)


@pytest.mark.parametrize("page,who", [("/", "manager"), ("/sites/TST001/", "operator")])
def test_power_in_kw_energy_in_kwh(env, page, who):                  # noqa: F811
    cl = _in(env, who)
    h = _get(cl, page)
    assert _on(h) == ["today", "s5"] and 'data-unit="kW"' in _card(h)
    h = _get(cl, page + "?range=yesterday&step=60")
    assert _on(h) == ["yesterday", "s60"] and "Average power" in _card(h) and _pts(h)[0][0] == "05:00 - 06:00"
    assert "produced so far" not in _card(h) and "not sending data" not in _card(h).split('class="psum"')[1].split("</div>")[0]
    h = _get(cl, f"{page}?from={YDAY}&to={DAY}&step=d")
    assert _on(h) == ["sd"] and re.search(r'data-unit="M?Wh"|data-unit="kWh"', _card(h)) and "Energy of the day" in _card(h)
    assert len(_pts(h)) == 2 and "(so far)" in _pts(h)[1][0]


def test_the_place_is_kept_and_input_is_escaped(env):                # noqa: F811
    cl = _in(env, "viewer")
    h = _get(cl, '/?range="><script>x</script>&step="><b>')
    assert "<script>x" not in h and _on(h) == ["today", "s5"]
    at = re.search(r'href="/\?at=([^"&]+)"', h)
    if at:
        c = _card(_get(cl, "/?at=" + at.group(1)))
        assert "at=" + at.group(1) in c and 'type="hidden" name="at"' in c


def test_a_part_of_a_month_says_so(env):                             # noqa: F811
    h = _get(_in(env, "viewer"), f"/?from={DAY.replace(day=1) - dt.timedelta(days=2)}&to={DAY}&step=m")
    if _on(h) == ["sm"]:                                             # the invented data may start later than that
        p = _pts(h)
        assert "(from " in p[0][0] and "(so far)" in p[-1][0]
