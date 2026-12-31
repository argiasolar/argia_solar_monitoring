"""v434 - the tiles of the overview open their explanation; the construction pipeline is on the Projects page only."""
import re

import pytest

pytest.importorskip("flask")
from tests.unit.test_v427_real_portal import _get, _in, env          # noqa: E402,F401


def _plain(h):
    return re.sub(r"<script.*?</script>", "", h, flags=re.S)


@pytest.mark.parametrize("role,lang,title", [("operator", "en", "Performance ratio 30 days"), ("manager", "es", "Performance ratio 30 días")])
def test_every_tile_of_the_overview_has_its_explanation(env, role, lang, title):       # noqa: F811
    cl = _in(env, role)
    cl.set_cookie("pl_lang", lang)
    h = _plain(_get(cl, "/"))
    ids = re.findall(r'class="kpi" aria-expanded="\w+" aria-controls="(\w+)"', h)
    assert len(ids) == 6 and all(h.count(f'<div id="{i}"') == 1 for i in ids) and title in h
    assert h.count('aria-expanded="true" aria-controls="kpx') == 1
    x = h.split('class="kpx"')[1].split('<div class="grid')[0]
    assert ('href="/alarms/"' in x) is (role == "operator")            # Prologis sees no faults
    assert ("live alerts" in x or "alertas en vivo" in x) is (role == "operator")


@pytest.mark.parametrize("role", ["operator", "manager"])
def test_the_tiles_of_a_plant_open_too(env, role):                   # noqa: F811
    h = _plain(_get(_in(env, role), "/sites/TST001/"))
    ids = re.findall(r'class="kpi" aria-expanded="\w+" aria-controls="(\w+)"', h)
    assert len(ids) == 6 and all(h.count(f'<div id="{i}"') == 1 for i in ids)
    x = h.split('class="kpx"')[1].split('<div id="monitoring"')[0]
    assert "of its 400 kWp" in x and "kWh for each kWp" in x and "Yesterday, the whole day" in x
    assert 'href="#tickets"' in x and 'id="tickets"' in h
    assert ('href="/alarms/"' in x) is ("live alerts" in x) is (role == "operator")


def test_a_silent_plant_says_so(env):                                # noqa: F811
    x = _plain(_get(_in(env, "manager"), "/sites/TST002/")).split('id="kpx1"')[1].split("</div>")[0]
    assert "No data now." in x and "Last reading" in x


def test_the_projects_are_on_their_own_page_only(env):               # noqa: F811
    cl = _in(env, "viewer")
    h = _plain(_get(cl, "/"))
    assert "Construction pipeline" not in h and 'class="stages"' not in h and "Open tickets" in h
    assert "Parque Lago Bldg 20" in _get(cl, "/projects/")
