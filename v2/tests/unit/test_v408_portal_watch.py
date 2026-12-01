"""v408 - one month rule for the whole portal, and a watch on the result (Tomasz, 1 Dec 2026: "please run some
tests to see what pages are also not correctly updated, make sure we are consistent through the whole portal
and we are not missing anything, and that we have some verification checks running on server").

The audit of 1 Dec (96 pages) found, besides the overview fixed in v406: the monitoring tile "0.0 of 0.0 MWh"
(it counted from today), the design and losses pages calling the finished November "This month" (and the
design page calling October "last month"), a December PPA report page saying "delivered 0", and 16 frozen copies
of 6 Nov / 6 Sep behind the login. The watch below, run against production before the fixes, reported exactly
those. Invented numbers in the shape of the real ones.
"""
import datetime as dt
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "server" / "bundle"))
sys.path.insert(0, str(V2 / "scripts"))

from argia.alerts import monitor as MON            # noqa: E402
from argia.alerts import portal_check as PC        # noqa: E402
from argia.report import fleet_months as FM        # noqa: E402

MX = dt.timezone(dt.timedelta(hours=-6))
DEC1 = dt.datetime(2026, 12, 1, 9, 42, tzinfo=MX)
PPA = ["GTO1", "MEX1", "MEX2", "NL1", "SLP1", "SLP2"]
NOV = {"GTO1": 87126.3, "MEX1": 57178.67, "MEX2": 52477.41, "NL1": 47677.4, "SLP1": 17921.5, "SLP2": 27657.8}


# ------------------------------------------------------------------ one month rule
def test_a_finished_month_is_named_never_this_month():
    assert FM.month_title("2026-11-30") == ("November 2026 · complete", "noviembre 2026 · completo")
    assert FM.month_title("2026-12-14", "Month to date", "Mes a la fecha") == ("Month to date", "Mes a la fecha")


def test_design_page_on_the_first():
    import design_view as DV
    p = {k: (en, a, b) for k, en, _es, a, b in DV.periods(dt.date(2026, 12, 1))}
    assert p["mtd"] == ("Nov 2026", dt.date(2026, 11, 1), dt.date(2026, 11, 30))     # was "This month"
    assert p["pm"][0] == "Oct 2026"                                                    # the month before, named
    assert DV.periods(dt.date(2026, 12, 15))[1][1] == "This month"


def test_losses_page_on_the_first():
    import losses_view as LV
    assert dict((p, en) for p, en, _ in LV.period_labels(dt.date(2026, 12, 1)))["mtd"] == "Nov 2026"
    assert LV.period_labels(dt.date(2026, 12, 15)) == LV.PERIODS
    src = (V2 / "server" / "bundle" / "losses_view.py").read_text(encoding="utf-8")
    body = src[src.index("def render("):]
    assert "enumerate(PERIODS)" not in body and "for p, en, es in PERIODS:" not in body   # every loop uses the labels
    assert body.count("enumerate(periods)") == 2 and "for p, en, es in periods:" in body


def test_monitoring_month_to_date_counts_from_the_last_closed_day():
    src = (V2 / "server" / "monitoring_gen.py").read_text(encoding="utf-8")
    assert "_month = TODAY[:7]" not in src and "_month = MTD_LAST_DAY[:7]" in src
    assert 'MTD_TITLE = FM.month_title(MTD_LAST_DAY, "Month to date", "Mes a la fecha")' in src
    pg = (V2 / "server" / "bundle" / "portal_gen.py").read_text(encoding="utf-8")
    assert 'tile(MG.MTD_TITLE[0], MG.MTD_TITLE[1],' in pg and 'tile("Month to date", "Mes a la fecha"' not in pg


def test_old_root_addresses_are_redirects_rewritten_every_run():
    pg = (V2 / "server" / "bundle" / "portal_gen.py").read_text(encoding="utf-8")
    assert "write(f'{k.lower()}/index.html', C.redirect_page(f'/report/{C.slug(k)}/'" in pg
    assert "('financial', '/report/financial/'" in pg and "('portfolio', '/map/'" in pg and "('capex', '/report/capex/'" in pg


@pytest.mark.parametrize("today, last", [("2026-12-01", "2026-11"), ("2026-12-02", "2026-12"), ("2027-01-01", "2026-12")])
def test_ppa_report_months_end_at_the_last_closed_day(today, last, tmp_path, monkeypatch):
    G = pytest.importorskip("ppa_monthly_gen")
    seen = {}

    def months(first, upto):
        seen["upto"] = upto
        return []
    monkeypatch.setattr(G.PM, "month_range", months)

    class Ctx:
        def first_month(self):
            return "2026-01"
    G.generate(Ctx(), str(tmp_path / "w"), str(tmp_path / "s"), today, pdf=False)
    assert seen["upto"] == last                                                        # no "December: delivered 0"


# ------------------------------------------------------------------ the watch: data
def test_the_day_must_be_closed_by_seven():
    assert PC.expected_last_closed(DEC1) == dt.date(2026, 11, 30)
    assert PC.expected_last_closed(DEC1.replace(hour=6, minute=30)) == dt.date(2026, 11, 29)
    late = PC.data_findings("2026-11-29", {"GTO1": "2026-11-29"}, DEC1)
    assert [a.key for a in late] == ["daily-close-late", "plant-days-missing:GTO1"]
    assert late[0].severity == MON.SEV_CRIT and MON.in_scope("daily-close-late")
    ok = PC.data_findings("2026-11-30", {"GTO1": "2026-11-30", "QRO1": "2026-07-28"}, DEC1, {"QRO1": "TETRA PAK"})
    assert [(a.key, a.severity) for a in ok] == [("plant-days-missing:QRO1", MON.SEV_WARN)]
    assert "TETRA PAK" in ok[0].title and not MON.in_scope(ok[0].key)                 # recorded, not pushed


# ------------------------------------------------------------------ the watch: pages
def _ages(**over):
    a = {p: 3.0 for p in PC.MAIN_PAGES}
    a.update({"/invoices/2026-01/factura_X_202601.html": 90000.0, "/ppa-report/2024-02/index.html": 9000.0,
              "/monitoring/sag/d/2026-07-31.html": 90000.0, "/docs/index.html": 9000.0})
    a.update(over)
    return a


def test_frozen_copies_and_a_stopped_portal_are_found():
    found = PC.page_findings(_ages(**{"/gto1/index.html": 36000.0, "/portfolio/index.html": 125000.0}), {}, None)
    assert [a.key for a in found] == ["portal-frozen"]
    assert "/gto1/index.html" in found[0].detail and "/invoices/" not in found[0].detail   # archives are kept on purpose
    stopped = PC.page_findings(_ages(**{"/report/index.html": 47.0}), {}, None)
    assert [(a.key, a.severity) for a in stopped] == [("portal-stale", MON.SEV_CRIT)] and MON.in_scope("portal-stale")
    gone = {k: v for k, v in _ages().items() if k != "/app/index.html"}
    assert "/app/index.html missing" in PC.page_findings(gone, {}, None)[0].detail


def test_the_pages_must_say_what_the_data_says():
    texts = {"/report/index.html": "13 plants · data 2024-02-29 → 2026-11-29 · Last month",
             "/monitoring/losses/index.html": "Last 30 days This month Last 7 days",
             "/monitoring/ppa/index.html": "Month to date - 0.0 of 0.0 MWh expected"}
    keys = [a.key for a in PC.page_findings(_ages(), texts, "2026-11-30")]
    assert keys == ["portal-asof", "portal-month-label", "portal-empty-month"]
    fixed = {"/report/index.html": "data 2024-02-29 → 2026-11-30 · Last month",
             "/monitoring/losses/index.html": "Last 30 days Nov 2026 Last 7 days",
             "/monitoring/ppa/index.html": "November 2026 · complete 89% 290.0 of 325.1 MWh expected"}
    assert PC.page_findings(_ages(), fixed, "2026-11-30") == []
    # inside a month "This month" is right
    assert PC.page_findings(_ages(), {"/monitoring/losses/index.html": "This month"}, "2026-12-14") == []


# ------------------------------------------------------------------ the watch: the month end
def _inv(**held):
    return {"ym": "2026-11", "plants": {n: held.get(n, []) for n in ("SAG", "TAIGENE", "VITALMEX", "PLASTIC_OMNIUM",
                                                                         "QUIMICA_COYOACAN", "HOLIDAY_INN")}}


REG = {"GTO1": 87126.3, "MEX1": 57178.7, "MEX2": 52477.4, "NL1": 47677.4, "SLP1": 17921.5, "SLP2": 27657.8}


def test_1_december_as_it_happened_would_have_been_pushed_at_07_45():
    """07:30 run: Vitalmex held for 2 centavos, SAG not closed - nobody knew until Tomasz asked."""
    closed = {pk: pk != "MEX1" for pk in PPA}
    reg = dict(REG, MEX1=None, MEX2=None)
    inv = _inv(VITALMEX=["MXN: amount 124,214.03 != 52,477.4 x 2.367 = 124,214.01"], SAG=["CLOSED: not closed"])
    at = DEC1.replace(hour=7, minute=47)
    found = PC.month_end_findings(at, PPA, closed, reg, NOV, inv)
    assert [a.key for a in found] == ["month-close-missing:2026-11", "invoices-held:2026-11"]
    assert all(a.severity == MON.SEV_CRIT and MON.in_scope(a.key) for a in found)
    assert "VITALMEX (MXN" in found[1].detail and "MEX1" in found[1].detail


def test_the_month_end_has_its_hours():
    closed = {pk: False for pk in PPA}
    assert PC.month_end_findings(DEC1.replace(hour=6, minute=20), PPA, closed, {}, {}, None) == []     # before the close
    early = PC.month_end_findings(DEC1.replace(hour=7, minute=0), PPA, closed, {}, {}, None)
    assert [a.key for a in early] == ["month-close-missing:2026-11"]                                 # invoices due 07:45
    later = PC.month_end_findings(dt.datetime(2026, 12, 3, 3, 0, tzinfo=MX), PPA, closed, {}, {}, None)
    assert [a.key for a in later] == ["month-close-missing:2026-11", "invoices-missing:2026-11"]   # and it stays


def test_issued_invoices_must_equal_the_daily_table():
    closed = {pk: True for pk in PPA}
    assert PC.month_end_findings(DEC1, PPA, closed, REG, NOV, _inv()) == []          # 1 decimal vs 2: inside 0.05
    off = PC.month_end_findings(DEC1, PPA, closed, dict(REG, GTO1=87126.1), NOV, _inv())
    assert [a.key for a in off] == ["invoice-vs-table:2026-11"] and "87,126.10" in off[0].detail


def test_the_pages_agree_on_the_month():
    texts = {"/report/invoices/index.html": "Invoice annexes November 2026 6 annexes · 290,039 kWh · $650,713.98",
             "/ppa-report/index.html": "Month to date - - PDF November 2026 Draft 290.0 -16% -22% 93%"}
    assert PC.cross_page_findings("2026-11", 290039.1, 290039.08, texts) == []
    bad = {"/report/invoices/index.html": texts["/report/invoices/index.html"].replace("290,039", "290,017"),
           "/ppa-report/index.html": texts["/ppa-report/index.html"].replace("290.0", "289.7")}
    assert [a.key for a in PC.cross_page_findings("2026-11", 290039.1, 290039.08, bad)] == [
        "page-invoices-total:2026-11", "page-ppa-report-month:2026-11"]


# ------------------------------------------------------------------ the watch watched
def test_a_dead_watch_is_critical():
    now = dt.datetime(2026, 12, 1, 16, 0, tzinfo=dt.timezone.utc)
    assert [a.key for a in MON.portal_alerts(None, now)] == ["portal-check-stale"]
    old = {"generated_utc": "2026-12-01T14:00:00Z", "findings": []}
    assert MON.portal_alerts(old, now)[0].severity == MON.SEV_CRIT and MON.in_scope("portal-check-stale")
    fresh = {"generated_utc": "2026-12-01T15:32:00Z",
             "findings": [{"key": "portal-frozen", "severity": "WARNING", "title": "t", "detail": "d"}]}
    assert [a.key for a in MON.portal_alerts(fresh, now)] == ["portal-frozen"]
    assert "argia-portal-check" in MON.MONITORING_UNITS                                # a failing run is CRITICAL too
    mailer = (V2 / "scripts" / "alert_mailer.py").read_text(encoding="utf-8")
    assert "monitor.portal_alerts(gather_portal_check(), now)" in mailer


def test_the_watch_runs_every_half_hour_before_the_health_job():
    t = (V2 / "server" / "bundle" / "argia-portal-check.timer").read_text(encoding="utf-8")
    s = (V2 / "server" / "bundle" / "argia-portal-check.service").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:02/30:00" in t and "run_job.sh portal-check portal_check.py" in s


def test_the_watch_only_reads():
    src = (V2 / "scripts" / "portal_check.py").read_text(encoding="utf-8")
    assert "psql_exec" not in src and all(q.strip().startswith("SELECT") for q in
                                          __import__("re").findall(r'psql_rows\(\s*f?"([A-Z]+)', src) or ["SELECT"])
    assert "os.replace(tmp, OUT)" in src                                               # the report is written whole


def test_run_all_on_the_real_1_december_facts():
    """The facts of 1 Dec 09:42 MX after the re-issue - only the known QRO1 gap is left."""
    facts = {"names": {"QRO1": "TETRA PAK"}, "ppa": PPA, "fleet_last": "2026-11-30",
             "plant_last": dict({pk: "2026-11-30" for pk in PPA}, QRO1="2026-07-28"),
             "closed": {pk: True for pk in PPA}, "register": REG, "table": NOV, "invariants": _inv(),
             "ages_min": _ages(), "texts": {"/report/index.html": "data 2024-02-29 → 2026-11-30 · Last month"}}
    assert [a.key for a in PC.run_all(DEC1, facts)] == ["plant-days-missing:QRO1"]
