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
    assert ('href="#alerts"' in x) is ('id="alerts"' in h) is (role == "operator")      # Prologis sees no faults
    assert ("live alerts" in x or "alertas en vivo" in x) is (role == "operator")


def test_the_plant_page_keeps_plain_tiles(env):                      # noqa: F811
    h = _plain(_get(_in(env, "operator"), "/sites/TST001/"))
    assert h.count('<div class="kpi">') == 6 and 'class="kpx"' not in h and "Performance ratio 30 days" in h


def test_the_projects_are_on_their_own_page_only(env):               # noqa: F811
    cl = _in(env, "viewer")
    h = _plain(_get(cl, "/"))
    assert "Construction pipeline" not in h and 'class="stages"' not in h and "Open tickets" in h
    assert "Parque Lago Bldg 20" in _get(cl, "/projects/")
