"""v406 - the month end, twice (Tomasz, 1 Dec 2026).

1. "looks that fleet overview is not updated with recent data as it is already december": the data was current
   (every plant through 30 Nov), but on the 1st the overview drew the finished November as the running month
   and called it "This month"; and QRO1 (no data since 28 Jul) still counted 55 MWh of expectation.
2. SAG's November had to be closed by hand: Huawei uploaded 7 Nov and the end of 30 Nov after our nightly
   snapshots, so the 06:10 close saw 57,155.72 kWh against the portal month 57,178.67.
Invented numbers in the shape of the real ones.
"""
import datetime as dt
import pathlib

import pytest

from argia.recon import engine as E
from argia.recon import month_refresh as MR
from argia.report import fleet_months as FM

V2 = pathlib.Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ 1. the overview's months
def _monthly():
    m = {}
    for i in range(1, 12):
        m[("A", f"2026-{i:02d}")] = 1000.0 * i
    for i in range(1, 8):
        m[("Q", f"2026-{i:02d}")] = 500.0                 # silent since July
    m[("Z", "2026-11")] = 0.0                              # reported, produced nothing
    return m


def _expected(k, m):
    return {"A": 2000.0, "Q": 550.0, "Z": 300.0}[k]


@pytest.mark.parametrize("asof, done", [("2026-11-30", True), ("2026-11-29", False), ("2026-12-31", True),
                                        ("2026-02-28", True), ("2028-02-28", False), ("2028-02-29", True)])
def test_a_month_is_complete_when_its_last_day_is_closed(asof, done):
    assert FM.month_complete(asof) is done


def test_on_the_first_november_is_a_finished_month():
    pairs, flags, cur_exp, silent = FM.year_columns("2026-11-30", ["A", "Q", "Z"], _monthly(), _expected)
    assert flags[10] is False and pairs[10] == ("2026-11", 11000.0)      # actual, not "actual over expected"
    assert flags[11] is True and cur_exp is None                           # December: expected only
    assert silent == ["Q"]                                                  # Z reported 0 kWh - that is data
    assert pairs[11] == ("2026-12", 2000.0 + 300.0)                        # Q's 550 is not expected of anybody


def test_inside_a_month_it_is_still_the_running_month():
    m = _monthly()
    m[("A", "2026-12")] = 400.0
    m[("Z", "2026-12")] = 10.0
    pairs, flags, cur_exp, silent = FM.year_columns("2026-12-05", ["A", "Q", "Z"], m, _expected)
    assert flags[11] == 2 and pairs[11] == ("2026-12", 410.0) and cur_exp == 2300.0
    assert flags[10] is False and silent == ["Q"]


def test_december_31_closes_the_whole_year():
    m = {("A", f"2026-{i:02d}"): 1.0 for i in range(1, 13)}
    _p, flags, cur_exp, _s = FM.year_columns("2026-12-31", ["A"], m, _expected)
    assert flags == [False] * 12 and cur_exp is None


def test_the_overview_says_last_month_and_names_the_silent_plant():
    pg = (V2 / "server" / "bundle" / "portal_gen.py").read_text(encoding="utf-8")
    body = pg[pg.index("def report_overview("):pg.index("def plant_cards(")]
    assert "RG.FM.month_complete(RG.asof)" in body and 'tile("Last month", "Mes anterior"' in body
    assert "RG.no_data_keys(list(keys))" in body and "{no_data}" in body and "{m_tile}" in body
    rg = (V2 / "server" / "bundle" / "report_gen.py").read_text(encoding="utf-8")
    assert "return FM.year_columns(asof, keys, monthly_kwh, expected_month_kwh, drop_silent)[:3]" in rg


# ------------------------------------------------------------------ 2. Huawei's late uploads at the close
NOV = [f"2026-11-{d:02d}" for d in range(1, 31)]
L0 = 900000.0                                   # lifetime register at the end of October


def _history(total):
    h = {d: 1900.0 for d in NOV}
    h["2026-11-30"] = round(total - 1900.0 * 29, 2)
    return h


def _never(_v):
    return False


def _close(monthly, life_end, table):
    return E.monthly_close(None, 57128.3, monthly, L0, life_end, None, 30, 30, 57128.3, 30,
                           daily_table_sum_kwh=table, daily_table_days=30)


def test_sag_november_closes_itself_at_the_portal_month():
    hist = _history(57178.67)
    stored = dict(hist, **{"2026-11-30": hist["2026-11-30"] - 22.95})
    r = MR.refresh(30, hist, stored, snap_monthly=57155.72, snap_life_end=L0 + 57155.72,
                   live_total=L0 + 57178.67 + 312.4, live_month_so_far=312.4,      # 1 Dec so far: 312.4 kWh
                   min_raise_kwh=0.05, implausible=_never)
    assert r.monthly == 57178.67 and r.life_end == pytest.approx(L0 + 57178.67)
    assert r.raises == [("2026-11-30", hist["2026-11-30"], stored["2026-11-30"])]
    mc = _close(r.monthly, r.life_end, 57178.67)
    assert (mc.status, mc.billing_basis, mc.billing_kwh) == (E.STATUS_PASS, E.BASIS_MONTHLY, 57178.67)
    # before v406 the snapshot month was billed - 22.95 kWh short of the portal
    assert _close(57155.72, L0 + 57155.72, 57155.72).billing_kwh == 57155.72


def test_a_refreshed_month_the_lifetime_register_does_not_confirm_is_not_auto_closed():
    hist = _history(57355.72)                                      # +200 kWh, no live lifetime to confirm it
    r = MR.refresh(30, hist, dict(hist), 57155.72, L0 + 57155.72, None, None, 0.05, _never)
    assert r.monthly == 57355.72 and r.life_end == L0 + 57155.72
    assert _close(r.monthly, r.life_end, 57355.72).status != E.STATUS_PASS


def test_nothing_is_ever_lowered():
    hist = _history(57000.0)
    r = MR.refresh(30, hist, {d: v + 1 for d, v in hist.items()}, 57155.72, L0 + 57155.72,
                   L0 + 57000.0, 0.0, 0.05, _never)
    assert r.monthly == 57155.72 and r.life_end == L0 + 57155.72 and r.raises == []


def test_an_incomplete_history_keeps_the_snapshot_month():
    hist = _history(57178.67)
    del hist["2026-11-07"]
    r = MR.refresh(30, hist, {}, 57155.72, None, None, None, 0.05, _never)
    assert r.monthly == 57155.72 and "29/30 days" in r.note
    hist["2026-11-07"] = None
    assert MR.refresh(30, hist, {}, 57155.72, None, None, None, 0.05, _never).monthly == 57155.72


def test_which_days_are_raised():
    hist = {"2026-11-01": 100.0, "2026-11-02": 100.0, "2026-11-03": 100.0, "2026-11-04": 9999.0,
            "2026-11-05": 100.0}
    stored = {"2026-11-01": 99.96, "2026-11-02": 99.95, "2026-11-04": 50.0, "2026-11-05": 120.0}
    r = MR.refresh(30, hist, stored, None, None, None, None, 0.05, lambda v: v > 5000)
    assert r.raises == [("2026-11-02", 100.0, 99.95), ("2026-11-03", 100.0, None)]   # not 0.04, not 9999, never down


@pytest.mark.parametrize("first, today, ok", [("2026-11-01", "2026-12-01", True), ("2026-11-01", "2026-12-31", True),
                                              ("2026-11-01", "2026-11-30", False), ("2026-11-01", "2027-01-01", False),
                                              ("2026-12-01", "2027-01-01", True), ("2027-01-01", "2027-02-28", True)])
def test_the_live_lifetime_only_in_the_month_right_after(first, today, ok):
    assert MR.month_after(dt.date.fromisoformat(first), dt.date.fromisoformat(today)) is ok


def test_the_close_refreshes_huawei_before_it_judges():
    src = (V2 / "scripts" / "recon_close.py").read_text(encoding="utf-8")
    body = src[src.index("def close_month("):src.index("def main(")]
    assert body.index("refresh_huawei(") < body.index("E.monthly_close(")
    assert "set() if dry_run else manually_closed" in body             # a dry run checks a hand-closed month too
    assert "_txt(note)" in body and "_txt(mc.note)" not in body          # the refresh note is kept with the close
    fn = src[src.index("def refresh_huawei("):src.index("def close_month(")]
    assert fn.index("if not dry_run:") < fn.index("psql_exec(B.build_fix_sql(")
    assert "MR.month_after(first, today)" in fn
    # v407: an old (invoiced) month re-run is never refreshed - nothing is fetched or raised under its invoice
    assert fn.index("if not MR.month_after(first, today):") < fn.index("RB.fetch_huawei(")


def test_a_shortfall_of_exactly_0_05_kwh_is_raised_everywhere():
    """Found writing v406: 100.0 - 99.95 is 0.0499999... in float, so v404/v405's '>= 0.05' skipped it."""
    from argia.recon import backfill as B
    assert B.raise_due(100.0, 99.95) and B.raise_due(3898.9, 3898.85) and not B.raise_due(100.0, 99.96)
    for f in ("recon_snapshot.py", "recon_backfill.py"):
        assert ">= B.MIN_RAISE_KWH" not in (V2 / "scripts" / f).read_text(encoding="utf-8")


def test_a_plant_page_keeps_its_own_expectation():
    """QRO1's own page still shows what QRO1 should make; only the fleet sums leave it out."""
    pairs, flags, _c, silent = FM.year_columns("2026-11-30", ["Q"], _monthly(), _expected, drop_silent=False)
    assert silent == ["Q"] and pairs[11] == ("2026-12", 550.0)
    rg = (V2 / "server" / "bundle" / "report_gen.py").read_text(encoding="utf-8")
    assert "year_months_with_flags([k], drop_silent=False)" in rg
    assert 't("Last month","Mes anterior") if FM.month_complete(asof)' in rg      # the older fleet page too
