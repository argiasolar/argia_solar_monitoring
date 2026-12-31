"""v435 - the overview says how the service goes, in the same numbers for everybody; the alarms stay on their page."""
import re

import pytest

pytest.importorskip("flask")
from argia.prologis import store as S                                # noqa: E402
from tests.unit.test_v427_real_portal import _get, _in, env          # noqa: E402,F401


def _card(cl, lang="en"):
    cl.set_cookie("pl_lang", lang)
    h = _get(cl, "/").split('id="service"')[1].split('<div class="card')[0]
    return " ".join(re.sub(r"<[^>]+>", " ", h).split())


def _ticket(env, site, cls, **k):
    c = S.connect(str(env[2] / "pl.db"))
    tk = S.create_ticket(c, site, "x", "", cls, "test", **k)
    c.close()
    return tk


def test_handled_only_with_a_ticket_of_the_same_kind(env):           # noqa: F811
    cl = _in(env, "operator")
    assert "1 plant needs attention" in _card(cl) and "1 plant not sending data" in _card(cl) and "being handled" not in _card(cl)       # TST001 a fault, TST002 silent
    _ticket(env, "TST002", "OTHER")                                   # scheduling a visit is not handling the silence
    _ticket(env, "TST001", "COMM_1", needs_approval=True)             # nor is a communication ticket the dead inverter
    assert "1 plant needs attention" in _card(cl) and "1 plant not sending data" in _card(cl)
    _ticket(env, "TST002", "COMM_1")
    t = _card(cl)
    assert "1 plant being handled by ARGIA, with an open ticket" in t and "1 plant needs attention" in t and "not sending data" not in t


def test_every_reader_gets_the_same_numbers_and_no_fault_words(env):  # noqa: F811
    _ticket(env, "TST002", "COMM_1", needs_approval=True)
    _ticket(env, "TST001", "OUT_500")
    a, b, v = _card(_in(env, "operator")), _card(_in(env, "manager")), _card(_in(env, "viewer"))
    n = lambda t: re.findall(r"(\d+) (?:of|plants?)", t)              # noqa: E731
    assert n(a) == n(b) == n(v) and n(a)
    assert "Alarms" in a and "Alarms" not in b
    assert "1 request needs your approval" in b and "waits for Prologis approval" in a and "waits for Prologis approval" in v
    assert all("1 major outage or emergency open" in t for t in (a, b, v))
    for w in ("Inverter fault", "Communication loss", "Not producing", "inverter_"):
        assert w not in b and w not in v


def test_nothing_to_decide_says_so(env):                             # noqa: F811
    cl = _in(env, "manager")
    assert "Nothing needs your approval." in _card(cl)
    assert "Nada requiere su aprobaci\u00f3n." in _card(cl, "es") and "1 planta requiere atenci\u00f3n" in _card(cl, "es")
