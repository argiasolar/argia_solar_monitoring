"""v429 - the alarm digest that says what is new, and a low-output rule that compares a plant with itself.
Invented plants and numbers."""
import dataclasses
import datetime as dt
import types

import pytest

pytest.importorskip("flask")

from argia.prologis import alarms as AL                          # noqa: E402
from argia.prologis import digestmail as DM                      # noqa: E402
from argia.prologis import metering as M                         # noqa: E402
from argia.prologis import perfmail as PM                        # noqa: E402
from argia.prologis import registry as R                         # noqa: E402
from argia.prologis import store as S                            # noqa: E402
from tests.unit import test_v427_real_portal as T                # noqa: E402

env, NOW, DAY = T.env, T.NOW, T.DAY
CFG = {"SMTP_HOST": "x", "SMTP_PORT": "1", "SMTP_USER": "bot@x.test"}
SITE = types.SimpleNamespace(code="AAA00001", kwp=600.0, scheme="NET METERING")


def days(prs, sun=5.0, **kw):
    """One day per PR value, ending 30 Dec."""
    end = dt.date(2026, 12, 30)
    return [M.DayResult(end - dt.timedelta(days=len(prs) - 1 - i), round(600 * sun * p, 1), sun, 600 * sun * 0.8, 1.0, p, None, [], completeness=1.0, **kw)
            for i, p in enumerate(prs)]


# ------------------------------------------------------------ the rule
def test_a_healthy_plant_under_80_percent_is_not_an_alarm():
    assert AL.evaluate_measured_day(SITE, days([0.62] * 20)) == (None, True)            # the old rule warned every day
    assert AL.evaluate_day(1860, 2400, 1.0) is not None


def test_a_sudden_and_a_slow_fall_are_found():
    f, _ = AL.evaluate_measured_day(SITE, days([0.75] * 20 + [0.40]))
    assert "PR 40 %" in f.detail and "normal for this plant is 75 %" in f.detail and f.severity == "warning"
    slow = [0.74 - 0.01 * i for i in range(25)]                                          # one point a day, like dirt
    first = next(i for i in range(6, 25) if AL.evaluate_measured_day(SITE, days(slow[:i + 1]))[0])
    assert 10 <= first <= 18


def test_cloudy_and_limited_days_do_not_set_the_normal():
    assert AL.own_normal(days([0.9] * 10, sun=1.5)) is None
    assert AL.own_normal(days([0.7] * 4)) is None and AL.own_normal(days([0.7] * 5)) == 0.7
    h = days([0.75] * 10 + [0.30])
    h[-1] = dataclasses.replace(h[-1], limited=True)
    assert AL.evaluate_measured_day(SITE, h) == (None, True)                             # held back that day: not low


def test_almost_stopped_needs_no_sun_sensor_but_not_for_zero_export():
    h = days([0.75] * 5 + [0.006], sun=5.0)
    h[-1] = dataclasses.replace(h[-1], pr=None, irr_ok=False, limited=True)
    f, ok = AL.evaluate_measured_day(SITE, h)
    assert ok and f.detail.startswith("almost stopped: 18 kWh on 30 Dec = 0.03 kWh/kWp")
    ze = types.SimpleNamespace(code="A", kwp=600.0, scheme="ZERO EXPORT")
    assert AL.evaluate_measured_day(ze, h) == (None, True)


def test_a_day_with_missing_data_is_not_judged():
    h = days([0.75] * 10 + [0.1])
    h[-1] = dataclasses.replace(h[-1], completeness=0.4)
    assert AL.evaluate_measured_day(SITE, h) == (None, False)
    assert AL.evaluate_measured_day(SITE, []) == (None, False)


# ------------------------------------------------------------ held by the limit
def test_held_by_the_limit_turns_an_old_critical_alarm_into_a_warning(tmp_path):
    c = S.connect(str(tmp_path / "x.db"))
    s = AL.Snapshot("AAA00001", 400.0, True, 0.0, 300.0, "clear_sky", 1.0, inverters_down=(("inverter_1", 400.0),))
    for snap, sev in ((s, "critical"), (dataclasses.replace(s, held_by_limit=True), "warning"), (s, "critical")):
        res = AL.RunResult()
        AL.apply(c, snap, "2026-12-30 18:00:00", *AL.evaluate(snap), res)
        a = AL.open_alarms(c)
        assert len(a) == 1 and a[0]["severity"] == sev and a[0]["detail"].startswith("held") == (sev == "warning")
    assert res.escalated                                                                 # a real stop after that is mailed


# ------------------------------------------------------------ the digest
@pytest.fixture
def db(env):
    mod, _, tmp = env
    mod.metering_source()
    c = S.connect(str(tmp / "pl.db"))
    for k, v in (("mail_only_to", "me@x.test"), ("mail_mode", "live"), ("perf_mail", "on")):
        AL.set_setting(c, k, v, "t")
    return c, R.load(str(tmp / "registry.json"))


def _alarm(c, code, kind, detail, at, cleared="", sev="critical"):
    c.execute("INSERT INTO alarms (site_code, kind, severity, msa_class, detail, detected_utc, last_seen_utc, cleared_utc) VALUES (?,?,?,?,?,?,?,?)",
              (code, kind, sev, "COMM_1", detail, at, at, cleared))
    c.commit()


def test_new_solved_and_open_are_separate(db):
    c, rg = db
    AL.queue(c, "digest", "2026-12-09", "x", "x", [], False)
    c.execute("UPDATE outbox SET created_utc='2026-12-09 13:31:00'")                    # yesterday 07:31
    _alarm(c, "TST001", "production_loss", "inverter(s) down: inverter_4 (at zero since 2026-12-09)", "2026-12-08 20:00:00")
    _alarm(c, "TST002", "comm_loss", "no data since x", "2026-12-10 01:00:00")
    _alarm(c, "TST003", "comm_loss", "no data since y", "2026-12-08 01:00:00", "2026-12-09 20:17:00")
    _alarm(c, "TST004", "comm_loss", "long gone", "2026-12-01 01:00:00", "2026-12-02 01:00:00")
    d = DM.build(c, rg, NOW)
    assert [r["code"] for r in d["new"]] == ["TST002"] and [r["code"] for r in d["known"]] == ["TST001"] and [r["code"] for r in d["back"]] == ["TST003"]
    assert d["known"][0]["text"] == "1 of 4 inverters at zero, since 9 Dec 2026 or earlier" and "no data since 10 Dec 2026, 12:00" == d["new"][0]["text"]
    assert DM.subject(d) == "[ARGIA for Prologis] Alarms 10 Dec 2026: 1 new, 1 solved, 1 still open"
    for h in (DM.text(d, "https://p.test"), DM.page(d, "https://p.test")):
        assert "TRIAGE" not in h.upper() and "long gone" not in h and "None" not in h and chr(0x2013) not in h
        assert h.index("New since".upper() if "NEW SINCE" in h else "New since") < h.index("14:17") < h.lower().index("still open: 1")


def test_a_quiet_morning(db):
    c, rg = db
    d = DM.build(c, rg, NOW)
    assert DM.subject(d).endswith("nothing new, 0 still open") and "NEW SINCE YESTERDAY: nothing" in DM.text(d, "u")


def test_triage_appears_once_the_review_log_runs(db):
    c, rg = db
    _alarm(c, "TST001", "production_loss", "inverter(s) down: x", "2026-12-01 20:00:00")
    assert DM.build(c, rg, NOW)["work"] == ""
    AL.set_setting(c, "review_start", "2026-12-08", "t")
    assert "1 alarms wait for triage" in DM.build(c, rg, NOW)["work"]


def test_the_morning_run_sends_the_new_digest(db):
    c, rg = db
    got = []
    for h in (7, 8):
        AL.run(c, rg, dt.datetime.combine(DAY, dt.time(h, 40)), cfg=CFG, send=lambda m, cfg: got.append(m) or True)
    dig = [m for m in got if "] Alarms " in m["Subject"]]
    assert len(dig) == 1 and dig[0]["To"] == "me@x.test" and "text/html" in [p.get_content_type() for p in dig[0].walk()]


# ------------------------------------------------------------ the performance e-mail
def test_a_plant_that_fell_silent_is_not_producing():
    r = days([0.75])[0]
    st = lambda **k: PM.day_status(dataclasses.replace(r, **k), True)                    # noqa: E731
    assert st(kwh=3.0, completeness=0.0) == "no_data"                                    # 3 kWh before 08:03, then silence
    assert st(kwh=497.0, completeness=0.37) == "partial" and st(kwh=0.0, completeness=0.75) == "checking" and st() == "ok"
    low = dataclasses.replace(r, kwh=18.0)
    assert PM.day_status(low, True, 600.0, "NET METERING") == "checking" and PM.day_status(low, True, 600.0, "ZERO EXPORT") == "ok"


def test_no_reminder_for_a_month_before_the_first_reading(db):
    c, rg = db                                                                           # first reading 9 December
    assert "Monthly report" not in DM.text(DM.build(c, rg, NOW), "u")                    # November was never measured
    assert "Monthly report 2026-12: NOT PUBLISHED" in DM.text(DM.build(c, rg, dt.datetime(2027, 1, 6, 7, 30)), "u")


def test_the_comparison_uses_the_same_plants(monkeypatch):
    a, b = types.SimpleNamespace(code="A", name="A", kwp=600.0, scheme="", market="M", city="C", park="P", lat=19.6, lon=-99.0), None
    b = types.SimpleNamespace(**{**a.__dict__, "code": "B", "name": "B"})
    hist = {"A": days([0.7] * 8), "B": days([0.7] * 7 + [0.7])}
    hist["B"][-1] = dataclasses.replace(hist["B"][-1], kwh=3.0, completeness=0.0)        # B fell silent
    fake = types.SimpleNamespace(history=lambda code, kwp, end, n: hist[code], live=lambda s, now: types.SimpleNamespace(now={}), status=lambda: {"refresh_ts": "0"})
    monkeypatch.setattr(M, "_PROVIDER", fake)
    d = PM.build(types.SimpleNamespace(sites=[a, b], operating=[a, b]), dt.date(2026, 12, 30), dt.datetime(2026, 12, 31, 7, 30))
    assert d["vs7"] == pytest.approx(0.0) and d["n7"] == 1 and d["with_data"] == 1       # not "-50 %"
