"""v410 - the 19:00 mail on the 1st (Tomasz, 1 Dec 2026, on "[ARGIA] Daily PPA performance 2026-12-01": every
plant "MTD kWh 0", Month to date 0 kWh, MTD vs expected "-": "so we were doing a check of what dashaboards are
not refreshed properly, where we are missing data, and I receive this email of performance at the end of day,
are you kidding me?").

Cause: gather_mtd took today's month through yesterday and returned nothing on the 1st ("no closed days yet"),
so the finished November vanished from the mail. v408 fixed the same rule on the portal pages, but its watch
read pages only, never the mails. Now: one rule (the month of the last closed day, named once complete), a
self-check before sending, and the watch reads what the mail said. Invented numbers in the shape of the real.
"""
import datetime as dt
import json
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "scripts"))

import daily_perf_mail as D                        # noqa: E402
from argia.alerts import monitor as MON            # noqa: E402
from argia.alerts import portal_check as PC        # noqa: E402

MX = dt.timezone(dt.timedelta(hours=-6))
DEC1 = dt.date(2026, 12, 1)
PLANTS = [("GTO1", "Taigene", 600.0), ("MEX1", "SAG", 597.78), ("NL1", "Plastic Omnium", 617.4)]
YDAY = {"GTO1": 2100.0, "MEX1": 1500.0, "NL1": 900.0}
NOV = {"GTO1": (87126.3, 87126.3, 90000.0), "MEX1": (57178.67, 57178.67, 60000.0), "NL1": (47677.4, 47677.4, 64000.0)}


def _data(mtd=None, today=DEC1, yday=None):
    return D.summarize(PLANTS, {k: (1000.0, 5.0, 2) for k, _c, _p in PLANTS}, {}, YDAY if yday is None else yday,
                       NOV if mtd is None else mtd, [], [], today, "19:00")


# ------------------------------------------------------------------ 1. the window
@pytest.mark.parametrize("today, frm, to, done, title, col", [
    ("2026-12-01", "2026-11-01", "2026-11-30", True, "November 2026 · complete", "Nov kWh"),
    ("2026-12-02", "2026-12-01", "2026-12-01", False, "Month to date", "MTD kWh"),
    ("2026-11-30", "2026-11-01", "2026-11-29", False, "Month to date", "MTD kWh"),
    ("2027-01-01", "2026-12-01", "2026-12-31", True, "December 2026 · complete", "Dec kWh"),
    ("2028-03-01", "2028-02-01", "2028-02-29", True, "February 2028 · complete", "Feb kWh"),
])
def test_the_month_is_the_month_of_yesterday(today, frm, to, done, title, col):
    w = D.mtd_window(dt.date.fromisoformat(today))
    assert (w["from"], w["to"], w["done"], w["title"], w["col"]) == (frm, to, done, title, col)


def test_on_the_first_the_query_covers_the_whole_previous_month(monkeypatch):
    seen = []
    import argia.kpi.design_model as DM
    import argia.store.pgq as Q
    monkeypatch.setattr(Q, "psql_rows", lambda sql: seen.append(sql) or [["GTO1", "2026-11-30", "2100", "2200", "6"]])
    monkeypatch.setattr(DM, "load", lambda: {})
    monkeypatch.setattr(DM, "internal_expected", lambda d, k, day, irr, x: (float(x), "factor"))
    assert D.gather_mtd(DEC1) == {"GTO1": (2100.0, 2100.0, 2200.0)}      # before v410: {} without a query
    assert "BETWEEN '2026-11-01' AND '2026-11-30'" in seen[0]


def test_the_early_return_on_the_first_is_gone():
    src = (V2 / "scripts" / "daily_perf_mail.py").read_text(encoding="utf-8")
    body = src[src.index("def gather_mtd("):src.index("def ", src.index("def gather_mtd(") + 5)]
    assert "if d1 < d0" not in body and "mtd_window(today)" in body


# ------------------------------------------------------------------ 2. what the mail says on the 1st
def test_the_1_december_mail_names_november_and_shows_it():
    d = _data()
    html, text = D.render_html(d), D.render_text(d)
    assert d["tot_mtd"] == pytest.approx(87126.3 + 57178.67 + 47677.4) and d["self_check"] == []
    assert "November 2026 · complete" in html and "whole month, closed" in html and "Nov kWh" in html
    assert "Month to date" not in html and "through yesterday" not in html and "MTD kWh" not in html
    assert f"November 2026 · complete: {D._num(d['tot_mtd'])} kWh" in text and "191,982" in text
    assert "Self-check failed" not in html


def test_inside_the_month_it_still_says_month_to_date():
    d = _data(mtd={"GTO1": (4000.0, 4000.0, 4100.0), "MEX1": (3000.0, 3000.0, 3100.0), "NL1": (1800.0, 1800.0, 2000.0)},
              today=dt.date(2026, 12, 3))
    html = D.render_html(d)
    assert "Month to date" in html and "through yesterday" in html and "MTD kWh" in html and d["self_check"] == []


def test_the_1_december_mail_as_it_went_out_fails_its_own_check():
    """The old window returned {} on the 1st: 0 kWh for the month, 4,500 kWh yesterday - impossible."""
    d = _data(mtd={})
    assert d["self_check"][0].startswith("fleet: month 0 kWh < yesterday 4,500 kWh") and len(d["self_check"]) == 4
    assert "Self-check failed" in D.render_html(d) and "SELF-CHECK FAILED" in D.render_text(d)


def test_a_plant_that_made_nothing_yesterday_is_not_a_failure():
    d = _data(mtd=dict(NOV, NL1=(0.0, 0.0, 0.0)), yday=dict(YDAY, NL1=0.0))
    assert d["self_check"] == []


# ------------------------------------------------------------------ 3. the watch reads the mail
def _rec(data, status="sent"):
    return json.loads(json.dumps(D.mail_record(data, status)))


def test_the_1_december_mail_would_have_been_pushed_that_evening():
    old = _rec(_data(mtd={}))
    old["mtd"] = {"from": "2026-12-01", "to": "2026-11-30", "title": "Month to date"}       # the v409 window
    found = PC.mail_findings(dt.datetime(2026, 12, 1, 19, 32, tzinfo=MX), old)
    assert [(a.key, a.severity) for a in found] == [("mail-wrong:daily-perf", MON.SEV_CRIT)]
    assert MON.in_scope(found[0].key) and "2026-11-30" in found[0].detail


def test_the_fixed_mail_is_clean_and_stays_clean_overnight():
    rec = _rec(_data())
    assert PC.mail_findings(dt.datetime(2026, 12, 1, 19, 32, tzinfo=MX), rec) == []
    assert PC.mail_findings(dt.datetime(2026, 12, 2, 9, 0, tzinfo=MX), rec) == []


def test_a_mail_that_did_not_go_out_is_a_warning_after_half_past_seven():
    y = _rec(_data())                                                       # yesterday's record only
    assert PC.mail_findings(dt.datetime(2026, 12, 2, 19, 15, tzinfo=MX), y) == []
    late = PC.mail_findings(dt.datetime(2026, 12, 2, 19, 31, tzinfo=MX), y)
    assert [(a.key, a.severity) for a in late] == [("mail-perf-missing", MON.SEV_WARN)]
    failed = PC.mail_findings(dt.datetime(2026, 12, 1, 19, 31, tzinfo=MX), _rec(_data(), "send-failed"))
    assert [a.key for a in failed] == ["mail-perf-missing"] and "send-failed" in failed[0].detail
    assert PC.mail_findings(dt.datetime(2026, 12, 1, 19, 31, tzinfo=MX), None)[0].key == "mail-perf-missing"


def test_a_finished_month_called_month_to_date_is_flagged():
    rec = _rec(_data())
    rec["mtd"]["title"] = "Month to date"
    found = PC.mail_findings(dt.datetime(2026, 12, 1, 20, 0, tzinfo=MX), rec)
    assert [a.key for a in found] == ["mail-month-label"]


def test_the_watch_reads_the_record_the_mail_writes():
    mail = (V2 / "scripts" / "daily_perf_mail.py").read_text(encoding="utf-8")
    watch = (V2 / "scripts" / "portal_check.py").read_text(encoding="utf-8")
    path = '"ARGIA_PERF_MAIL_RECORD", "/root/argia_logs/daily_perf_mail_last.json"'
    assert path in mail and path in watch and 'facts.get("perf_mail")' in (
        V2 / "argia" / "alerts" / "portal_check.py").read_text(encoding="utf-8")
    main = mail[mail.index("def main("):]
    assert main.count("_write_record(data,") == 4                           # every way the run can end after summarize


# ------------------------------------------------------------------ 4. the Ask assistant's month
def test_the_ask_overview_uses_the_month_of_the_last_closed_day(monkeypatch):
    from argia.ask import tools as T
    seen = []

    def rows(sql):
        seen.append(sql)
        return []
    monkeypatch.setattr(T, "today_mx", lambda: DEC1)
    out = T.get_portfolio_overview(rows)
    assert any("BETWEEN DATE '2026-11-01' AND DATE '2026-12-01'" in q for q in seen)
    assert out["mtd_month"] == "2026-11" and out["mtd_month_complete"] is True
