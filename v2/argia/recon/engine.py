"""Reconciliation engine - PURE functions, no I/O.

Four checks at month close (external reconciliation advice, 2026-08):
    CHECK 1  Σ interval (our 5-min telemetry)  vs  Σ vendor daily counters
    CHECK 2  Σ vendor daily counters           vs  vendor monthly counter
    CHECK 3  lifetime counter delta (our own nightly snapshots)
    CHECK 4  lifetime delta                    vs  vendor monthly counter

Billing control priority (most tamper-proof first): lifetime delta >
vendor monthly > Σ vendor daily > Σ interval. Interval data is analytics
and verification - a comms gap between 13:00 and 17:00 must never shrink
an invoice, because the cumulative counter still captured it.

Statuses follow the AGS PASS / REVIEW / FAIL convention (AGS-701 §7);
missing data is flagged, never silently used (AGS-901 R6).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

# Thresholds, percent. Daily counters are coarse (Growatt reports 0.1 kWh
# steps), so daily tolerance is looser than the monthly close.
DAILY_PASS_PCT = 1.0
DAILY_REVIEW_PCT = 3.0
MONTHLY_PASS_PCT = 0.5
"""select_billing: the portal month is replaced by the Σ of the inverter
counters only when the counters prove more than this much above it."""
MONTHLY_REVIEW_PCT = 1.5
CLOSE_PASS_PCT = 0.05
"""v341: an AUTO-close needs the independent counters to agree within
this much (lifetime register vs the portal month). October 2026, all six
PPA plants: 0.000-0.010 %. At the old 0.5 % a Growatt month whose nightly
snapshots missed 0.3 % of late uploads auto-closed 217 kWh short (black-
swan scenario S12). Above it the month waits for a person (REVIEW)."""
DAILY_TABLE_TOL_KWH = 2.0
"""v341: the daily table (daily_production, what the annex shows day by
day) must add up to the billed month within this many kWh, or the month
is not auto-closed. Covers the vendors' own rounding (Growatt 0.1 kWh per
day = 1.55 kWh a month; Huawei's dailies vs its month counter: Vitalmex
Oct 2026 0.45 kWh)."""
# Below this interval completeness the interval sum is expected to
# undercount - CHECK 1 then informs, it does not fail the close.
COMPLETENESS_MIN_PCT = 95.0

STATUS_PASS = "PASS"
STATUS_REVIEW = "REVIEW"
STATUS_FAIL = "FAIL"
STATUS_NO_DATA = "NO_DATA"

BASIS_DAILY_REF = "inverter_counter_daily_sum"
"""v206: Σ over the month of the daily reference - the inverters' own
eToday counters (the vendor plant-daily only where it is higher)."""
BASIS_LIFETIME = "lifetime_delta"
BASIS_MONTHLY = "vendor_monthly"
BASIS_DAILY_SUM = "vendor_daily_sum"
BASIS_INTERVAL = "interval_sum"
BASIS_NONE = "none"


def variance_pct(measured: Optional[float],
                 reference: Optional[float]) -> Optional[float]:
    """(measured - reference) / reference * 100.

    Both zero -> 0.0 (a no-production day matching is a match). Reference
    zero but measured non-zero, or either side missing -> None (undefined
    - the caller flags it rather than dividing by zero).
    """
    if measured is None or reference is None:
        return None
    if reference == 0:
        return 0.0 if measured == 0 else None
    return (measured - reference) / reference * 100.0


# ---------------------------------------------------------------------------
# Daily reconciliation.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DailyRecon:
    interval_kwh: Optional[float]      # Σ inverter eToday counters (our samples)
    vendor_daily_kwh: Optional[float]  # the vendor's PLANT daily figure
    kpi_kwh: Optional[float]
    completeness_pct: Optional[float]
    variance_pct: Optional[float]      # inverter counters vs vendor plant daily
    status: str
    note: str
    reference_kwh: Optional[float] = None   # v206: the day's billing reference
    reference_basis: str = BASIS_NONE


BASIS_INV = "inverter_counters"
BASIS_VENDOR_DAILY = "vendor_plant_daily"

MAX_DAILY_YIELD_KWH_KWP = 8.0
"""v403: no fixed PV plant in Mexico makes more than this per kWp in a day (fleet maximum since 2025:
7.4 kWh/kWp; a clear June day on the best plane about 8 kWh/m2 x PR 0.9 = 7.2). A vendor plant-daily
figure above it is a vendor error, never energy: Teneria Panamericana (GTO3, 960 kWp) 26, 28 and 29 Nov
2026, the Growatt plant daily said 20,064 / 20,674 / 19,427 kWh while its six inverters' own counters
said 1,099 / 1,799 / 721 kWh. The v339 "vendor wins when higher" rule raised the day to it, and the
loss engine, using it as Taigene's peer, booked Taigene MXN 101,746 of losses that never happened."""


def implausible_vendor(vendor_daily_kwh: Optional[float], kwp: Optional[float]) -> bool:
    """v403: True when the vendor plant-daily figure is more than a plant of ``kwp`` can make in a day.
    Unknown kWp -> False (nothing to judge by). Pure."""
    return bool(vendor_daily_kwh is not None and kwp and kwp > 0
                and vendor_daily_kwh / kwp > MAX_DAILY_YIELD_KWH_KWP)


def reference_kwh(inverter_counter_kwh: Optional[float],
                  vendor_daily_kwh: Optional[float],
                  kwp: Optional[float] = None
                  ) -> tuple[Optional[float], str]:
    """The day's energy reference. v206, Tomasz 2026-09-05: the inverters'
    own eToday registers are the proof; the vendor's plant-daily figure
    (server-side, built from uploaded 5-min data - SLP2 2026-09-04 lost
    145 kWh of a link gap that way) never LOWERS them. v339: the vendor
    plant daily is taken whenever it is HIGHER (the inverters' 0.1 kWh
    steps lose a little every day). Never lowers. v403: a vendor figure the
    plant cannot have made (``implausible_vendor``) is never the reference. Pure."""
    if implausible_vendor(vendor_daily_kwh, kwp):
        vendor_daily_kwh = None
    if inverter_counter_kwh is None and vendor_daily_kwh is None:
        return None, BASIS_NONE
    if inverter_counter_kwh is None:
        return vendor_daily_kwh, BASIS_VENDOR_DAILY
    if vendor_daily_kwh is None:
        return inverter_counter_kwh, BASIS_INV
    # v339 (Tomasz 2026-11-02, "take the inverters' portal numbers"): the vendor
    # plant daily wins whenever it is HIGHER, by any amount. Each inverter's
    # eToday comes in 0.1 kWh steps, so their sum ran 0.1-0.5 kWh/day below the
    # portal on almost every day (October: Taigene -7.8 kWh, Holiday Inn -3.3).
    if vendor_daily_kwh > inverter_counter_kwh:
        return vendor_daily_kwh, BASIS_VENDOR_DAILY
    return inverter_counter_kwh, BASIS_INV


def daily_recon(interval_kwh: Optional[float],
                vendor_daily_kwh: Optional[float],
                kpi_kwh: Optional[float],
                completeness_pct: Optional[float],
                kwp: Optional[float] = None) -> DailyRecon:
    """Judge one plant-day. ``interval_kwh`` is Σ of the inverters' own
    eToday counters as we sampled them; the vendor plant-daily figure is
    the cross-check. v206: the inverter counters are the reference - a
    vendor figure BELOW them is the vendor's upload gap (REVIEW, never
    FAIL); a vendor figure ABOVE them is our collection gap (the
    reference rises to it, never lowers)."""
    notes: List[str] = []
    var = variance_pct(interval_kwh, vendor_daily_kwh)
    ref, basis = reference_kwh(interval_kwh, vendor_daily_kwh, kwp)
    if implausible_vendor(vendor_daily_kwh, kwp):
        # v403: the vendor's plant figure is impossible - a vendor error, the counters are the day
        note = (f"vendor plant daily {vendor_daily_kwh:,.1f} kWh = {vendor_daily_kwh / kwp:.1f} kWh/kWp is more than "
                f"a plant can make ({MAX_DAILY_YIELD_KWH_KWP:g} kWh/kWp) - vendor error, inverter counters kept")
        return DailyRecon(interval_kwh, vendor_daily_kwh, kpi_kwh, completeness_pct, var, STATUS_FAIL, note,
                          ref, basis)

    if interval_kwh is None and vendor_daily_kwh is None:
        status = STATUS_NO_DATA
        notes.append("no inverter counters and no vendor counter")
    elif vendor_daily_kwh is None:
        status = STATUS_REVIEW
        notes.append("no vendor daily counter - inverter counters only")
    elif interval_kwh is None:
        status = STATUS_REVIEW
        notes.append("no inverter counters - collection gap, vendor plant daily only")
    elif var is None:
        status = STATUS_REVIEW
        notes.append("vendor counter 0 but inverter counters non-zero - counter anomaly")
    elif (completeness_pct is not None
          and completeness_pct < COMPLETENESS_MIN_PCT):
        # Our undercount is EXPECTED here; the vendor counter still
        # captured the day. Flag, never FAIL on our own gap (AGS-901 R6).
        status = STATUS_REVIEW
        notes.append(f"completeness {completeness_pct:.1f}% < "
                     f"{COMPLETENESS_MIN_PCT:g}% - undercount expected "
                     f"({var:+.2f}%)")
    elif abs(var) <= DAILY_PASS_PCT:
        status = STATUS_PASS
        notes.append(f"inverter counters vs vendor plant daily {var:+.2f}%")
    elif var > 0:
        # the inverters' own registers hold MORE than the vendor's plant
        # figure: the vendor lost uploads (SLP2 2026-09-04 +10.6%); the
        # counters are the reference and the proof
        status = STATUS_REVIEW
        notes.append(f"inverter counters {var:+.2f}% above the vendor plant "
                     "daily - vendor upload gap; inverter counters kept")
    elif abs(var) <= DAILY_REVIEW_PCT:
        status = STATUS_REVIEW
        notes.append(f"inverter counters vs vendor {var:+.2f}% (> {DAILY_PASS_PCT:g}%)")
    else:
        status = STATUS_FAIL
        notes.append(f"inverter counters vs vendor {var:+.2f}% (> {DAILY_REVIEW_PCT:g}%)")

    kvar = variance_pct(kpi_kwh, ref)
    if kvar is not None and abs(kvar) > DAILY_PASS_PCT:
        notes.append(f"KPI row vs reference {kvar:+.2f}%")
    if kvar is not None and kvar > DAILY_REVIEW_PCT and status == STATUS_PASS:
        # v305: both counters agree but the day's figure is far HIGHER -
        # the counters froze (the logger lost its connection) and the day
        # was corrected later from the vendor history. Not a PASS: the
        # counters are not the evidence for this day (SAG 25 Sep: 264 vs 2,013 kWh)
        status = STATUS_REVIEW
        notes.append("counters froze (lost connection) - the day was corrected from the vendor history")

    note = "; ".join(notes)
    return DailyRecon(interval_kwh, vendor_daily_kwh, kpi_kwh,
                      completeness_pct, var, status, note, ref, basis)


# ---------------------------------------------------------------------------
# Monthly close - the four checks + billing-basis selection.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MonthlyClose:
    interval_sum_kwh: Optional[float]
    vendor_daily_sum_kwh: Optional[float]
    vendor_monthly_kwh: Optional[float]
    lifetime_delta_kwh: Optional[float]
    completeness_pct: Optional[float]
    check1_pct: Optional[float]   # interval sum   vs Σ vendor daily
    check2_pct: Optional[float]   # Σ vendor daily vs vendor monthly
    check4_pct: Optional[float]   # vendor monthly vs lifetime delta
    billing_kwh: Optional[float]
    billing_basis: str
    status: str
    note: str


def lifetime_delta(lifetime_start_kwh: Optional[float],
                   lifetime_end_kwh: Optional[float]) -> Optional[float]:
    """Month energy from two lifetime-counter snapshots (end of previous
    month, end of this month). A negative delta means a counter reset or
    inverter swap - returned as None so it can never become an invoice."""
    if lifetime_start_kwh is None or lifetime_end_kwh is None:
        return None
    d = round(lifetime_end_kwh - lifetime_start_kwh, 3)
    return d if d >= 0 else None


def select_billing(lifetime_delta_kwh: Optional[float],
                   vendor_monthly_kwh: Optional[float],
                   vendor_daily_sum_kwh: Optional[float],
                   interval_sum_kwh: Optional[float],
                   daily_days: int, days_in_month: int,
                   daily_ref_sum_kwh: Optional[float] = None,
                   daily_ref_days: int = 0,
                   ) -> tuple[Optional[float], str]:
    """Billing control value + basis.

    v339 (Tomasz 2026-11-02: invoices carry the month the vendor portal
    shows): FIRST the portal month - the vendor month counter (Huawei,
    SolarEdge), else the full-month Σ of the vendor plant dailies (Growatt
    has no month counter; its portal month is that sum). The portal month
    is only taken when it is not BELOW the full-month Σ of the daily
    references (inverter counters) by more than MONTHLY_PASS_PCT - when
    the counters prove more energy, an incomplete portal (late uploads,
    an early nightly snapshot) must never shrink an invoice, and the
    counters' sum is billed instead. Then the lifetime delta, then the
    bare interval sum. Any Σ only qualifies with EVERY day covered.
    """
    ref = daily_ref_sum_kwh if (daily_ref_sum_kwh is not None and daily_ref_days >= days_in_month) else None
    portal, pbasis = None, BASIS_NONE
    if vendor_monthly_kwh is not None:
        portal, pbasis = vendor_monthly_kwh, BASIS_MONTHLY
    elif vendor_daily_sum_kwh is not None and daily_days >= days_in_month:
        portal, pbasis = vendor_daily_sum_kwh, BASIS_DAILY_SUM
    if portal is not None:
        if ref is not None and portal < ref * (1 - MONTHLY_PASS_PCT / 100.0):
            return ref, BASIS_DAILY_REF
        return portal, pbasis
    if ref is not None:
        return ref, BASIS_DAILY_REF
    if lifetime_delta_kwh is not None:
        return lifetime_delta_kwh, BASIS_LIFETIME
    if interval_sum_kwh is not None:
        return interval_sum_kwh, BASIS_INTERVAL
    return None, BASIS_NONE


def monthly_close(interval_sum_kwh: Optional[float],
                  vendor_daily_sum_kwh: Optional[float],
                  vendor_monthly_kwh: Optional[float],
                  lifetime_start_kwh: Optional[float],
                  lifetime_end_kwh: Optional[float],
                  completeness_pct: Optional[float],
                  daily_days: int,
                  days_in_month: int,
                  daily_ref_sum_kwh: Optional[float] = None,
                  daily_ref_days: int = 0,
                  daily_table_sum_kwh: Optional[float] = None,
                  daily_table_days: Optional[int] = None) -> MonthlyClose:
    """Run the four checks for one plant-month and pick the billing value.

    Status: PASS when every computable counter-vs-counter check is inside
    MONTHLY_PASS_PCT and a counter-based billing value exists; FAIL when a
    check exceeds MONTHLY_REVIEW_PCT; REVIEW in between, for coverage
    gaps, or when billing had to fall back below the counter sources.
    CHECK 1 (interval vs counters) informs - with low completeness an
    interval undercount is expected and must not fail the close.

    v341 (Tomasz 2026-11-02, "it is not possible that we have overflow of
    any energy or mxn between months"): ``daily_table_sum_kwh`` is the Σ
    of the month's daily_production energy (the annex day table). An
    auto-close needs it to cover every day and add up to the billed month
    within DAILY_TABLE_TOL_KWH.
    """
    notes: List[str] = []
    ld = lifetime_delta(lifetime_start_kwh, lifetime_end_kwh)
    if (lifetime_start_kwh is not None and lifetime_end_kwh is not None
            and ld is None):
        notes.append("lifetime counter went BACKWARDS - reset/swap? "
                     "excluded from billing")

    c1 = variance_pct(interval_sum_kwh, vendor_daily_sum_kwh)
    c2 = variance_pct(vendor_daily_sum_kwh, vendor_monthly_kwh)
    c4 = variance_pct(vendor_monthly_kwh, ld)

    billing, basis = select_billing(ld, vendor_monthly_kwh,
                                    vendor_daily_sum_kwh, interval_sum_kwh,
                                    daily_days, days_in_month,
                                    daily_ref_sum_kwh, daily_ref_days)
    # v206 cross-check: the plant-level counters against the Σ of daily
    # inverter-counter references. A lifetime delta ABOVE the sum means
    # days where we had no inverter data at all; BELOW means the vendor
    # lost uploads (the SLP2 pattern) - informational either way.
    c3 = variance_pct(daily_ref_sum_kwh, ld) if basis == BASIS_DAILY_REF else None

    # v339: the nightly daily snapshots (Σ vendor daily) lag behind late
    # vendor uploads (SAG 2026-10: 16 days caught before Huawei caught up,
    # -12.7 % against a month counter that equals the lifetime register).
    # With a lifetime register the month counter is checked against it and
    # CHECK2 informs; without one CHECK2 is the only cross-check and counts.
    if c4 is not None:
        hard_checks = [c4]
        if c2 is not None and abs(c2) > MONTHLY_PASS_PCT:
            notes.append(f"CHECK2 Σ nightly vendor daily snapshots vs month counter {c2:+.2f}% "
                         "- late vendor uploads after our snapshots; the month counter agrees "
                         "with the lifetime register")
    elif basis == BASIS_DAILY_SUM and ld is not None:
        # Growatt: no month counter - the portal month (Σ vendor daily) is
        # checked against the lifetime register instead
        c4 = variance_pct(vendor_daily_sum_kwh, ld)
        hard_checks = [c4]
    else:
        hard_checks = [c for c in (c2,) if c is not None]
    low_completeness = (completeness_pct is not None
                        and completeness_pct < COMPLETENESS_MIN_PCT)

    if billing is None:
        status = STATUS_NO_DATA
        notes.append("no billing-grade value from any source")
    elif any(abs(c) > MONTHLY_REVIEW_PCT for c in hard_checks):
        status = STATUS_FAIL
        notes.append("counter sources disagree beyond "
                     f"{MONTHLY_REVIEW_PCT:g}% - investigate before billing")
    elif any(abs(c) > CLOSE_PASS_PCT for c in hard_checks):
        status = STATUS_REVIEW
        notes.append("counter sources differ by "
                     + ", ".join(f"{c:+.3f}%" for c in hard_checks)
                     + f" (auto-close needs {CLOSE_PASS_PCT:g}%) - late uploads or lost "
                     "energy; confirm the month on the vendor portal")
    elif billing <= 0:
        status = STATUS_REVIEW
        notes.append("the month bills 0 kWh - confirm the plant really produced nothing")
    elif basis == BASIS_INTERVAL:
        status = STATUS_REVIEW
        notes.append("billing fell back to the INTERVAL sum - no vendor "
                     "counter available; verify manually")
    elif not hard_checks and basis == BASIS_DAILY_SUM:
        status = STATUS_REVIEW
        notes.append("single counter source (Σ daily) - no independent "
                     "cross-check possible")
    elif not hard_checks and c3 is None:
        # v341: inverter counters alone, or the lifetime delta alone - one
        # source is never enough to bill without a person
        status = STATUS_REVIEW
        notes.append(f"single source ({basis}) - no independent cross-check possible")
    else:
        status = STATUS_PASS

    if daily_days < days_in_month:
        notes.append(f"vendor daily snapshots cover {daily_days}/"
                     f"{days_in_month} days")
        if status == STATUS_PASS and basis == BASIS_DAILY_SUM:
            status = STATUS_REVIEW
    if c3 is not None:
        if abs(c3) > CLOSE_PASS_PCT and status == STATUS_PASS:
            # v341: billed on the Σ of the daily references, which must match
            # the lifetime register. BELOW it: energy the month is not billing
            # (black-swan S28: vendor down and one inverter unread the same
            # day). ABOVE it: a vendor daily glitch raised a reference (fuzz:
            # a x3 day billed 4,288 kWh the inverters never counted).
            status = STATUS_REVIEW
            notes.append(f"Σ daily references {c3:+.3f}% against the lifetime register "
                         f"(auto-close needs {CLOSE_PASS_PCT:g}%) - "
                         + ("days without full inverter data" if c3 < 0
                            else "a vendor day above what the inverters counted"))
        if abs(c3) > MONTHLY_REVIEW_PCT:
            notes.append(f"CHECK3 Σ inverter-counter references vs lifetime "
                         f"delta {c3:+.2f}% - "
                         + ("days without inverter data? verify before billing"
                            if c3 < 0 else "vendor upload gaps; counters kept"))
            if status == STATUS_PASS and c3 < 0:
                status = STATUS_REVIEW
        else:
            notes.append(f"CHECK3 Σ inverter-counter references vs lifetime "
                         f"delta {c3:+.2f}%")
    # v242 (Mirek's QA): a PASS that rests on the vendor alone (no
    # lifetime register to cross-check, no full month of inverter-counter
    # references) says so - the customer can verify it only on the
    # vendor portal. Informational; the status is Tomasz's call.
    if (status == STATUS_PASS and ld is None
            and basis in (BASIS_MONTHLY, BASIS_DAILY_SUM)):
        notes.append("vendor-only cross-check (Σ daily vs monthly from the same "
                     "portal; no lifetime register, no full month of inverter "
                     "counters)")
    if c1 is not None:
        if low_completeness:
            notes.append(f"CHECK1 interval vs Σdaily {c1:+.2f}% "
                         f"(completeness {completeness_pct:.1f}% - "
                         "undercount expected; our 5-min sampling, not the "
                         "billing counters)")
        elif abs(c1) > MONTHLY_REVIEW_PCT:
            notes.append(f"CHECK1 interval vs Σdaily {c1:+.2f}% - telemetry "
                         "pipeline losing data despite good completeness")
            # v341: our 5-min telemetry is analytics; when the lifetime
            # register already confirms the billed month, it cannot hold
            # an invoice (black-swan S06/S07: one inverter unread for days)
            if status == STATUS_PASS and ld is None:
                status = STATUS_REVIEW
        else:
            notes.append(f"CHECK1 interval vs Σdaily {c1:+.2f}%")

    if daily_table_sum_kwh is not None and billing is not None:
        gap = daily_table_sum_kwh - billing
        short_days = (daily_table_days is not None and daily_table_days < days_in_month)
        if short_days:
            notes.append(f"daily table covers {daily_table_days}/{days_in_month} days")
        if abs(gap) > DAILY_TABLE_TOL_KWH:
            notes.append(f"daily table adds up to {daily_table_sum_kwh:,.1f} kWh, the month bills "
                         f"{billing:,.1f} ({gap:+,.1f}) - align the days before invoicing")
        if status == STATUS_PASS and (short_days or abs(gap) > DAILY_TABLE_TOL_KWH):
            status = STATUS_REVIEW

    return MonthlyClose(interval_sum_kwh, vendor_daily_sum_kwh,
                        vendor_monthly_kwh, ld, completeness_pct,
                        c1, c2, c4, billing, basis, status,
                        "; ".join(notes))


def effective_completeness(tick_pct: Optional[float],
                           reporting: Optional[int],
                           configured: Optional[int]) -> Optional[float]:
    """Tick completeness scaled by the share of CONFIGURED inverters
    that actually reported that day.

    The GTO2 lesson, round two (2026-08-27): with Inverter 2's
    monitoring comms dead, tick completeness read 100% while the
    interval sum was guaranteed ~25% under the vendor counter - recon
    FAILed every single day for a cause that was already known, alerted
    and tracked. Scaling by reporting/configured turns that into an
    honest sub-95% REVIEW ("undercount expected") without hiding
    anything: the silent inverter still has its own alert.
    Pure; None in -> None out; factor clamped to [0, 1].
    """
    if tick_pct is None:
        return None
    if not configured or configured <= 0 or reporting is None:
        return round(tick_pct, 2)
    factor = max(0.0, min(1.0, float(reporting) / float(configured)))
    return round(tick_pct * factor, 2)


# ---------------------------------------------------------------------------
# v305: lost connection only - the lifetime counter proves the production
# ---------------------------------------------------------------------------
CATCHUP_MIN_KWH = 5.0
CATCHUP_MIN_PCT = 1.0


def with_lifetime_catchup(r: DailyRecon, catchup_kwh: Optional[float]) -> DailyRecon:
    """Tomasz, 2026-10-04: "make sure we have good reconciliation specially
    when inverters went offline (lost connection only)". When the logger
    loses its connection the DAY counters freeze while the inverter keeps
    producing; the LIFETIME counter's next-night step proves the energy
    (loss_daily.catchup_kwh, argia.analytics.losses). Such a day is not a
    PASS on two frozen counters: it is REVIEW with the proven kWh in the
    note. The reference (and so the billable self-heal) is NOT changed:
    billing is settled on the vendor portal's MONTH counter (Tomasz,
    2026-10-04), and loss_daily caps the catch-up to it (losses.cap_to_month),
    so this only fires for energy the month counter really holds. Pure."""
    if catchup_kwh is None or r.reference_kwh is None or r.status == STATUS_NO_DATA:
        return r
    if catchup_kwh < max(CATCHUP_MIN_KWH, abs(r.reference_kwh) * CATCHUP_MIN_PCT / 100.0):
        return r
    note = (r.note + "; " if r.note else "") + (
        f"lost connection: the lifetime counter proves +{catchup_kwh:.1f} kWh not in the day counters"
        f" (the inverters kept producing; {r.reference_kwh + catchup_kwh:.1f} kWh in total)"
        " - the month is settled on the vendor portal's month counter")
    status = STATUS_REVIEW if r.status == STATUS_PASS else r.status
    from dataclasses import replace
    return replace(r, status=status, note=note)


# ---------------------------------------------------------------------------
# v341: month to date, every night - the three ledgers must agree
# ---------------------------------------------------------------------------
MTD_OK = "OK"


def mtd_check(table_kwh: Optional[float], table_days: int, days_elapsed: int,
              vendor_kwh: Optional[float], lifetime_kwh: Optional[float]) -> tuple[str, str]:
    """Tomasz 2026-11-02: "I cannot manually find issues between inverters
    and our data specially that we are using reconciliation every day".
    Each night, for the month so far: our daily table, the vendor portal
    (month counter, else Σ of its dailies) and the lifetime register must
    tell the same story, within the auto-close band. Whatever does not is
    REVIEW now - not on the 1st. Pure."""
    notes: List[str] = []
    if table_days < days_elapsed:
        notes.append(f"daily table has {table_days}/{days_elapsed} days")

    def off(a, b):
        if a is None or b is None:
            return None
        gap = a - b
        band = max(DAILY_TABLE_TOL_KWH, abs(b) * CLOSE_PASS_PCT / 100.0)
        return gap if abs(gap) > band else 0.0
    t_l, v_l, t_v = off(table_kwh, lifetime_kwh), off(vendor_kwh, lifetime_kwh), off(table_kwh, vendor_kwh)
    if lifetime_kwh is not None:
        if t_l:
            notes.append(f"daily table {t_l:+,.1f} kWh against the lifetime register")
        if v_l:
            notes.append(f"vendor portal {v_l:+,.1f} kWh against the lifetime register")
    elif t_v:
        notes.append(f"daily table {t_v:+,.1f} kWh against the vendor portal (no lifetime register)")
    if table_kwh is None:
        notes.append("no daily table")
    return (STATUS_REVIEW if notes else MTD_OK), "; ".join(notes)

