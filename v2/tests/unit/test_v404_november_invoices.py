"""v404 - November 2026 invoices (Tomasz, 1 Dec 2026: "why we do not have invoices updated for November yet?? please
first of all fix the invoices, validate them against inverter productions and in second part check what hapened to
the script that is generating invocies automatically").

The job ran on time (1 Dec 07:30 MX) and published four. Two were held:
* Vitalmex by the arithmetic gate itself: the pesos are priced from the unrounded day sum (52,477.41 kWh, Huawei
  reports days to 0.01) = MXN 124,214.03, but the check multiplied the ONE-decimal 52,477.4 = 124,214.01 and held
  a correct invoice for 2 centavos (October had a register row, so the check never took that path);
* SAG because Huawei's 7 Nov (2,256.7 kWh) arrived after the nightly snapshot (2,229.5): the month is 27.4 kWh
  short of the portal month and the close stayed open - fixed with the existing backfill.
And three published invoices missed Growatt's portal month by 0.1-0.2 kWh (1 Nov stored below Growatt's day; the
self-heal only raised from 1 %). Invented numbers in the shape of the real ones."""
import datetime as dt
import pathlib

from argia.finance import invariants as INV
from argia.finance.annex import ATOM_WIDTH, rollup_month
from argia.recon import backfill as B

V2 = pathlib.Path(__file__).resolve().parents[2]


def _vitalmex():
    """30 November days of Huawei dailies to 0.01 kWh adding up to 52,477.41, no register row yet."""
    d0 = dt.date(2026, 1, 1)
    days, atoms = [], []
    nov = [1749.25] * 29 + [52477.41 - 1749.25 * 29]
    for i in range(365):
        iso = (d0 + dt.timedelta(days=i)).isoformat()
        days.append(iso)
        a = [None] * ATOM_WIDTH
        if iso[:7] == "2026-11":
            a = [nov[int(iso[8:]) - 1], 1800.0, 1750.0, 0.0, 0.2, 0.85, 1.0, 0.01]
        elif iso < "2026-11-01":
            a = [1700.0, 1800.0, 1750.0, 0.0, 0.2, 0.85, 1.0, 0.01]
        atoms.append(a)
    return {"plant_key": "MEX2", "kwp": 609.84, "days": days, "atoms": atoms,
            "tariff_by_month": {"2026-%02d" % m: 2.367 for m in range(1, 13)}, "co2_factor": 0.4, "history": {}}


def test_two_decimal_dailies_do_not_hold_a_correct_invoice():
    p = _vitalmex()
    r = rollup_month(p, "2026-11")
    assert r["billable_kwh"] == 52477.4 and r["amount_mxn"] == 124214.03      # what the annex shows
    assert INV.check_annex(p, "2026-11", 609.84) == []                          # was: MXN ... = 124,214.01


def test_the_mxn_rule_still_catches_a_real_error():
    p = _vitalmex()
    p["history"] = {"2026-11": {"kwh": 52477.41, "penalty": 0.0, "income": 124214.04}}   # one centavo off
    assert [v.rule for v in INV.check_annex(p, "2026-11", 609.84)] == ["MXN"]


def test_the_self_heal_raises_below_one_percent():
    assert B.MIN_RAISE_KWH == 0.05
    assert B.classify_day(3898.7, 3898.9)[0] == B.CLASS_OK          # the classification is unchanged ...
    src = (V2 / "scripts" / "recon_snapshot.py").read_text(encoding="utf-8")
    assert "r.reference_kwh - kpi >= B.MIN_RAISE_KWH" in src          # ... the nightly heal raises it anyway
    heal = src[src.index("cls, _delta = B.classify_day(kpi, r.reference_kwh)"):]
    assert heal.index("B.MIN_RAISE_KWH") < heal.index("build_fix_sql")
    # and the fix SQL stays raise-only
    sql = B.build_fix_sql("GTO1", "2026-11-01", 3898.9, 3898.7, basis="vendor_plant_daily")
    assert "daily_production.energy_kwh < 3898.900" in sql


# ------------------------------------------------------------------ v405: what the re-issue run found
def test_a_difference_at_the_tolerance_is_inside_it():
    """SAG October: 57,788.25 kWh invoiced, the annex shows 57,788.2 - 0.05 apart, float made it 0.05000000003."""
    assert not INV._over(57788.25 - 57788.2, INV.KWH_TOL)
    assert INV._over(57788.31 - 57788.2, INV.KWH_TOL)
    src = (V2 / "argia" / "finance" / "invariants.py").read_text(encoding="utf-8")
    assert src.count("> tol") == 1 and "> KWH_TOL" not in src and "> TABLE_TOL_KWH" not in src   # only in _over


def test_every_reconcile_day_caller_gets_the_plausibility_cap():
    """1 Dec: recon_backfill called reconcile_day without the kWp and raised Teneria back to 20 MWh a day."""
    src = (V2 / "scripts" / "recon_snapshot.py").read_text(encoding="utf-8")
    body = src[src.index("def reconcile_day("):src.index("interval = interval_by_plant(date_iso)")]
    assert "if not kwp_by_plant:" in body and "kwp_by_plant = plant_kwp()" in body


def test_the_backfill_raises_below_one_percent_but_never_to_an_impossible_day():
    src = (V2 / "scripts" / "recon_backfill.py").read_text(encoding="utf-8")
    assert "v - k >= B.MIN_RAISE_KWH" in src and 'E.implausible_vendor(v, getattr(p, "kwp_dc", None))' in src
    loop = src[src.index("cls, delta = B.classify_day(k, v)"):src.index("SUMMARY")]
    assert loop.index("IMPLAUSIBLE") < loop.index("build_fix_sql")
