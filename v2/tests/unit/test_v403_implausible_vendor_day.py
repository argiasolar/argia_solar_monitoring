"""v403 - Taigene "lost" MXN 103,214 in 30 days with nothing wrong at the plant (Tomasz, 30 Nov 2026: "Tell me what
the fuck is wrong with Taigene, it shows we are loosing 103214MXN and we do not see any issues, please try to
reconcile the numbers with inverters").

What happened (pio06, read-only): Taigene's six inverters' counters add up to its daily figure every day
(reconciliation PASS), all producing. Its loss peer Teneria Panamericana (GTO3, 960 kWp) got 20,064 / 20,674 /
19,427 kWh on 26, 28 and 29 Nov - the Growatt PLANT daily, about 21 kWh/kWp, while Teneria's own inverter counters
said 1,099 / 1,799 / 721 kWh. The v339 rule ("the vendor plant daily wins when higher") raised the day to it, the
loss engine took Teneria as a healthy peer (it only checked the LOWER side) and expected Taigene to make about
20,000 kWh a day: 51,517 kWh / MXN 101,746 of losses that never happened.

Now: a vendor figure above 8 kWh/kWp is never the day (reconciliation FAILs it, counters kept); a day above it,
or FAILed, is never a peer and never calibrates a ratio; a one-off puts the stored days back. Invented numbers
in the shape of the real ones."""
from __future__ import annotations

import datetime as dt
import pathlib
import sys


from argia.analytics import losses as L
from argia.recon import engine as E

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "scripts"))


# ------------------------------------------------------------------ the reconciliation
class TestRecon:
    def test_a_vendor_day_no_plant_can_make_is_never_the_reference(self):
        assert E.MAX_DAILY_YIELD_KWH_KWP == 8.0
        assert E.implausible_vendor(20064.5, 960.0) and not E.implausible_vendor(3000.0, 960.0)
        assert not E.implausible_vendor(20064.5, None)                  # no kWp: nothing to judge by
        assert E.reference_kwh(1099.4, 20064.5, 960.0) == (1099.4, E.BASIS_INV)
        assert E.reference_kwh(1099.4, 20064.5) == (20064.5, E.BASIS_VENDOR_DAILY)   # old callers: unchanged
        assert E.reference_kwh(None, 20064.5, 960.0) == (None, E.BASIS_NONE)

    def test_v339_still_holds_for_a_plausible_vendor_figure(self):
        assert E.reference_kwh(2595.9, 2596.7, 960.0) == (2596.7, E.BASIS_VENDOR_DAILY)
        assert E.reference_kwh(868.3, 1464.1, 960.0) == (1464.1, E.BASIS_VENDOR_DAILY)   # our gap: vendor wins

    def test_the_day_fails_and_says_why(self):
        r = E.daily_recon(1099.4, 20064.5, 20064.5, 100.0, kwp=960.0)
        assert r.status == E.STATUS_FAIL and r.reference_kwh == 1099.4 and r.reference_basis == E.BASIS_INV
        assert "20.9 kWh/kWp" in r.note and "vendor error, inverter counters kept" in r.note
        assert chr(0x2014) not in r.note

    def test_the_nightly_job_hands_the_kwp_over(self):
        src = (V2 / "scripts" / "recon_snapshot.py").read_text(encoding="utf-8")
        assert "kwp_by_plant.get(pk)" in src
        assert src.count('kwp_by_plant={p.plant_key: getattr(p, "kwp_dc", None) for p in active}') == 2   # nightly + retry pass


# ------------------------------------------------------------------ the loss engine
class TestPeers:
    def test_plausible_day(self):
        assert L.plausible_day(3585.4, 818.33, "PASS")
        assert not L.plausible_day(20064.5, 960.0, "FAIL")
        assert not L.plausible_day(20064.5, 960.0, None)               # the yield alone rules it out
        assert not L.plausible_day(1000.0, 960.0, "FAIL")              # a FAILed day is evidence for nothing
        assert L.plausible_day(None, 960.0, None) and L.plausible_day(500.0, None, "REVIEW")


def _run(monkeypatch, bad_status="FAIL", bad_kwh=20000.0):
    import loss_daily as LD
    d1 = dt.date(2026, 11, 29)
    days = [d1 - dt.timedelta(days=k) for k in range(100, -1, -1)]
    prod, qual, rstat = {}, {}, {}
    for d in days:
        ds = d.isoformat()
        tg3 = 2.4 * 960.0                       # Teneria: 2.4 kWh/kWp a day
        prod[("GTO3", ds)] = (tg3, tg3 / 0.95)
        prod[("GTO1", ds)] = (2.4 * 1.18 * 818.33, 2.4 * 1.18 * 818.33 / 1.0)   # Taigene: 18 % more per kWp
        qual[("GTO3", ds)] = qual[("GTO1", ds)] = (True, 1.0)
        rstat[("GTO1", ds)] = rstat[("GTO3", ds)] = "PASS"
    for ds in ("2026-11-26", "2026-11-28", "2026-11-29"):
        prod[("GTO3", ds)] = (bad_kwh, 2300.0)
        rstat[("GTO3", ds)] = bad_status
    P = {"GTO1": {"kwp": 818.33, "lat": 21.12, "lon": -101.68, "pr": 0.8, "tariff": 1.975, "portfolio": "PPA", "n_inv": 6},
         "GTO3": {"kwp": 960.0, "lat": 21.10, "lon": -101.65, "pr": 0.8, "tariff": None, "portfolio": "CAPEX", "n_inv": 6}}
    monkeypatch.setattr(LD, "plants", lambda: P)
    monkeypatch.setattr(LD, "production", lambda a, b, designs=None: prod)
    monkeypatch.setattr(LD, "day_quality", lambda a, b: qual)
    monkeypatch.setattr(LD, "recon_status", lambda a, b: rstat)
    monkeypatch.setattr(LD, "tariffs", lambda a, b: {})
    monkeypatch.setattr(LD, "thermal", lambda a, b: {})
    monkeypatch.setattr(LD, "slots", lambda a, b: {})
    monkeypatch.setattr(LD, "counters", lambda a, b: {})
    from argia.kpi import design_model
    monkeypatch.setattr(design_model, "load", lambda *a, **k: {})
    out = LD.compute(dt.date(2026, 11, 25), d1)
    return {(x.plant_key, x.prod_date): x for x in out}


class TestLossEngine:
    def test_taigene_is_not_judged_by_an_impossible_neighbour(self, monkeypatch):
        r = _run(monkeypatch)
        for ds in ("2026-11-26", "2026-11-28", "2026-11-29"):
            x = r[("GTO1", ds)]
            assert x.expected_basis != "peers" and not x.peers and (x.lost_kwh or 0) == 0, (ds, x)
        ok = r[("GTO1", "2026-11-27")]                      # a normal day still uses the neighbour
        assert ok.expected_basis == "peers" and ok.peers == "GTO3" and (ok.lost_kwh or 0) == 0

    def test_the_yield_rule_holds_without_the_reconciliation(self, monkeypatch):
        r = _run(monkeypatch, bad_status=None)
        assert r[("GTO1", "2026-11-28")].expected_basis != "peers"

    def test_a_failed_day_is_not_a_peer_even_when_its_size_looks_normal(self, monkeypatch):
        r = _run(monkeypatch, bad_kwh=1800.0)
        assert r[("GTO1", "2026-11-28")].expected_basis != "peers"

    def test_before_v403_the_same_data_booked_the_phantom_loss(self, monkeypatch):
        """The control: with both new rules switched off, the old engine books the loss."""
        monkeypatch.setattr(L, "plausible_day", lambda *a, **k: True)
        r = _run(monkeypatch)
        x = r[("GTO1", "2026-11-28")]
        assert x.expected_basis == "peers" and x.lost_kwh > 15000


# ------------------------------------------------------------------ the one-off for the days already stored
class TestOneOff:
    def test_plan_and_sql(self):
        import implausible_day_fix as F
        rows = [("GTO3", "2026-11-26", 960.0, 20064.5, 20064.5, 1099.4, False),
                ("GTO3", "2026-11-27", 960.0, 740.6, 740.6, 740.6, False),          # plausible: untouched
                ("GTO3", "2026-10-26", 960.0, 20064.5, 20064.5, 1099.4, True),      # closed month: never
                ("GTO3", "2026-11-30", 960.0, 20064.5, 20064.5, None, False)]       # no counters: never
        p = F.plan(rows)
        assert [(c["date"], c["new"], c["skip"]) for c in p] == [
            ("2026-11-26", 1099.4, None), ("2026-10-26", 1099.4, "month closed"),
            ("2026-11-30", None, "no plausible counters")]
        sql = F.fix_sql(p[0])
        assert "energy_kwh = 1099.400" in sql and "AND energy_kwh = 20064.500;" in sql   # re-checks the stored value
        assert "billable_kwh - 18965.100" in sql and "pr = NULL" in sql
        assert sql.startswith("UPDATE daily_production SET") and chr(0x2014) not in sql

    def test_report_only_by_default(self):
        src = (V2 / "scripts" / "implausible_day_fix.py").read_text(encoding="utf-8")
        assert 'add_argument("--apply", action="store_true")' in src and "if a.apply and fixes:" in src
