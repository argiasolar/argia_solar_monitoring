"""v428 - the daily performance e-mail and the lock that sends every message to one address. Invented data, no SMTP."""
import datetime as dt
import re

import pytest

pytest.importorskip("flask")

from argia.prologis import alarms as AL                          # noqa: E402
from argia.prologis import metering as M                         # noqa: E402
from argia.prologis import perfmail as PM                        # noqa: E402
from argia.prologis import registry as R                         # noqa: E402
from argia.prologis import store as S                            # noqa: E402
from tests.unit.test_v427_hark import DAY                        # noqa: E402
from tests.unit import test_v427_real_portal as T                # noqa: E402

NOW, _in, env = T.NOW, T._in, T.env
CFG = {"SMTP_HOST": "x", "SMTP_PORT": "1", "SMTP_USER": "bot@x.test"}
ME = "tester@x.test"
MORNING = dt.datetime.combine(DAY, dt.time(7, 31))
YDAY = DAY - dt.timedelta(days=1)


@pytest.fixture
def db(env):
    mod, _, tmp = env
    mod.metering_source()
    return S.connect(str(tmp / "pl.db")), R.load(str(tmp / "registry.json"))


def _live(c, only=ME):
    for k, v in (("mail_only_to", only), ("desk_emails", ME), ("perf_mail", "on"), ("mail_mode", "live")):
        AL.set_setting(c, k, v, "t")


# ------------------------------------------------------------ the lock
def test_with_the_lock_every_message_goes_to_one_address(db):
    c, _ = db
    c.execute("UPDATE users SET alarm_mail='all'")                # four users opted in, two of them Prologis
    c.commit()
    AL.queue(c, "old", "1", "before the lock", "x", ["manager@x.test"], False)
    AL.set_setting(c, "mail_mode", "live", "t")
    AL.queue(c, "old", "2", "pending before the lock", "x", ["manager@x.test", ME], False)
    _live(c)
    assert len(AL.recipients(c, "critical")) == 5
    AL.queue(c, "alarm", "3", "new", "x", AL.recipients(c, "critical"), False)
    AL.queue(c, "light_claim_status", "4", "to a reporter", "x", ["someone@else.test"], False)
    AL.queue(c, "claim", "5", "nobody chosen", "x", [], False)
    got = []
    assert AL.deliver(c, CFG, lambda m, cfg: got.append(m) or True) == (4, 0)
    assert {m["To"] for m in got} == {ME}
    assert not c.execute("SELECT 1 FROM outbox WHERE status='sent' AND to_addrs<>?", (ME,)).fetchone()


def test_a_broken_lock_stops_the_mail_and_does_not_open_it(db):
    c, _ = db
    _live(c)
    c.execute("UPDATE settings SET value='not an address' WHERE key='mail_only_to'")
    AL.queue(c, "alarm", "1", "s", "b", ["manager@x.test"], False)
    assert AL.deliver(c, CFG, lambda m, cfg: pytest.fail("sent")) == (0, 0)
    with pytest.raises(ValueError):
        AL.set_setting(c, "mail_only_to", "nonsense", "t")


def test_without_the_lock_nothing_changes(db):
    c, _ = db
    assert AL.only_to(c, ["a@x.test", "b@x.test"]) == ["a@x.test", "b@x.test"]


# ------------------------------------------------------------ the e-mail
def test_the_numbers_are_the_platform_s(db):
    c, rg = db
    d = PM.build(rg, YDAY, NOW)
    r = {x["code"]: x for x in d["rows"]}
    one = M.day_result("TST001", 0, 0, 400.0, YDAY)
    two = M.day_result("TST002", 0, 0, r["TST002"]["kwp"], YDAY)
    assert two.data_share == 1.0
    assert r["TST001"]["kwh"] == one.kwh and d["kwh"] == pytest.approx(one.kwh + two.kwh)
    assert d["pr"] == pytest.approx(0.6, abs=0.01) and d["pr_plants"] == 1 and d["with_data"] == 2 and d["plants"] == len(rg.operating)
    assert r["TST001"]["status"] == "checking" and r["TST002"]["status"] == "ok" and r["TST003"]["status"] == "not_connected"
    assert sum(x["kwh"] for x in d["cities"]) == pytest.approx(d["kwh"]) and d["vs7"] is None
    assert d["days"][-1] == (YDAY, pytest.approx(d["kwh"])) and len(d["days"]) == 14


def test_the_page_is_high_level(db):
    c, rg = db
    d = PM.build(rg, YDAY, NOW)
    for h in (PM.page(d, "https://p.test", ME), PM.text(d, "https://p.test", ME)):
        for w in ("inverter_4", "Inverter fault", "Not producing", "None", "nan", "DEMO", "SAMPLE", chr(0x2013), chr(0x2014)):
            assert w not in h, w
        assert "ARGIA is checking" in h and "Not connected yet" in h and ME in h
    assert "Test phase" not in PM.page(d, "https://p.test") and "<script" not in PM.page(d, "https://p.test")
    assert f"{d['kwh'] / 1000:.1f} MWh" in PM.subject(d)


def test_old_data_is_said_in_the_mail(db):
    c, rg = db
    assert PM.build(rg, YDAY, NOW)["warning"] == ""
    assert "8 hours old" in PM.page(PM.build(rg, YDAY, NOW + dt.timedelta(hours=8)), "https://p.test")


@pytest.mark.parametrize("res,connected,want", [
    (dict(kwh=0.0, availability=None, has_data=False), True, "no_data"), (dict(kwh=0.0, availability=None), True, "checking"),
    (dict(kwh=900.0, availability=0.89), True, "checking"), (dict(kwh=900.0, availability=0.95), True, "ok"), (dict(kwh=0.0, availability=None), False, "not_connected")])
def test_day_status(res, connected, want):
    base = dict(day=DAY, irr_kwh_m2=0.0, expected_kwh=0.0, pr=None, event=None, series=[], completeness=1.0)
    assert PM.day_status(M.DayResult(**{**base, **res}), connected) == want


def test_once_a_morning_with_a_logo(db):
    c, rg = db
    _live(c)
    got = []
    send = lambda m, cfg: got.append(m) or True                  # noqa: E731
    AL.run(c, rg, MORNING.replace(hour=6), cfg=CFG, send=send)
    assert not [m for m in got if "Daily performance" in m["Subject"]]           # not before 07:30
    for _ in range(3):
        AL.run(c, rg, MORNING, cfg=CFG, send=send)
    perf = [m for m in got if "Daily performance" in m["Subject"]]
    dig = [m for m in got if "Alarms 10 Dec" in m["Subject"]]
    assert len(perf) == 1 and len(dig) == 1 and {m["To"] for m in got} == {ME}
    assert "text/html" in [p.get_content_type() for p in perf[0].walk()] and "image/png" in [p.get_content_type() for p in perf[0].walk()]


def test_off_by_default_and_never_from_the_simulation(db, tmp_path):
    c, rg = db
    AL.run(c, rg, MORNING)
    assert not c.execute("SELECT 1 FROM outbox WHERE kind='performance'").fetchone()
    AL.set_setting(c, "perf_mail", "on", "t")
    M.set_provider(None)
    AL.run(c, rg, MORNING)
    assert not c.execute("SELECT 1 FROM outbox WHERE kind='performance'").fetchone()


def test_settings_on_the_page_and_the_console(env, capsys):
    mod, _, tmp = env
    cl = _in(env, "admin")
    h = cl.get("/alarms/").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', h).group(1)
    cl.post("/alarms/settings", data={"csrf": csrf, "desk_emails": ME, "mail_only_to": ME, "perf_mail": "on", "mail_mode": "live"})
    c = S.connect(str(tmp / "pl.db"))
    assert AL.setting(c, "mail_only_to") == ME and AL.setting(c, "perf_mail") == "on"
    assert "TEST PHASE" in cl.get("/alarms/").get_data(as_text=True)
    assert mod.main(["x", "--mail-setting", "mail_only_to", "bad"]) == 1 and mod.main(["x", "--mail-setting", "last_digest_day", "x"]) == 2
    assert mod.main(["x", "--mail-setting", "mail_mode", "dry_run"]) == 0
    assert mod.main(["x", "--perf-mail", YDAY.isoformat()]) == 0 and "sent 0" in capsys.readouterr().out
    assert c.execute("SELECT status, to_addrs FROM outbox WHERE kind='performance'").fetchone()[:] == ("dry_run", ME)
