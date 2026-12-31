"""v436 - the pins of the map: a ring per city that opens into its parks and plants, on the overview and on the Map page."""
import json
import re

import pytest

pytest.importorskip("flask")
from tests.unit.test_v427_real_portal import _get, _in, env          # noqa: E402,F401


def _map(h):
    return (json.loads(re.search(r"var P=(\[.*?\]);var m=L", h, flags=re.S).group(1)),
            json.loads(re.search(r"var LB=(\{\"now\".*?\});\n", h, flags=re.S).group(1)))


@pytest.mark.parametrize("page", ["/", "/map/"])
def test_every_point_knows_its_city_and_park(env, page):             # noqa: F811
    h = _get(_in(env, "operator"), page)
    pts, lb = _map(h)
    assert pts and all(p["ct"] and p["pk"] and isinstance(p["rk"], int) for p in pts)
    assert all(p["st"] in lb["st"] or p["g"] == "epc" for p in pts)                # every state has its word
    assert "function draw()" in h and "circleMarker" not in h
    worst = {p["st"]: p["rk"] for p in pts}
    assert worst.get("comm_loss", 0) < worst.get("night", 99) and worst.get("comm_loss", 0) < worst.get("producing", 99)


def test_a_project_belongs_to_the_city_it_is_built_in(env):          # noqa: F811
    pts, _lb = _map(_get(_in(env, "operator"), "/map/"))
    cities = {p["ct"] for p in pts if p["g"] != "epc"}
    epc = [p for p in pts if p["g"] == "epc"]
    assert epc and all(p["ct"] in cities and p["pk"] == "Projects" for p in epc)


@pytest.mark.parametrize("role,sees", [("operator", True), ("manager", False)])
def test_alerts_are_counted_for_argia_only(env, role, sees):         # noqa: F811
    cl = _in(env, role)
    for page in ("/", "/map/"):
        pts, lb = _map(_get(cl, page))
        assert ("comm_loss" in lb["bad"]) is sees and (lb["badn"] == "alerts") is sees
        assert sees or not {p["st"] for p in pts} & {"comm_loss", "inverter_fault", "not_producing"}
