#!/usr/bin/env python3
"""ARGIA reporting site generator - reads PostgreSQL argia_mont, writes static pages.

Pages (served on portal.argia.com.mx since v214; report_gen is a library there):
  /index.html            landing: fleet + sustainability overview, links (EN/ES, print-PDF)
  /financial/index.html  PPA + LaaS financial report (interactive range, EN/ES, print-PDF)
  /<key>/index.html      per-plant performance, all 10 plants, lowercase key (EN/ES, print-PDF)
  /capex/index.html      CAPEX overview (EN/ES, print-PDF)

Run on pio06:  python3 report_gen.py [outroot]
"""
import subprocess
import datetime as dt
import html
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from argia_logo import LOGO_ALT, LOGO_URI  # official wordmark, transparent PNG data URI
from plain_text import plain               # v262: no em dash leaves a page
from argia_client_logos import CLIENT_LOGOS  # plant_key -> (display name, grayscale data URI)
sys.path.insert(0, '/root/argia_v2/v2')
try:
    from argia.alerts import naming as _naming      # v230: label + serial, one format everywhere
except Exception:  # noqa: BLE001
    class _naming:  # type: ignore
        @staticmethod
        def inverter_html(label, sn):
            return html.escape(label or sn or '')

OUTROOT = sys.argv[1] if len(sys.argv) > 1 else '/www/hosting/portal.argia.com.mx/www'   # v214: the portal root
DB = 'argia_mont'
PPA = ['GTO1', 'MEX1', 'MEX2', 'NL1', 'SLP1', 'SLP2']
CAPEX = ['GTO2', 'QRO1', 'NL2', 'MEX3', 'TAM1', 'GTO3', 'SLP3']
LAAS = ['LGTO1', 'LOAX1']
FX_FALLBACK = 17.98  # only for a database without any USD loan month (v426: the rates come from Banxico, fx_sync)


def q(sql):
    r = subprocess.run(['runuser', '-u', 'postgres', '--', 'psql', '-d', DB,
                        '-t', '-A', '-F', '\t', '-c', sql], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-800:])
    return [ln.split('\t') for ln in r.stdout.strip().splitlines() if ln.strip()]


def f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def dim(y, m):
    return (dt.date(y + (m == 12), (m % 12) + 1, 1) - dt.date(y, m, 1)).days


# ================= data =================
asof = q("SELECT max(prod_date) FROM daily_production;")[0][0]
first = q("SELECT min(prod_date) FROM daily_production;")[0][0]
gen_at = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')

try:
    q("ALTER TABLE plant ADD COLUMN IF NOT EXISTS sla_target numeric(5,4);")
except RuntimeError:        # v279: a read-only session (demo_gen) - the column exists since it was added
    pass
plants = {r[0]: {'customer': r[1], 'brand': r[2], 'kwp': f(r[3]), 'portfolio': r[4],
                 'tariff': f(r[5]), 'om': f(r[6]), 'prb': f(r[7]), 'inv': f(r[8]),
                 'sla': f(r[9]) if len(r) > 9 else 0.0}
          for r in q("SELECT plant_key, customer, brand, kwp_dc, portfolio, "
                     "coalesce(tariff_mxn_per_kwh,0), coalesce(om_cost_monthly_mxn,0), "
                     "coalesce(pr_baseline,0), coalesce(investment_mxn,0), "
                     "coalesce(sla_target,0) FROM plant;")}
# v328: a plant listed here but not (yet) in the plant table is left out,
# never a KeyError that stops every page (code ships before the plant row)
PPA[:] = [k for k in PPA if k in plants]
CAPEX[:] = [k for k in CAPEX if k in plants]

# v288: demo.argia.com.mx (demo_gen / demo_annexes set ARGIA_INSTANCE=demo)
# reads the demo views, where every plant is PPA: the fleet lists follow the
# data there, so every plant earns revenue on every page, and the LaaS
# lighting contracts (not plants) stay out of the demo. Production keeps the
# literal lists above.
if os.environ.get('ARGIA_INSTANCE') == 'demo':
    PPA[:] = sorted(k for k, v in plants.items() if v['portfolio'] == 'PPA')
    CAPEX[:] = [k for k in CAPEX if k in plants and plants[k]['portfolio'] != 'PPA']
    LAAS[:] = []

SLA_TARGET = 0.98   # fallback when no per-contract SLA is configured in /setup/

loans = {}
for r in q("SELECT loan_id, plant_key, project_name, total_installments, first_month, last_month FROM loan;"):
    loans.setdefault(r[1], []).append(
        {'id': r[0], 'name': r[2], 'total': int(f(r[3])), 'first': r[4], 'last': r[5]})

daily = {}   # (key, 'YYYY-MM-DD') -> kwh
for r in q("SELECT plant_key, prod_date, coalesce(energy_kwh,0) FROM daily_production;"):
    daily[(r[0], r[1])] = f(r[2])

monthly_kwh = {}  # (key,'YYYY-MM') -> kwh
for (k, d), v in daily.items():
    monthly_kwh[(k, d[:7])] = monthly_kwh.get((k, d[:7]), 0) + v

contract = {}  # (key,'YYYY-MM') -> {kwh, tariff, fee_ccy}
for r in q("SELECT plant_key, year, month, coalesce(contract_kwh,0), coalesce(tariff_mxn,0), "
           "coalesce(fixed_income_ccy,0) FROM contract_monthly;"):
    contract[(r[0], f'{int(f(r[1])):04d}-{int(f(r[2])):02d}')] = {
        'kwh': f(r[3]), 'tariff': f(r[4]), 'fee': f(r[5])}

debt_m = {}   # (asset,'YYYY-MM') -> payment_mxn ; xr_m: 'YYYY-MM' -> xr
xr_m = {}
for r in q("SELECT l.plant_key, to_char(s.ref_month,'YYYY-MM'), sum(s.payment_mxn), max(s.xr) "
           "FROM loan_schedule s JOIN loan l ON l.loan_id=s.loan_id GROUP BY 1,2;"):
    debt_m[(r[0], r[1])] = f(r[2])
    if len(r) > 3 and f(r[3]):        # max(xr) can be NULL -> psql drops the trailing field
        xr_m[r[1]] = f(r[3])
_r = q("SELECT max(rate_date) FROM fx_rate WHERE pair='USD/MXN' AND source='banxico';")
fx_day = _r[0][0] if _r and _r[0] and _r[0][0] else ' - '    # v426: the last FIX the page knows
if xr_m:                              # v426: a fee month beyond the last loan month takes the latest rate
    FX_FALLBACK = xr_m[max(xr_m)]

_r = q("SELECT round(100.0*coalesce(sum(s.payment_mxn) FILTER (WHERE l.currency='USD'),0)"
       "/nullif(sum(s.payment_mxn),0),1) FROM loan_schedule s JOIN loan l ON l.loan_id=s.loan_id;")
usd_share = f(_r[0][0]) if _r and _r[0] else 0.0   # % of portfolio debt service that is USD

avail_d = {}   # (key, 'YYYY-MM-DD') -> availability 0..1 (v2 days only)
cov_d = {}     # v310: (key, 'YYYY-MM-DD') -> known share of the day (avail_coverage)
for r in q("SELECT plant_key, prod_date, availability, avail_coverage FROM daily_production "
           "WHERE availability IS NOT NULL;"):
    if len(r) > 2:
        avail_d[(r[0], r[1])] = f(r[2])
        if len(r) > 3 and f(r[3]) is not None:
            cov_d[(r[0], r[1])] = f(r[3])

# Weather-expected energy, self-calibrated (management + solar-director
# round, 2026-09-02). The stored expected_kwh uses each plant's config
# factor, which live data shows understates good plants by 9-14% - so
# the page derives its own factor: kwp x irradiance x max(config factor,
# trailing-90d median PR on full-coverage days). The max() matters: a
# sick plant (e.g. GTO2 at ~46% PR) must NOT have its expectation
# dragged down to its illness - config stays the floor.
irr_d = {}     # (key, 'YYYY-MM-DD') -> irradiance kWh/m2
for r in q("SELECT plant_key, prod_date, irradiance_kwh_m2"
           " FROM daily_production WHERE irradiance_kwh_m2 IS NOT NULL"
           " AND irradiance_kwh_m2 > 0;"):
    if len(r) > 2:
        irr_d[(r[0], r[1])] = f(r[2])

_cfgf = {r[0]: f(r[1]) for r in q(
    "SELECT plant_key, percentile_cont(0.5) WITHIN GROUP (ORDER BY"
    " expected_kwh / nullif(irradiance_kwh_m2,0)) FROM daily_production"
    " WHERE expected_kwh > 0 AND irradiance_kwh_m2 > 0"
    " GROUP BY plant_key;")}          # config factor x kwp, per plant
# v241: the median needs a SAMPLE - Ryder had exactly one full day, a
# snapshot-undercounted sun gave it PR 0.996, and one day is not a
# calibration (the expected line would have run 33% high). Under
# MIN_CAL_DAYS the config factor stands alone.
MIN_CAL_DAYS = 10
MIN_PR_DAYS = 7      # a 30-day PR tile from fewer days than this is not a 30-day PR
PR_MAX = 1.05        # v242: above this a day's PR is an input error (sun undercounted), never averaged
# v281 (Tomasz, 2026-10-01: the Financial tab always opened on 1 July): the
# default window is the month to date of the data edge - the 1st of the month
# that holds the last measured day, through that day. A day is measured at
# 06:00 MX the next morning, so on the 1st (before that run) the page shows
# the whole month just ended instead of an empty day of zeros.
def month_start(day) -> str:
    """'YYYY-MM-01' of the month holding ``day`` (date or ISO string). Pure."""
    return str(day)[:8] + '01'


FIN_D0 = month_start(asof)
_medpr_raw = {r[0]: (f(r[1]), int(f(r[2]))) for r in q(
    f"SELECT plant_key, percentile_cont(0.5) WITHIN GROUP (ORDER BY pr), count(*)"
    f" FROM daily_production WHERE pr IS NOT NULL AND data_class = 'full'"
    f" AND prod_date > date '{asof}' - 90 GROUP BY plant_key;")}


def per_irr_factor(cfg_factor, med_pr, n_full_days, kwp, min_days=MIN_CAL_DAYS):
    """kWh per kWh/m2 for the weather-expected line: the config factor,
    lifted to the plant's own trailing median PR only when that median
    rests on at least ``min_days`` full days. Pure."""
    cfg = cfg_factor or 0.0
    if med_pr and n_full_days >= min_days:
        return max(cfg, med_pr * (kwp or 0.0))
    return cfg


_medpr = {k: v[0] for k, v in _medpr_raw.items()}
exp_d = {}     # (key, 'YYYY-MM-DD') -> weather-expected kWh (calibrated)
for (k, d), irr in irr_d.items():
    kwp = plants.get(k, {}).get('kwp') or 0
    mp, nfull = _medpr_raw.get(k) or (0.0, 0)
    per_irr = per_irr_factor(_cfgf.get(k), mp, nfull, kwp)   # kWh per kWh/m2
    if per_irr > 0:
        exp_d[(k, d)] = round(per_irr * irr, 1)

dq_d = {}      # (key, 'YYYY-MM-DD') -> 1 if data_class='full' else 0 (v2 days only)
for r in q("SELECT plant_key, prod_date, data_class FROM daily_production "
           "WHERE data_class IS NOT NULL AND data_class <> '';"):
    if len(r) > 2:
        dq_d[(r[0], r[1])] = 1 if r[2].strip() == 'full' else 0

# v396 (Arturo's R2): a day whose weather station covered under 90 % of the daylight steps
# gives no PR (station_check_daily, refreshed by kpi_eod) - it would be judged against a
# sun that was not measured
_ST_OK = ''
if q("SELECT count(*) FROM information_schema.tables WHERE table_name = 'station_check_daily';")[0][0] not in ('0', ''):
    _ST_OK = (" AND NOT EXISTS (SELECT 1 FROM station_check_daily s WHERE s.plant_key = daily_production.plant_key"
              " AND s.prod_date = daily_production.prod_date AND s.coverage < 0.9)")
pr30 = {r[0]: f(r[1]) for r in q(
    f"SELECT plant_key, avg(pr) FROM daily_production WHERE source='v2' AND pr IS NOT NULL AND pr <= {PR_MAX} "
    f"AND prod_date > date '{asof}' - 30{_ST_OK} GROUP BY plant_key HAVING count(*) >= {MIN_PR_DAYS};")}
prstc30 = {r[0]: f(r[1]) for r in q(
    f"SELECT plant_key, avg(pr_stc) FROM daily_production WHERE source='v2'"
    f" AND pr_stc IS NOT NULL AND pr_stc <= {PR_MAX} AND prod_date > date '{asof}' - 30{_ST_OK}"
    f" GROUP BY plant_key HAVING count(*) >= {MIN_PR_DAYS};")}   # temperature-normalized PR (25 degC cell)
# v397 (Arturo's R11): soiling measured between clean events (rain from the satellite job's
# Open-Meteo call - weather_daily -, logged cleanings - maintenance_event 'cleaning')
soil_rows, soil_rain, soil_clean = {}, {}, {}
for r in q("SELECT plant_key, prod_date::text, pr_stc, irradiance_kwh_m2, availability, coalesce(irradiance_source,'')"
           f" FROM daily_production WHERE prod_date > date '{asof}' - 75 AND prod_date <= date '{asof}';"):
    if len(r) >= 6:
        soil_rows.setdefault(r[0], {})[r[1]] = [f(r[2]) if r[2] else None, f(r[3]) if r[3] else None,
                                                 f(r[4]) if r[4] else None, r[5], False]
if q("SELECT count(*) FROM information_schema.tables WHERE table_name = 'weather_daily';")[0][0] not in ('0', ''):
    for r in q(f"SELECT plant_key, day::text, rain_mm FROM weather_daily WHERE day > date '{asof}' - 75;"):
        if len(r) >= 3 and r[2]:
            soil_rain.setdefault(r[0], {})[r[1]] = f(r[2])
for r in q("SELECT plant_key, (start_ts AT TIME ZONE 'America/Mexico_City')::date::text FROM maintenance_event"
           f" WHERE category = 'cleaning' AND start_ts > date '{asof}' - 75;"):
    if len(r) >= 2:
        soil_clean.setdefault(r[0], {})[r[1]] = 'cleaning'
station_d = {}   # v396 (R10): key -> [(day, status, reasons, coverage, shared_with)] last 30 days
if _ST_OK:
    for r in q("SELECT plant_key, prod_date::text, status, coalesce(reasons,''), coverage, coalesce(shared_with,'')"
               f" FROM station_check_daily WHERE prod_date > date '{asof}' - 30 ORDER BY 1, 2;"):
        if len(r) >= 6:
            station_d.setdefault(r[0], []).append((r[1], r[2], r[3], f(r[4]), r[5]))
    for r in q(f"SELECT plant_key, prod_date::text FROM station_check_daily WHERE coverage < 0.9"
               f" AND prod_date > date '{asof}' - 75;"):
        if len(r) >= 2 and r[1] in soil_rows.get(r[0], {}):
            soil_rows[r[0]][r[1]][4] = True          # the station did not see that day: not a soiling sample
last_seen = {r[0]: r[1] for r in q(
    "SELECT plant_key, max(prod_date) FROM daily_production GROUP BY plant_key;")}

# ---- per-inverter rolling 30d (management ask 2026-09-02: the solar
# director analyses inverter by inverter; the raw material was always
# in telemetry, this aggregates it) ----
inv_meta = {}   # (key, sn) -> (label, rated_kw)
for r in q("SELECT plant_key, inverter_sn, coalesce(inverter_label,''),"
           " coalesce(rated_kw,0) FROM inverter WHERE active;"):
    if len(r) > 3:
        inv_meta[(r[0], r[1])] = (r[2], f(r[3]))

_inv_rows = q(
    "SELECT plant_key, inverter_sn,"
    " (ts_utc AT TIME ZONE 'America/Mexico_City')::date,"
    " max(etoday_kwh), count(*) FILTER (WHERE status = 1), count(*)"
    " FROM telemetry"
    f" WHERE ts_utc > (DATE '{asof}' - 29)::timestamp"
    " AT TIME ZONE 'America/Mexico_City'"
    " GROUP BY 1, 2, 3;")


def _inverter_30d(rows):
    """{plant: {sn: {kwh, on, slots}}} plus per-plant-day slot maxima.
    An inverter that vanished for a day is judged against the busiest
    peer that day - silence counts against availability, exactly as in
    the plant-level metric. Pure aggregation, testable."""
    per = {}
    day_slots = {}
    for r in rows:
        if len(r) < 6:
            continue
        k, sn, d = r[0], r[1], r[2]
        kwh, on, slots = f(r[3]), int(f(r[4])), int(f(r[5]))
        per.setdefault(k, {}).setdefault(sn, {'kwh': 0.0, 'on': 0,
                                              'days': {}, 'daily': {}})
        per[k][sn]['kwh'] += kwh
        per[k][sn]['on'] += on
        per[k][sn]['days'][d] = slots
        per[k][sn]['daily'][d] = round(per[k][sn]['daily'].get(d, 0.0) + kwh, 1)   # v231: the chart's series
        day_slots[(k, d)] = max(day_slots.get((k, d), 0), slots)
    out = {}
    for k, sns in per.items():
        plant_total_slots = sum(v for (kk, _), v in day_slots.items()
                                if kk == k)
        out[k] = {}
        for sn, a in sns.items():
            out[k][sn] = {'kwh': round(a['kwh'], 1), 'on': a['on'],
                          'plant_slots': plant_total_slots, 'daily': a['daily']}
    return out


inv30 = _inverter_30d(_inv_rows)

# v392 (Arturo's methodology R1): the inverter availability column comes from
# the plant availability's own evidence rule (argia/kpi/availability.py) -
# availability_recompute stores each inverter's judged daylight steps per day.
# Online at 0 W while the peers produce is DOWN; a step nobody knows is left out
# (coverage). Before the first nightly run the column shows " - ", never 100 %.
from argia.report import methodology as MC   # noqa: E402
from argia.report import fleet_months as FM   # noqa: E402  (v406)
inv_avail_rows = {}   # key -> [(sn, up, down, unknown)]
try:
    # v393 (R2): fresh_steps = steps with a real reading (a repeated vendor value is not one)
    for r in q("SELECT plant_key, inverter_sn, sum(up_steps), sum(down_steps), sum(unknown_steps),"
               " sum(coalesce(fresh_steps, up_steps + down_steps)) FROM inverter_availability_daily"
               f" WHERE prod_date > DATE '{asof}' - 30 AND prod_date <= DATE '{asof}' GROUP BY 1, 2;"):
        if len(r) >= 6:
            inv_avail_rows.setdefault(r[0], []).append((r[1], int(f(r[2]) or 0), int(f(r[3]) or 0), int(f(r[4]) or 0),
                                                        int(f(r[5]) or 0)))
except RuntimeError:
    inv_avail_rows = {}

# v392 (R4): DC kWp per inverter from the string register (Annex A, server-only
# /opt/argia/epi) - the specific yield divides by DC when a plant has it for
# every inverter, else by rated AC kW for all of them.
inv_dc = {}
try:
    from argia.epi import config as _EPC   # noqa: E402
    _EPI_CFG = _EPC.load(_EPC.EPI_DIR, _EPC.LAYOUT_DIR)
    inv_dc = MC.dc_kwp_by_serial(_EPI_CFG)
except Exception:   # noqa: BLE001 - no register on this host: AC basis, said in the column
    inv_dc, _EPI_CFG = {}, {}

# v395 (Arturo's R6/R9): the EPI-600 headline from the EPI engine's day tallies (closed days,
# cached by the monitoring run in /var/lib/argia/epi) and the days with known events
# (logged maintenance, or plant availability below 98 %) - month to date, last 7 days,
# last day, and the month without the event days.
epi_days = {}     # key -> {iso day: tallies or None (not computed yet)}
maint_days = {}   # key -> [(first day, last day, category)]
try:
    from argia.epi import live as _EPL   # noqa: E402
    _d_hi = dt.date.fromisoformat(asof)
    _d_lo = min(_d_hi.replace(day=1), _d_hi - dt.timedelta(days=6))
    for _k in _EPI_CFG:
        _fp = _EPL.fingerprint(_EPC.EPI_DIR, _EPC.LAYOUT_DIR, _k)
        _dd, epi_days[_k] = _d_lo, {}
        while _dd <= _d_hi:
            _p = _EPL.read_cached(_EPL.CACHE_DIR, _k, _dd, _fp)
            epi_days[_k][_dd.isoformat()] = _p['tallies'] if _p else None
            _dd += dt.timedelta(days=1)
    for r in q("SELECT plant_key, (start_ts AT TIME ZONE 'America/Mexico_City')::date::text,"
               " coalesce((end_ts AT TIME ZONE 'America/Mexico_City')::date, CURRENT_DATE)::text, category"
               f" FROM maintenance_event WHERE coalesce(end_ts, now()) >= DATE '{asof}' - 40;"):
        if len(r) >= 4:
            maint_days.setdefault(r[0], []).append((r[1], r[2], r[3]))
except Exception:   # noqa: BLE001 - no EPI cache on this host: no EPI tile
    epi_days = {}

# v394 (R4): the day each inverter's set of live string inputs last changed (string repaired
# or lost), from the noon medians kpi_eod keeps in string_noon_daily - the index is then shown
# since that day, against the peers over the same days.
inv_change = {}
try:
    from argia.analytics import register_check as _RC   # noqa: E402
    inv_change = _RC.changes_by_inverter(
        (r[0], r[1], r[2], r[3], int(r[4]), f(r[5])) for r in q(
            "SELECT plant_key, inverter_sn, prod_date::text, arr, idx, median_a FROM string_noon_daily"
            f" WHERE arr = 'str' AND prod_date > DATE '{asof}' - 35 AND prod_date <= DATE '{asof}';") if len(r) >= 6)
    _reg_plants = {pk for pk, _sn in inv_dc}          # scope: plants with a string register (PPA)
    inv_change = {k_: d_ for k_, d_ in inv_change.items() if k_[0] in _reg_plants}
except Exception:   # noqa: BLE001 - no table yet: the plain 30-day index
    inv_change = {}

# v216: thermal health, rolling 30 days (thermal_daily, the nightly
# scripts/thermal_daily.py) - hours hot, events, peer deviation,
# suspected derating and its lost kWh per inverter; empty before the
# first run (the table may not exist yet).
thermal30 = {}   # key -> {sn: dict}
try:
    for r in q("SELECT plant_key, inverter_sn, sum(minutes_over_65), sum(events), max(peak_c),"
               " max(dt_peer_peak_c), sum(derating_minutes), sum(lost_kwh), count(*),"
               " count(*) FILTER (WHERE cooling_health = 'POOR'), sum(coalesce(vendor_derating_minutes, 0))"
               " FROM thermal_daily WHERE prod_date > CURRENT_DATE - 31 GROUP BY 1, 2 ORDER BY 1, 2;"):
        if len(r) >= 11:
            thermal30.setdefault(r[0], {})[r[1]] = {
                'min65': int(f(r[2]) or 0), 'events': int(f(r[3]) or 0), 'peak': f(r[4]),
                'dt_peer': f(r[5]), 'derating_min': int(f(r[6]) or 0), 'lost': f(r[7]) or 0.0,
                'days': int(f(r[8]) or 0), 'poor_days': int(f(r[9]) or 0), 'vendor_min': int(f(r[10]) or 0)}
except RuntimeError:
    thermal30 = {}


def thermal_card(k):
    """Rolling-30d thermal health per inverter, valued at the plant's
    tariff (PPA) - the O&M case for cooling, in kWh and MXN."""
    stats = thermal30.get(k) or {}
    if not stats:
        return ''
    tariff = tariff_for(k, asof[:7]) if plants.get(k, {}).get('portfolio') == 'PPA' else 0.0
    rows, t_lost, t_min65, t_der, t_vendor = [], 0.0, 0, 0, 0
    for sn in sorted(stats, key=lambda s: -(stats[s]['lost'] or 0)):
        a = stats[sn]
        label, _rated = inv_meta.get((k, sn)) or (sn, 0)
        vendor_min = a.get('vendor_min', 0)
        # v392 (Arturo's methodology R8): no cooling grade until the grading is
        # validated against raw temperatures - the evidence columns stay
        t_lost += a['lost']; t_min65 += a['min65']; t_der += a['derating_min']; t_vendor += vendor_min
        rows.append(f'<tr><td>{_naming.inverter_html(label, sn)}</td>'
                    f'<td class="num">{a["peak"]:,.1f}</td>'
                    f'<td class="num">{a["min65"] / 60:,.1f}</td>'
                    f'<td class="num">{a["events"]}</td>'
                    f'<td class="num">{" - " if a["dt_peer"] is None else "%+.1f" % a["dt_peer"]}</td>'
                    f'<td class="num">{a["derating_min"] / 60:,.1f}</td>'
                    f'<td class="num">{a["lost"]:,.1f}</td>'
                    f'<td class="num">{(a["lost"] * tariff):,.0f}</td>'
                    f'<td class="num">{("%.1f" % (vendor_min / 60)) if vendor_min else " - "}</td></tr>')
    rows.append(f'<tr class="total"><td><b>TOTAL</b></td><td class="num"></td><td class="num"><b>{t_min65 / 60:,.1f}</b></td>'
                f'<td class="num"></td><td class="num"></td><td class="num"><b>{t_der / 60:,.1f}</b></td>'
                f'<td class="num"><b>{t_lost:,.1f}</b></td><td class="num"><b>{(t_lost * tariff):,.0f}</b></td>'
                f'<td class="num"><b>{("%.1f" % (t_vendor / 60)) if t_vendor else " - "}</b></td></tr>')
    tip = ti("Rolling 30 days from the nightly thermal evaluation of the 5-minute telemetry. Peak = highest internal inverter temperature in the window. h ≥65 °C = hours at or above the ARGIA 'high' band. Events = separate hot episodes. ΔT peers = the unit's worst 5-minute deviation from the median of the plant's other inverters, counted only while the unit and those peers all run at 20% of rated or more (similar load) - the strongest sign of a cooling problem (dirty heat sink, fan, clearance). No cooling grade is shown until the grading is validated against raw temperatures. Derating h = hours ≥65 °C in which the unit, ≥5 °C hotter than its cooler peers, produced ≥3% less per rated kW than they did; Lost kWh = that shortfall summed (corrected for each unit's usual standing, so a smaller DC field is not counted as loss); MXN = lost kWh × the month's PPA tariff (0 for CAPEX). Vendor h = hours the inverter ITSELF reported a temperature derating mode (Growatt DeratingMode Tinv/Tboost) - the device's own confirmation, independent of the peer comparison; Huawei and SolarEdge publish no such register. Bands are ARGIA operational thresholds, not manufacturer warranty limits: manuals require ventilation and derate on heat but do not quantify it - this table does, from ARGIA's own data.",
             "30 días móviles de la evaluación térmica nocturna de la telemetría de 5 minutos. Pico = temperatura interna máxima en la ventana. h ≥65 °C = horas en o sobre la banda 'alta' de ARGIA. Eventos = episodios calientes separados. ΔT pares = la peor desviación de 5 minutos de la unidad respecto a la mediana de los demás inversores, contada solo mientras la unidad y esos pares operan al 20% de su potencia nominal o más (carga similar) - la señal más fuerte de un problema de enfriamiento. No se muestra calificación de enfriamiento hasta validarla contra las temperaturas crudas. Derrateo h = horas ≥65 °C en que la unidad, ≥5 °C más caliente que sus pares fríos, produjo ≥3% menos por kW nominal; kWh perdidos = esa diferencia sumada (corregida por la posición habitual de cada unidad); MXN = kWh perdidos × tarifa PPA del mes (0 en CAPEX). Fabricante h = horas en que el propio inversor reportó un modo de derrateo por temperatura (Growatt DeratingMode Tinv/Tboost) - la confirmación del equipo, independiente de la comparación con pares; Huawei y SolarEdge no publican ese registro. Las bandas son umbrales operativos de ARGIA, no límites de garantía.")
    return (f'<div class="card"><h2 style="display:flex;align-items:center">{t("Thermal health - last 30 days","Salud térmica - últimos 30 días")}{tip}</h2>'
            f'<table><tr><th>{t("Inverter","Inversor")}</th><th class="num">{t("Peak °C","Pico °C")}</th>'
            f'<th class="num">h ≥65 °C</th><th class="num">{t("Events","Eventos")}</th>'
            f'<th class="num">ΔT {t("peers","pares")}</th><th class="num">{t("Derating h","Derrateo h")}</th>'
            f'<th class="num">{t("Lost kWh","kWh perdidos")}</th><th class="num">MXN</th>'
            f'<th class="num">{t("Vendor h","Fabricante h")}</th></tr>' + ''.join(rows) + '</table></div>')


def expected_month_kwh(k, ym):
    """Expected production for a month without (complete) actuals.
    PPA: contracted kWh for that month; else same month last year's actual;
    else the average of this year's actual months. Estimate - rendered grey."""
    c = contract.get((k, ym))
    if c and c.get('kwh'):
        return c['kwh']
    prev = f'{int(ym[:4]) - 1}{ym[4:]}'
    if monthly_kwh.get((k, prev)):
        return monthly_kwh[(k, prev)]
    ys = [v for (kk, m), v in monthly_kwh.items() if kk == k and m[:4] == ym[:4]]
    return sum(ys) / len(ys) if ys else 0.0


def year_months_with_flags(keys, drop_silent=True):
    """12 columns for the current year: actuals for the finished months
    (blue), expected for the remaining months (grey). The RUNNING month
    gets flag 2 - actual so far, drawn over its full-month expectation
    (Tomasz 2026-09-02: 'show blue over grey so we can see how the
    actual production fulfills the expectation'). v406: a month whose
    last day is closed is finished, and a plant with no data in the
    month is left out of the expectations (argia.report.fleet_months).
    A plant's own page keeps its own expectation (drop_silent=False).
    Returns (pairs, flags, cur_expected_kwh)."""
    return FM.year_columns(asof, keys, monthly_kwh, expected_month_kwh, drop_silent)[:3]


def no_data_keys(keys):
    """v406: the plants left out of the overview's expectations - no data in the asof month."""
    return FM.no_data_keys(keys, monthly_kwh, asof[:7])


def tariff_for(k, ym):
    c = contract.get((k, ym))
    if c and c['tariff']:
        return c['tariff']
    return plants[k]['tariff']


def asset_name(k):
    if k in plants:
        return plants[k]['customer']
    for pk, ls in loans.items():
        if pk == k and ls:
            return ls[0]['name']
    return k


# ================= financial atoms (daily, per asset) =================
d0 = dt.date.fromisoformat('2024-02-29')
d1 = dt.date.fromisoformat(asof)
# v423 (Tomasz, 23 Dec 2026): "remove the O&M costs as they are added manually without any math
# behind" - the page carries revenue and bank debt service only; DSCR = revenue / debt service.
atoms = []  # [date, asset, actual_rev, expected_rev, debt]
cur = d0
while cur <= d1:
    ds = cur.isoformat()
    ym = ds[:7]
    n = dim(cur.year, cur.month)
    for k in PPA:
        t = tariff_for(k, ym)
        c = contract.get((k, ym), {})
        act = daily.get((k, ds), 0.0) * t
        exp = (c.get('kwh', 0.0) / n) * t
        db = debt_m.get((k, ym), 0.0) / n
        if act or exp or db:
            atoms.append([ds, k, round(act, 2), round(exp, 2), round(db, 2)])
    for k in LAAS:
        c = contract.get((k, ym), {})
        fee_mxn = c.get('fee', 0.0) * xr_m.get(ym, FX_FALLBACK)
        db = debt_m.get((k, ym), 0.0) / n
        if fee_mxn or db:
            atoms.append([ds, k, round(fee_mxn / n, 2), round(fee_mxn / n, 2), round(db, 2)])
    cur += dt.timedelta(days=1)

sched_no = {}   # loan_id -> {'YYYY-MM': installment_no}
for r in q("SELECT loan_id, to_char(ref_month,'YYYY-MM'), installment_no FROM loan_schedule;"):
    sched_no.setdefault(r[0], {})[r[1]] = int(f(r[2]))


def loan_positions(k, ym):
    """v423: 'paid/total' for EVERY loan of the asset active in month ym (a plant can carry two credits:
    Pirelli since Nov 2026, Taigene's expansion), labelled by the loan id's suffix when there are several.
    paid = the bank's installment number of the last month up to ym (a loan taken over mid-life keeps the
    bank numbering: SLP1/Oliva shows 20/84, not 7/84); total = the bank's count (the higher of the loan row
    and the schedule's highest installment number - two installments in one month are one row). Pure on
    the loaded tables."""
    out = []
    for l in loans.get(k, []):
        rows = sched_no.get(l['id'], {})
        if not rows or not (min(rows) <= ym <= max(rows)):
            continue
        paid = max((n for m, n in rows.items() if m <= ym), default=0)
        total = max(int(l['total'] or 0), max(rows.values()))
        out.append((l['first'], l['id'], f"{paid}/{total}"))
    out.sort()
    if len(out) > 1:
        return ' · '.join(f"{i.split('-')[-1]} {p}" for _, i, p in out)
    return out[0][2] if out else ' - '


def _months(a, b):
    y, m = int(a[:4]), int(a[5:7])
    while f'{y:04d}-{m:02d}' <= b:
        yield f'{y:04d}-{m:02d}'
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


# per asset: {'YYYY-MM': position} for every month the page can show; the page picks the
# month of the selected end date (the monthly mail prints a closed month, not today's position)
loanpos = {k: {ym: loan_positions(k, ym) for ym in _months(d0.isoformat()[:7], asof[:7])}
           for k in PPA + LAAS}

assets_meta = {k: {'name': asset_name(k),
                   'type': 'PPA' if k in PPA else 'LaaS',
                   'kwp': plants[k]['kwp'] if k in plants else None,
                   'lp': {m: v for m, v in loanpos.get(k, {}).items() if v != ' - '}}
               for k in PPA + LAAS}

# ================= shared page chrome (matches the ARGIA financial_report style) =================
STYLE = '''
:root{ --bg:#f6f7f8; --surface:#fff; --ink:#202124; --ink2:#5f6368; --muted:#80868b;
 --grid:#eceef0; --axis:#d5d9dd; --border:#e4e7ea; --s1:#2a78d6; --s2:#eb6834;
 --green-bg:#e6f4ea; --green-tx:#137333; --amber-bg:#fdf0dc; --amber-tx:#a05c00;
 --laas-bg:#ecebf6; --laas-tx:#4f4a94; }
body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif;
 background:var(--bg);color:var(--ink);font-size:15px;}
.wrap{max-width:1040px;margin:0 auto;padding:26px 18px 48px;}
.top{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;}
.top h1{font-size:23px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;
 color:#1c2733;margin:0;}
h1.sect{font-size:19px;font-weight:700;margin:28px 0 10px;color:#1c2733;}
.titlerow{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin-top:6px;}
.rng{color:#5f6368;font-size:13.5px;font-variant-numeric:tabular-nums;}
.logo{height:34px;width:auto;margin-top:2px;}
.audit{font-size:12.5px;color:#5f6368;line-height:1.65;}
.audit b{color:#3c4043;}
.sub{color:var(--ink2);font-size:13.5px;margin-top:4px;}
.controls{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:14px 0;}
/* Date-range bar: two tight groups with air between them, and the
   link that leaves the page pushed to the far edge, so the row reads
   as "dates · shortcuts … elsewhere" instead of a wall of buttons. */
.rangebar{gap:18px;}
.rgroup{display:flex;align-items:center;gap:6px;}
.seg .btn{border-radius:0;margin-left:-1px;}
.seg .btn:first-child{border-radius:6px 0 0 6px;margin-left:0;}
.seg .btn:last-child{border-radius:0 6px 6px 0;}
.rangebar .live{margin-left:auto;}
@media (max-width:720px){.rangebar .live{margin-left:0;}}
.btn{background:var(--surface);border:1px solid #dadce0;border-radius:8px;
 padding:6px 13px;font-size:13.5px;color:var(--ink);cursor:pointer;text-decoration:none;}
.btn:hover{border-color:#b9bec4;}
.btn.active{border-color:var(--s1);box-shadow:inset 0 0 0 1px var(--s1);}
.nav{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:16px 0;}
.nav a{display:block;background:var(--surface);border:1px solid var(--border);
 border-radius:10px;padding:14px 16px;text-decoration:none;color:var(--ink);}
.nav a:hover{border-color:#b9bec4;}
.nav a b{display:block;font-size:14.5px;} .nav a span{font-size:13px;color:var(--ink2);}
.clogo{height:20px;width:auto;max-width:110px;object-fit:contain;display:block;
 margin-bottom:8px;filter:grayscale(1);opacity:.8;transition:filter .25s,opacity .25s;}
.pcard:hover .clogo{filter:none;opacity:1;}
.pcard span{display:block;}
.navbig a{display:flex;gap:14px;align-items:center;padding:17px 18px;
 border-left:3px solid var(--s1);}
.navbig svg{width:30px;height:30px;stroke:var(--s1);flex-shrink:0;}
.navbig .nb b{font-size:14.5px;} .navbig .nb{display:block;}
.flinks{display:flex;gap:22px;margin:18px 2px 6px;font-size:12.5px;flex-wrap:wrap;}
.flinks a{color:var(--ink2);text-decoration:none;display:inline-flex;gap:6px;align-items:center;}
.flinks a:hover{color:var(--s1);}
.flinks svg{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.8;}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(218px,1fr));gap:12px;margin:16px 0;}
.tiles.oneline{grid-template-columns:repeat(5,minmax(0,1fr));}
@media(max-width:920px){.tiles.oneline{grid-template-columns:repeat(auto-fit,minmax(170px,1fr));}}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:15px 18px;}
.tile:hover{z-index:70;}
.tlabel{font-size:13px;color:var(--ink2);}
.tval{font-size:23px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums;}
.thero{font-size:27px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums;}
.unit{font-size:13px;font-weight:400;color:var(--ink2);}
.tsub{font-size:12px;color:var(--muted);margin-top:2px;}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;
 padding:16px 18px;margin:14px 0;overflow-x:auto;}
.card h2{font-size:14px;font-weight:600;margin:0 0 6px;}
.note{font-size:12.5px;color:var(--muted);margin:0 0 8px;}
svg{max-width:100%;height:auto;display:block;}
.grid{stroke:var(--grid);stroke-width:1;} .axis{stroke:var(--axis);stroke-width:1;}
.tick{fill:var(--muted);font-size:12px;} .lab{fill:var(--ink2);font-size:12.5px;}
.bar{fill:var(--s1);} .bar:hover{opacity:.85;}
.bar.exp{fill:#c9ced4;}
.line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round;}
.line.s1{stroke:var(--s1);} .line.s2{stroke:var(--s2);} .line.rev{stroke:#1e8e3e;}
.line.wx{stroke:#eab308;stroke-dasharray:5 4;stroke-width:2.5;}
.tile.good{background:#f2faf4;border-color:#bfe3c9;}
.tile.warn{background:#fdf6e7;border-color:#eed7a4;}
.tile.bad{background:#fdefee;border-color:#f0b9b4;}
.tile{position:relative;}
.ti{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;
 border-radius:50%;border:1px solid var(--axis);color:var(--muted);font-size:10px;
 font-weight:600;cursor:help;margin-left:6px;vertical-align:1px;flex:none;}
.tlabel{display:flex;align-items:center;flex-wrap:wrap;}
/* icon pinned right, level with the title's first line, wherever the
   text wraps (Tomasz round 3) */
.tlabel .ti{margin-left:auto;align-self:flex-start;margin-top:1px;}
.card{position:relative;}   /* card-level tooltips anchor to the card, not the page */
.card h2 .ti{margin-left:8px;}
/* tooltips: always dark letters on a bright ground (Tomasz round 4) */
.tipbox{display:none;position:absolute;z-index:80;top:38px;left:10px;right:10px;
 background:#fffdf4;color:#243041;border:1px solid #e7dfc2;border-radius:8px;
 padding:11px 13px;font-size:12.5px;line-height:1.5;font-weight:400;
 box-shadow:0 8px 24px rgba(16,24,40,.18);}
.ti:hover+.tipbox,.ti:focus+.tipbox,.tipbox:hover{display:block;}
.twhy{font-size:12.5px;color:#8a6d00;line-height:1.4;}
.tile.bad .twhy{color:#b3261e;}
/* flip tiles: amber/red tiles turn around on hover and show WHY on the
   back (management ask 2026-09-02). Only tiles carrying a reason
   (.haswhy) flip; green tiles stay put so the info tooltip stays
   reachable. */
.tile.flip{perspective:800px;}
.flipin{position:relative;transform-style:preserve-3d;
 transition:transform .55s cubic-bezier(.4,.1,.2,1) .12s;}
.tile.haswhy:hover .flipin,.tile.haswhy:focus-within .flipin{transform:rotateY(180deg);}
.face{backface-visibility:hidden;-webkit-backface-visibility:hidden;}
.face.front{position:relative;}
.face.back{position:absolute;inset:0;transform:rotateY(180deg);
 overflow:auto;display:flex;flex-direction:column;justify-content:center;gap:3px;}
.bwhy{font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);}
@media print{.face.back{display:none!important;}}
@media print{.ti,.tipbox{display:none!important;}}
.dot{stroke:var(--surface);stroke-width:2;} .dot.s1{fill:var(--s1);} .dot.s2{fill:var(--s2);}
.hit{fill:transparent;}
.legend{display:flex;gap:14px;font-size:13px;color:var(--ink2);margin:0 0 6px;}
.key{display:inline-block;width:14px;height:3px;border-radius:2px;vertical-align:middle;margin-right:6px;}
table{border-collapse:collapse;width:100%;font-size:13.5px;}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--grid);}
th{color:var(--ink2);font-weight:600;font-size:12px;}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;}
.sn{font-family:ui-monospace,Consolas,'Courier New',monospace;font-size:10px;color:#80868b;letter-spacing:.2px;white-space:nowrap;}
.invchart{position:relative;padding:0 8px 0 0;}
.invlegs{margin:6px 0 14px 54px;display:flex;flex-wrap:wrap;gap:6px 18px;}
.invleg{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;cursor:pointer;}
.invleg input{margin:0;accent-color:#05b1a9;}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;flex:none;}
.invtip{position:absolute;z-index:20;background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:8px 10px;font-size:12.5px;line-height:1.55;box-shadow:0 8px 24px rgba(26,29,35,.12);pointer-events:none;white-space:nowrap;}
.invtip .sw{margin-right:6px;vertical-align:middle;}.invtip .muted{color:#80868b;}
.tkpill{display:inline-block;margin-top:3px;padding:1px 7px;border-radius:10px;background:#e6f6f5;color:#0b7d78;font-size:11px;font-weight:600;text-decoration:none;white-space:nowrap;}
.tkpill:hover{background:#cdeeec;}
.badge{display:inline-block;padding:2px 9px;border-radius:11px;font-size:12px;
 background:var(--green-bg);color:var(--green-tx);}
.badge.laas{background:var(--laas-bg);color:var(--laas-tx);}
.pill{display:inline-block;padding:2px 9px;border-radius:11px;font-size:12.5px;
 background:var(--green-bg);color:var(--green-tx);font-variant-numeric:tabular-nums;}
.pill.warn{background:var(--amber-bg);color:var(--amber-tx);}
.pill.bad{background:#fdefee;color:#b3261e;}
details{font-size:13px;color:var(--ink2);}
details summary{cursor:pointer;font-weight:600;font-size:14px;color:var(--ink);}
details[open] summary{margin-bottom:6px;}
/* revealed by the whoami fetch only for admins - see I18N_JS */
.adminonly{display:none;}
/* revealed by /ask/me only for accounts the ask service allow-lists */
.askonly{display:none;}
/* user menu: identity chip + everything that belongs to the person
   (account, language, log out) in one place instead of loose buttons */
.usermenu{margin-left:auto;position:relative;}
.whoami{background:var(--surface);border:1px solid var(--border);
 border-radius:20px;padding:5px 12px;font-size:13px;color:var(--ink);
 font-weight:600;text-decoration:none;cursor:pointer;font-family:inherit;}
.whoami:hover{border-color:#b9bec4;}
.whoami .wu{font-weight:400;color:var(--ink2);}
.whoami .wa{margin-left:6px;padding:1px 7px;border-radius:9px;font-size:11px;
 font-weight:600;background:#ecebf6;color:#4f4a94;}
.whoami .car{margin-left:6px;color:var(--ink2);font-size:10px;}
.umenu{display:none;position:absolute;right:0;top:calc(100% + 6px);z-index:50;
 min-width:210px;background:var(--surface);border:1px solid var(--border);
 border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.12);padding:6px;text-align:left;}
.umenu.open{display:block;}
.umenu a,.umenu button{display:block;width:100%;box-sizing:border-box;text-align:left;
 background:none;border:0;border-radius:7px;padding:8px 10px;font-size:13.5px;
 color:var(--ink);text-decoration:none;cursor:pointer;font-family:inherit;}
.umenu a:hover,.umenu button:hover{background:#f1f3f5;}
.umenu .umsep{border-top:1px solid var(--border);margin:5px 2px;}
.umenu .umrow{display:flex;gap:6px;padding:4px 6px 2px;}
.umenu .umrow button{border:1px solid var(--border);text-align:center;padding:5px 0;}
.umenu .umrow button.active{border-color:var(--s1);box-shadow:inset 0 0 0 1px var(--s1);}
.umenu .umlabel{font-size:11px;color:var(--muted);padding:6px 10px 0;
 text-transform:uppercase;letter-spacing:.08em;}
.pdfrow{text-align:center;margin:22px 0 4px;}
footer{font-size:12px;color:var(--muted);margin-top:20px;line-height:1.6;}
a{color:var(--s1);}
@media print{
 body{background:#fff;color:#000;} .controls,.noprint{display:none !important;}
 .card,.tile,.nav a{border:1px solid #ddd;box-shadow:none;background:#fff;}
 .wrap{max-width:100%;padding:0;} }
'''

I18N_JS = '''
<script>
// Log out = go straight to the public logged-out page. It must NOT
// fetch anything first: any request that comes back 401 makes the
// browser raise its own sign-in dialog, which is what happened on
// 2026-08-28 (a prompt no password could satisfy, right before the
// redirect). Basic auth has no server-side logout, so the page below
// says plainly what actually ends the session.
function argiaLogout(){location.href='/logout';}  // server ends the session, then redirects
function argiaMenu(ev){ev.stopPropagation();
 const m=document.getElementById('umenu'),b=document.getElementById('whoami');
 const open=m.classList.toggle('open');b.setAttribute('aria-expanded',open);}
document.addEventListener('click',()=>{
 const m=document.getElementById('umenu');
 if(m&&m.classList.contains('open')){m.classList.remove('open');
  document.getElementById('whoami').setAttribute('aria-expanded','false');}});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){
 const m=document.getElementById('umenu');if(m)m.classList.remove('open');}});
// Name the signed-in account. The browser keeps re-sending cached
// basic-auth credentials, so the page you are on may belong to a
// different user than the one you last typed a password for.
window.addEventListener('DOMContentLoaded',()=>{
 const el=document.getElementById('whoami'); if(!el) return;
 fetch('/account/whoami',{credentials:'same-origin'})
  .then(r=>r.ok?r.json():null)
  .then(d=>{if(!d||!d.user){el.remove();return;}
   el.textContent=d.name;
   if(d.name!==d.user){const s=document.createElement('span');
    s.className='wu';s.textContent=' ('+d.user+')';el.appendChild(s);}
   if(d.admin){const a=document.createElement('span');
    a.className='wa';a.textContent='admin';el.appendChild(a);
    // admin-only links stay hidden for everyone else: clicking one
    // as a non-admin only triggered a fresh password prompt, and the
    // browser answered it with the previous admin's cached login
    document.querySelectorAll('.adminonly')
     .forEach(x=>x.style.display='inline-flex');}
   const c=document.createElement('span');c.className='car';
   c.textContent='▾';el.appendChild(c);})
  .catch(()=>{el.remove();});
 // Ask ARGIA (phase 0) is allow-listed per account inside its own
 // service; the card appears only for those accounts, so nobody
 // clicks into a 403.
 fetch('/ask/me',{credentials:'same-origin'})
  .then(r=>r.ok?r.json():null)
  .then(d=>{if(d&&d.allowed)document.querySelectorAll('.askonly')
   .forEach(x=>x.style.display='');})
  .catch(()=>{});});
function setLang(l){
 document.querySelectorAll('[data-en]').forEach(e=>{e.textContent=e.dataset[l]||e.dataset.en;});
 document.querySelectorAll('.lang-btn').forEach(b=>b.classList.toggle('active',b.dataset.l===l));
 document.documentElement.lang = l==='es'?'es':'en';
 try{localStorage.setItem('argia_lang',l);}catch(e){}
}
window.addEventListener('DOMContentLoaded',()=>{
 let l='en'; try{l=localStorage.getItem('argia_lang')||'en';}catch(e){}
 setLang(l);
});
</script>'''


# Client-side range engine for plant pages. Plain string (no f-string braces).
# Expects globals injected per page: D (dates), E (kWh), RV (revenue MXN or null),
# AV ({date: availability}), ASOF.
PLANT_JS = r'''
<script>
const $=id=>document.getElementById(id);
const nf=(n,d)=>n.toLocaleString('en-US',{maximumFractionDigits:d===undefined?0:d});
function yt(m){if(m<=0)return[0,1];let s=Math.pow(10,Math.floor(Math.log10(m)));
 if(m/s>5)s*=2;if(m/s<2)s/=2;const o=[];for(let v=0;v<=m*1.001;v+=s)o.push(v);
 if(o[o.length-1]<m)o.push(o[o.length-1]+s);return o;}
function colsvg(labs,vals,revs,unit,runit,cl,wx){
 const W=980,H=250,pl=52,pr=revs?60:8,pt=14,pb=28,pw=W-pl-pr,ph=H-pt-pb;
 const n=vals.length; if(!n)return '<p class="note nodata">'+T('No data in the selected range.','Sin datos en el rango elegido.')+'</p>';
 const wxv=(wx||[]).filter(v=>v!=null);
 const vmax=Math.max.apply(null,vals.concat(cl||[]).concat(wxv))||1, tk=yt(vmax), top=tk[tk.length-1];
 let s='<svg viewBox="0 0 '+W+' '+H+'" role="img" onmousemove="argiaChartHover(event,this)" onmouseleave="argiaChartLeave(this)">';
 s+='<line class="chguide" x1="'+pl+'" y1="'+pt+'" x2="'+pl+'" y2="'+(pt+ph)+'" style="display:none"/>';
 tk.forEach(v=>{const y=pt+ph*(1-v/top);
  s+='<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+'" class="grid"/>';
  s+='<text x="'+(pl-6)+'" y="'+(y+4).toFixed(1)+'" class="tick" text-anchor="end">'+nf(v)+'</text>';});
 const slot=pw/n, bw=Math.min(40,Math.max(2,slot-2));
 for(let i=0;i<n;i++){const h=ph*vals[i]/top, x=pl+i*slot+(slot-bw)/2, y=pt+ph-h;
  s+='<rect class="bar" x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+bw.toFixed(1)+
     '" height="'+Math.max(h,0).toFixed(1)+'" rx="2"><title>'+labs[i]+': '+nf(vals[i],1)+' '+unit+
     (revs?' · '+nf(revs[i])+' '+runit:'')+'</title></rect>';}
 if(cl&&cl.some(v=>v>0)){
  let d='';for(let i=0;i<n;i++){const x=pl+i*slot+slot/2, y=pt+ph*(1-Math.min(cl[i],top)/top);
   d+=(i?'L':'M')+x.toFixed(1)+','+y.toFixed(1);}
  s+='<path class="line s2" d="'+d+'"><title>expected ('+unit+')</title></path>';}
 if(wx&&wx.some(v=>v!=null&&v>0)){
  let d='',pen=false;
  for(let i=0;i<n;i++){const v=wx[i];
   if(v==null){pen=false;continue;}
   const x=pl+i*slot+slot/2, y=pt+ph*(1-Math.min(v,top)/top);
   d+=(pen?'L':'M')+x.toFixed(1)+','+y.toFixed(1);pen=true;}
  s+='<path class="line wx" d="'+d+'"><title>expected from weather ('+unit+')</title></path>';}
 if(revs&&revs.some(v=>v>0)){const rmax=Math.max.apply(null,revs)||1, rtk=yt(rmax), rtop=rtk[rtk.length-1];
  rtk.forEach(v=>{const y=pt+ph*(1-v/rtop);
   s+='<text x="'+(W-pr+8)+'" y="'+(y+4).toFixed(1)+'" class="tick" fill="#1e8e3e">'+nf(v)+'</text>';});
  let d='';for(let i=0;i<n;i++){const x=pl+i*slot+slot/2, y=pt+ph*(1-revs[i]/rtop);
   d+=(i?'L':'M')+x.toFixed(1)+','+y.toFixed(1);}
  s+='<path class="line rev" d="'+d+'"/>';}
 const ev=Math.max(1,Math.floor(n/12));
 for(let i=0;i<n;i+=ev){s+='<text x="'+(pl+i*slot+slot/2).toFixed(1)+'" y="'+(H-8)+
   '" class="tick" text-anchor="middle">'+labs[i]+'</text>';}
 s+='<line x1="'+pl+'" y1="'+(pt+ph)+'" x2="'+(W-pr)+'" y2="'+(pt+ph)+'" class="axis"/></svg>';
 /* v234: the day box - every series of the day in one hover (portal_chrome.argiaChartHover) */
 const xs=[];for(let i=0;i<n;i++)xs.push(+(pl+i*slot+slot/2).toFixed(1));
 const ser=[{label:CH_L.actual,color:'#05b1a9',vals:vals,unit:unit,dec:unit==='MWh'?2:0}];
 if(cl&&cl.some(v=>v>0))ser.push({label:CH_L.contract,color:'#eb6834',vals:cl,unit:unit,dec:unit==='MWh'?2:0});
 if(wx&&wx.some(v=>v!=null&&v>0))ser.push({label:CH_L.weather,color:'#eab308',vals:wx,unit:unit,dec:unit==='MWh'?2:0});
 if(revs&&revs.some(v=>v>0))ser.push({label:CH_L.money,color:'#1e8e3e',vals:revs,unit:runit,dec:0});
 const data=JSON.stringify({W:W,xs:xs,labels:labs,series:ser}).replace(/&/g,'&amp;').replace(/"/g,'&quot;');
 return '<div class="hchart" data-chart="'+data+'">'+s+'</div>';}
/* v241: the range engine's own bilingual span - the tile texts it writes
   are swapped by setLang like everything else on the page */
const LANG=()=>{try{return localStorage.getItem('argia_lang')||'en';}catch(e){return 'en';}};
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;');
const T=(en,es)=>'<span data-en="'+esc(en)+'" data-es="'+esc(es)+'">'+esc(LANG()==='es'?es:en)+'</span>';
function compute(){
 const d0=$('d0').value, d1=$('d1').value; if(!d0||!d1||d0>d1)return;
 const days=Math.round((new Date(d1)-new Date(d0))/864e5)+1;
 let idx=[];for(let i=0;i<D.length;i++)if(D[i]>=d0&&D[i]<=d1)idx.push(i);
 /* v241 (Tomasz: 'in Tetra Pak we do not have data, everything should be
    in red with errors'): the calendar days the plant OWES us in this
    range - from its first row to the fleet's data edge - and, among
    them, the DARK days: no row at all, or a row with no telemetry and
    no energy. Dark days count as unavailable and as zero coverage; a
    day with vendor energy but no telemetry (a backfilled month) stays
    out of availability - the plant did produce, we just were not
    watching. An empty range is NO DATA: red, said in words. */
 const LAST=D.length?D[D.length-1]:ASOF;
 const dEnd=d1<ASOF?d1:ASOF, dStart=(D.length&&d0<D[0])?D[0]:d0;
 const span=dStart<=dEnd?Math.round((new Date(dEnd)-new Date(dStart))/864e5)+1:0;
 const norow=Math.max(0,span-idx.length);
 const dark=idx.filter(i=>AV[D[i]]==null&&E[i]<=0).map(i=>D[i]);
 const darkN=dark.length+norow;
 const nodata=idx.length===0;
 let prod=0,rev=0,ctr=0,avs=[],avw=0,avk=0,dqf=0,avloss=0,xsum=0,exsum=0,co2=0;
 idx.forEach(i=>{prod+=E[i];if(RV)rev+=RV[i];if(C)ctr+=C[i];
  co2+=E[i]/1000*((CO2Y&&CO2Y[D[i].slice(0,4)])||CO2F);
  const a=AV[D[i]];if(a!=null){avs.push(a);const c=(typeof CV!=='undefined'&&CV[D[i]]!=null?CV[D[i]]:1);avw+=a*c;avk+=c;}
  if(X&&X[i]!=null){if(a!=null&&a<1)avloss+=X[i]*(1-a);else if(a==null&&E[i]<=0)avloss+=X[i];}
  if(X&&X[i]!=null){xsum+=X[i];exsum+=E[i];}
  const dq=DQ[D[i]];if(dq!=null){dqf+=dq;}});
 const dqn=span;
 $('r_prod').textContent=nodata?' - ':nf(prod/1000,2);
 if($('r_rev')){if(nodata){$('r_rev').textContent=' - ';$('r_rev_u').textContent='MXN';}
  else if(rev>=1e6){$('r_rev').textContent=nf(rev/1e6,2);$('r_rev_u').textContent='M MXN';}
  else{$('r_rev').textContent=nf(rev);$('r_rev_u').textContent='MXN';}}
 /* v310: availability over the time we KNOW (each day weighted by its
    coverage); dark days and days without readings are uncovered time -
    they turn the tile red with the reason, they are not a 0% outage */
 const av=avk>0?avw/avk:null;
 const cov=span>0?Math.min(1,avk/span):null;
 $('r_avail').textContent=av!=null?(100*av).toFixed(1)+'%':' - ';
 const rr=$('r_range');rr.textContent=d0+' – '+d1;
 document.querySelectorAll('.rdays').forEach(e=>e.textContent=days+' d');
 const semTile=(id,cls)=>{const e=$(id);if(!e)return;
  e.classList.remove('good','warn','bad');if(cls)e.classList.add(cls);};
 $('r_co2').textContent=nodata?' - ':co2.toFixed(1);
 // diagnostic "why" for colored tiles (numbers+dates) - the text lives
 // on the tile's BACK face; .haswhy arms the hover flip
 const why=(id,html)=>{const e=$(id);if(!e)return;
  e.innerHTML=html?'⚠ '+html:'';
  const tl=e.closest('.tile');if(tl)tl.classList.toggle('haswhy',!!html);};
 const darkTxt=darkN?T(darkN+' day(s) with no telemetry and no energy - the plant went dark; data ends '+LAST,
                      darkN+' día(s) sin telemetría ni energía - la planta quedó a oscuras; datos hasta '+LAST):'';
 const noneTxt=span>0?T('nothing arrived for the '+span+' selected day(s) - the last data is from '+LAST,
                        'no llegó nada en los '+span+' día(s) elegidos - el último dato es del '+LAST)
                     :T('no data in the selected range','sin datos en el rango elegido');
 const wxPct=xsum>0?100*exsum/xsum:null;
 if(nodata){$('r_vsctr').textContent='';semTile('t_prod','bad');why('r_prodwhy',noneTxt);}
 else if(C&&ctr>0){const pct=prod/ctr;
  $('r_vsctr').textContent=' · '+(100*pct).toFixed(0)+'% '+VSL;
  semTile('t_prod',pct>=0.95?'good':pct>=0.8?'warn':'bad');
  let w='';
  if(pct<0.95&&wxPct!=null&&wxPct>=97)
   w=T('resource, not performance: output matched the weather expectation ('+wxPct.toFixed(0)+'%) - the sun fell short of the contract assumption',
       'recurso, no desempeño: la producción igualó la expectativa por clima ('+wxPct.toFixed(0)+'%) - el sol quedó por debajo del supuesto contractual');
  else if(pct<0.95&&wxPct!=null)
   w=T('below contract AND weather expectation ('+wxPct.toFixed(0)+'% of weather) - see the inverter table',
       'por debajo del contrato Y de la expectativa por clima ('+wxPct.toFixed(0)+'% del clima) - vea la tabla de inversores');
  if(darkN)w=(w?w+' · ':'')+darkTxt;
  why('r_prodwhy',w);
 }else{$('r_vsctr').textContent='';semTile('t_prod',darkN?'bad':'');why('r_prodwhy',darkN?darkTxt:'');}
 if(nodata){$('r_avail').textContent=' - ';$('r_sla').innerHTML=T('NO DATA','SIN DATOS');semTile('t_avail','bad');why('r_avwhy',noneTxt);}
 else if(av!=null){
  // below-target availability with energy that still met the weather
  // expectation = telemetry gap, not proven downtime -> REVIEW. A dark
  // day is never 'produced through the gap'.
  const ranFine=xsum>0&&exsum>=0.97*xsum&&!darkN;
  const worst=idx.filter(i=>AV[D[i]]!=null&&AV[D[i]]<0.95).map(i=>[D[i],AV[D[i]]])
   .sort((a,b)=>a[1]-b[1]).slice(0,2)
   .map(w=>w[0].slice(5)+': '+(100*w[1]).toFixed(0)+'%').join(', ');
  const worstTxt=T('Worst days: ','Peores días: ')+(worst||' - ');
  const covTxt=cov!=null&&cov<0.9?T('inverter readings for only '+(100*cov).toFixed(0)+'% of the time - the figure covers that time only. ',
                                     'lecturas de inversores solo el '+(100*cov).toFixed(0)+'% del tiempo - la cifra cubre solo ese tiempo. '):'';
  if(cov!=null&&cov<0.9){$('r_sla').innerHTML=T('INCOMPLETE','INCOMPLETO');semTile('t_avail','bad');
   why('r_avwhy',(darkN?darkTxt+' · ':'')+covTxt+worstTxt);}
  else if(av>=SLA){$('r_sla').textContent='MET';semTile('t_avail',darkN?'warn':'good');why('r_avwhy',darkN?darkTxt:'');}
  else if(ranFine){$('r_sla').textContent='REVIEW';semTile('t_avail','warn');
   why('r_avwhy',T('produced through the gap (energy at '+(wxPct||0).toFixed(0)+'% of weather expectation) - telemetry loss, not proven downtime. ',
                   'produjo durante el hueco (energía al '+(wxPct||0).toFixed(0)+'% de la expectativa por clima) - pérdida de telemetría, no una parada comprobada. ')+worstTxt);}
  else{$('r_sla').textContent='BREACH';
   semTile('t_avail',av>=SLA-0.03?'warn':'bad');
   why('r_avwhy',(darkN?darkTxt+' · ':'')+T('low-availability days with energy missing too - check grid/site events. ',
                   'días de baja disponibilidad con energía faltante - revise eventos de red/sitio. ')+worstTxt);}
 }else if(darkN){$('r_sla').innerHTML=T('NO DATA','SIN DATOS');semTile('t_avail','bad');why('r_avwhy',darkTxt);}
 else{$('r_sla').textContent=' - ';semTile('t_avail','');why('r_avwhy','');}
 const ls=$('r_loss');
 if(ls){const lsub=$('r_loss_sub');semTile('t_loss','');
  if(nodata){ls.textContent=' - ';semTile('t_loss','bad');
   if(lsub)lsub.innerHTML=T('unknown - nothing was measured','desconocida - no se midió nada');}
  else if(avloss>=1){const kwh=avloss>=2000?nf(avloss/1000,1)+' MWh':nf(avloss,0)+' kWh';
   const ub=T('upper bound - comms gaps count as loss','cota superior - los huecos de comunicación cuentan como pérdida');
   if(TARIFF>0){ls.textContent='≤ ~$'+nf(avloss*TARIFF)+' MXN';
    if(lsub)lsub.innerHTML=kwh+' · '+ub;}
   else{ls.textContent='≤ '+kwh;
    if(lsub)lsub.innerHTML=ub;}
  }else{ls.textContent='≈ 0';
   if(lsub)lsub.innerHTML=T('no measurable exposure in range','sin exposición medible en el rango');}}
 if(dqn){const q2=dqf/dqn;$('r_dq').textContent=(100*q2).toFixed(0)+'%';}
 else{$('r_dq').textContent=' - ';}
 semTile('t_dq',nodata?'bad':'');
 let labs,vals,revs=null,cexp=null,wexp=null,unit,runit;
 if(days>92){const g={},gr={},gc={},gx={};
  idx.forEach(i=>{const m=D[i].slice(0,7);g[m]=(g[m]||0)+E[i];
   if(RV)gr[m]=(gr[m]||0)+RV[i];if(C)gc[m]=(gc[m]||0)+C[i];
   if(X&&X[i]!=null)gx[m]=(gx[m]||0)+X[i];});
  labs=Object.keys(g).sort();vals=labs.map(m=>g[m]/1000);
  if(RV)revs=labs.map(m=>gr[m]/1000);if(C)cexp=labs.map(m=>(gc[m]||0)/1000);
  if(X)wexp=labs.map(m=>gx[m]!=null?gx[m]/1000:null);
  unit='MWh';runit='k MXN';
 }else{labs=idx.map(i=>D[i].slice(5));vals=idx.map(i=>E[i]);
  if(RV)revs=idx.map(i=>RV[i]);if(C)cexp=idx.map(i=>C[i]);
  if(X)wexp=idx.map(i=>X[i]);unit='kWh';runit='MXN';}
 $('d_unit').textContent=unit+(RV?' · money '+runit:'');
 $('dchart').innerHTML=colsvg(labs,vals,revs,unit,runit,cexp,wexp);
}
const fd=d=>d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+
 String(d.getDate()).padStart(2,'0');   // local, never toISOString (UTC shifts a day)
function preset(w){
 const a=new Date(ASOF+'T00:00:00');let d0,d1=ASOF;
 if(w==='30d'){const s=new Date(a);s.setDate(s.getDate()-29);d0=fd(s);}
 else if(w==='mtd'){d0=ASOF.slice(0,8)+'01';}
 else if(w==='prev'){d0=fd(new Date(a.getFullYear(),a.getMonth()-1,1));
  d1=fd(new Date(a.getFullYear(),a.getMonth(),0));}
 else if(w==='ytd'){d0=ASOF.slice(0,4)+'-01-01';}
 else{d0=D[0];}
 $('d0').value=d0;$('d1').value=d1;compute();
}
window.addEventListener('DOMContentLoaded',()=>{
 preset('30d');
 $('d0').addEventListener('change',compute);
 $('d1').addEventListener('change',compute);
});
</script>'''


def t(en, es):
    return f'<span data-en="{html.escape(en, quote=True)}" data-es="{html.escape(es, quote=True)}">{html.escape(en)}</span>'


def ti(en, es):
    """Info icon + hover/focus tooltip, bilingual. Lives inside a
    .tlabel; the box positions against the .tile. Management ask
    (2026-09-02): every KPI tile must explain its definition, formula
    and color logic - no more mystery red."""
    return ('<span class="ti" tabindex="0" role="note" aria-label="definition">i</span>'
            f'<span class="tipbox">{t(en, es)}</span>')


LOGO = f'<img class="logo" src="{LOGO_URI}" alt="{LOGO_ALT}">'


def user_menu():
    """Identity chip that opens everything belonging to the person:
    account, language, log out. Keeping them in one menu stops the
    control row from being a row of loose global buttons."""
    return f'''<div class="usermenu noprint">
 <button class="whoami" id="whoami" onclick="argiaMenu(event)"
   aria-haspopup="true" aria-expanded="false">…</button>
 <div class="umenu" id="umenu">
  <a href="/account/">{t("My account","Mi cuenta")}</a>
  <div class="umsep"></div>
  <div class="umlabel">{t("Language","Idioma")}</div>
  <div class="umrow">
   <button class="lang-btn" data-l="en" onclick="setLang('en')">EN</button>
   <button class="lang-btn" data-l="es" onclick="setLang('es')">ES</button>
  </div>
  <div class="umsep"></div>
  <button onclick="argiaLogout()">{t("Log out","Cerrar sesión")}</button>
 </div>
</div>'''


def chrome_top(title_en, title_es, sub, home='.', show_home=True, range_id=None,
               right_sub=''):
    home_btn = f'<a class="btn" href="{home}/">{t("Home", "Inicio")}</a>' if show_home else ''
    rng = f'<span class="rng" id="{range_id}"></span>' if range_id else ''
    right = f'<span class="sub" style="margin-left:auto">{right_sub}</span>' if right_sub else ''
    return f'''<div class="top">
 <div><div class="titlerow"><h1>{t(title_en, title_es)}</h1>{rng}</div><div class="sub">{sub}</div></div>
 {LOGO}</div>
<div class="controls noprint">
 {home_btn}
 {right}
 {user_menu()}
</div>'''


def pdf_bottom():
    return (f'<div class="pdfrow noprint"><button class="btn" onclick="window.print()">'
            f'{t("Download PDF (current selection)","Descargar PDF (selección actual)")}</button></div>')


def page(body, title):
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex,nofollow">'
            f'<title>{html.escape(title)}</title><style>{STYLE}</style></head>'
            f'<body><div class="wrap">{body}</div>{I18N_JS}</body></html>')


# ================= svg helpers =================
def yticks(vmax):
    if vmax <= 0:
        return [0, 1]
    step = 10 ** math.floor(math.log10(vmax))
    if vmax / step > 5:
        step *= 2
    if vmax / step < 2:
        step /= 2
    out, v = [], 0.0
    while v <= vmax * 1.001:
        out.append(v)
        v += step
    if out[-1] < vmax:          # top tick must COVER vmax or lines/bars clip past the plot
        out.append(out[-1] + step)
    return out


MONTH_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
MONTH_ES = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']


def columns_svg(pairs, unit, scale=1.0, width=980, height=240, lab_fmt=None,
                show_values=False, month_names=False, flags=None,
                cur_expected=None):
    """flags: optional list parallel to pairs - True renders the column
    grey ('expected' month) instead of brand blue; 2 marks the
    in-progress month, drawn blue OVER its full expectation (grey)
    when ``cur_expected`` (same unit as pairs, pre-scale) is given."""
    if not pairs:
        return '<p class="note"> - </p>'
    vals = [f(v) / scale for _, v in pairs]
    cur_exp = (cur_expected or 0.0) / scale
    vmax = max(vals + [cur_exp]) or 1
    tks = yticks(vmax)
    pad_l, pad_b, pad_t = 50, 28, (30 if show_values else 12)
    W, H = width, height
    pw, ph = W - pad_l - 8, H - pad_t - pad_b
    n = len(pairs)
    slot = pw / n
    bw = min(56 if month_names else 24, max(4, slot - 2))
    out = [f'<svg viewBox="0 0 {W} {H}" role="img">']
    for tk in tks:
        y = pad_t + ph * (1 - tk / tks[-1])
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-8}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" class="tick" text-anchor="end">{int(tk):,}</text>')
    for i, (m, v) in enumerate(pairs):
        val = f(v) / scale
        h = ph * val / tks[-1]
        x = pad_l + i * slot + (slot - bw) / 2
        y = pad_t + ph - h
        r = min(4, bw / 2, h)
        is_cur = flags and flags[i] == 2 and cur_exp > 0
        if is_cur:
            eh = ph * min(cur_exp, tks[-1]) / tks[-1]
            ey = pad_t + ph - eh
            er = min(4, bw / 2, eh)
            out.append(f'<path class="bar exp" d="M{x:.1f},{ey+er:.1f} q0,-{er} {er},-{er} h{bw-2*er:.1f} '
                       f'q{er},0 {er},{er} v{max(eh-er,0):.1f} h-{bw:.1f} z">'
                       f'<title>{m} expected (full month): {cur_exp:,.1f} {unit}</title></path>')
        cls = 'bar exp' if (flags and flags[i] is True) else 'bar'
        tag = ' (expected)' if (flags and flags[i] is True) else (
            ' (so far)' if is_cur else '')
        out.append(f'<path class="{cls}" d="M{x:.1f},{y+r:.1f} q0,-{r} {r},-{r} h{bw-2*r:.1f} '
                   f'q{r},0 {r},{r} v{max(h-r,0):.1f} h-{bw:.1f} z">'
                   f'<title>{m}{tag}: {val:,.1f} {unit}'
                   + (f' of {cur_exp:,.1f} expected' if is_cur else '')
                   + '</title></path>')
        if show_values:
            ly = max((min(y, pad_t + ph - (ph * min(cur_exp, tks[-1]) / tks[-1])) if is_cur else y) - 6, 12)
            lbl = f'{val:,.0f}/{cur_exp:,.0f}' if is_cur else f'{val:,.0f}'
            out.append(f'<text x="{x+bw/2:.1f}" y="{ly:.1f}" class="tick" '
                       f'text-anchor="middle" font-weight="600">{lbl}</text>')
    ev = max(1, n // 10)
    for i, (m, _) in enumerate(pairs):
        if i % ev == 0:
            if month_names and len(m) >= 7:
                mi = int(m[5:7]) - 1
                out.append(f'<text x="{pad_l+i*slot+slot/2:.1f}" y="{H-8}" class="tick" '
                           f'text-anchor="middle" data-en="{MONTH_EN[mi]}" '
                           f'data-es="{MONTH_ES[mi]}">{MONTH_EN[mi]}</text>')
                continue
            lab = lab_fmt(m) if lab_fmt else m
            out.append(f'<text x="{pad_l+i*slot+slot/2:.1f}" y="{H-8}" class="tick" '
                       f'text-anchor="middle">{lab}</text>')
    out.append(f'<line x1="{pad_l}" y1="{pad_t+ph}" x2="{W-8}" y2="{pad_t+ph}" class="axis"/>')
    out.append('</svg>')
    return ''.join(out)


def monthly_svg(pairs, flags, contract_mwh=None, revenue_kmxn=None,
                width=980, height=280, cur_expected_kwh=None, money_label='revenue'):
    """12-month plant chart: MWh bars (grey = expected), optional orange
    contract-baseline polyline (left axis) and green revenue line (right axis,
    k MXN, its own scale). flags[i] == 2 marks the in-progress month:
    its actual bar (blue) is drawn OVER the full-month expectation
    (grey), so the visible grey above the blue is what's left to
    deliver."""
    vals = [f(v) / 1000.0 for _, v in pairs]
    cv = contract_mwh if (contract_mwh and any(contract_mwh)) else None
    rv = revenue_kmxn if (revenue_kmxn and any(revenue_kmxn)) else None
    cur_exp = (cur_expected_kwh or 0.0) / 1000.0
    vmax = max(vals + (cv or [0.0]) + [cur_exp]) or 1
    tks = yticks(vmax)
    top = tks[-1]
    pad_l, pad_b, pad_t = 52, 28, 30
    pad_r = 64 if rv else 10
    W, H = width, height
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b
    n = len(pairs)
    slot = pw / n
    bw = min(52, max(6, slot - 10))
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" onmousemove="argiaChartHover(event,this)" onmouseleave="argiaChartLeave(this)">',
           f'<line class="chguide" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t+ph}" style="display:none"/>']
    for tk in tks:
        y = pad_t + ph * (1 - tk / top)
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-pad_r}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" class="tick" text-anchor="end">{int(tk):,}</text>')
    for i, (m, v) in enumerate(pairs):
        val = vals[i]
        h = ph * val / top
        x = pad_l + i * slot + (slot - bw) / 2
        y = pad_t + ph - h
        if flags[i] == 2 and cur_exp > 0:
            # in-progress month: expectation behind, actual in front
            eh = ph * min(cur_exp, top) / top
            ey = pad_t + ph - eh
            out.append(f'<rect class="bar exp" x="{x:.1f}" y="{ey:.1f}" '
                       f'width="{bw:.1f}" height="{max(eh,0):.1f}" rx="3">'
                       f'<title>{m} expected (full month): {cur_exp:,.1f} MWh'
                       f'</title></rect>')
            out.append(f'<rect class="bar" x="{x:.1f}" y="{y:.1f}" '
                       f'width="{bw:.1f}" height="{max(h,0):.1f}" rx="3">'
                       f'<title>{m} actual so far: {val:,.1f} MWh of '
                       f'{cur_exp:,.1f} expected ({100*val/cur_exp:,.0f}%)'
                       + (f' · {revenue_kmxn[i]:,.0f} k MXN' if rv else '')
                       + '</title></rect>')
            ly = max(min(y, ey) - 6, 12)
            out.append(f'<text x="{x+bw/2:.1f}" y="{ly:.1f}" class="tick" '
                       f'text-anchor="middle" font-weight="600">{val:,.0f}'
                       f'/{cur_exp:,.0f}</text>')
        else:
            cls = 'bar exp' if flags[i] else 'bar'
            tag = ' (expected)' if flags[i] else ''
            out.append(f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                       f'height="{max(h,0):.1f}" rx="3"><title>{m}{tag}: {val:,.1f} MWh'
                       + (f' · {revenue_kmxn[i]:,.0f} k MXN' if rv else '') + '</title></rect>')
            ly = max(y - 6, 12)
            out.append(f'<text x="{x+bw/2:.1f}" y="{ly:.1f}" class="tick" '
                       f'text-anchor="middle" font-weight="600">{val:,.0f}</text>')
        mi = int(m[5:7]) - 1
        out.append(f'<text x="{pad_l+i*slot+slot/2:.1f}" y="{H-8}" class="tick" '
                   f'text-anchor="middle" data-en="{MONTH_EN[mi]}" data-es="{MONTH_ES[mi]}">'
                   f'{MONTH_EN[mi]}</text>')
    if cv:
        d = ' '.join(f'{"M" if i == 0 else "L"}{pad_l+i*slot+slot/2:.1f},'
                     f'{pad_t+ph*(1-min(c,top)/top):.1f}' for i, c in enumerate(cv))
        out.append(f'<path class="line s2" d="{d}"><title>Contract baseline (MWh)</title></path>')
    if rv:
        rtks = yticks(max(rv))
        rtop = rtks[-1]
        for tk in rtks:
            y = pad_t + ph * (1 - tk / rtop)
            out.append(f'<text x="{W-pad_r+8}" y="{y+4:.1f}" class="tick" fill="#1e8e3e">{int(tk):,}</text>')
        d = ' '.join(f'{"M" if i == 0 else "L"}{pad_l+i*slot+slot/2:.1f},'
                     f'{pad_t+ph*(1-r/rtop):.1f}' for i, r in enumerate(rv))
        out.append(f'<path class="line rev" d="{d}"><title>Revenue (k MXN)</title></path>')
    out.append(f'<line x1="{pad_l}" y1="{pad_t+ph}" x2="{W-pad_r}" y2="{pad_t+ph}" class="axis"/>')
    out.append('</svg>')
    # v234: the month box - actual / expected / contract / money in one hover (portal_chrome.argiaChartHover)
    labels = [f'{MONTH_EN[int(m[5:7]) - 1]} {m[:4]}' for m, _ in pairs]
    xs = [round(pad_l + i * slot + slot / 2, 1) for i in range(n)]
    series = [{'label': 'actual', 'color': '#05b1a9', 'unit': 'MWh', 'dec': 1,
               'vals': [None if (flags[i] == 1) else vals[i] for i in range(n)]},
              {'label': 'expected', 'color': '#9aa0a6', 'unit': 'MWh', 'dec': 1,
               'vals': [vals[i] if flags[i] == 1 else (cur_exp if (flags[i] == 2 and cur_exp > 0) else None) for i in range(n)]}]
    if cv:
        series.append({'label': 'contract baseline', 'color': '#eb6834', 'unit': 'MWh', 'dec': 1, 'vals': [c or None for c in cv]})
    if rv:
        series.append({'label': money_label, 'color': '#1e8e3e', 'unit': 'k MXN', 'dec': 0, 'vals': [r or None for r in rv]})
    data = html.escape(json.dumps({'W': W, 'xs': xs, 'labels': labels, 'series': series}, separators=(',', ':')), quote=True)
    return f'<div class="hchart" data-chart="{data}">' + ''.join(out) + '</div>'


def lines2_svg(mlist, s1v, s2v, n1, n2, unit, scale=1.0, width=980, height=240):
    if not mlist:
        return '<p class="note"> - </p>'
    v1 = [f(s1v.get(m, 0)) / scale for m in mlist]
    v2 = [f(s2v.get(m, 0)) / scale for m in mlist]
    vmax = max(v1 + v2) or 1
    tks = yticks(vmax)
    pad_l, pad_b, pad_t, pad_r = 54, 28, 12, 104
    W, H = width, height
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b
    n = len(mlist)
    def pt(i, v):
        return (pad_l + pw * i / max(n - 1, 1), pad_t + ph * (1 - v / tks[-1]))
    out = [f'<svg viewBox="0 0 {W} {H}" role="img">']
    for tk in tks:
        y = pad_t + ph * (1 - tk / tks[-1])
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-pad_r}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" class="tick" text-anchor="end">{int(tk):,}</text>')
    for cls, vals, nm in (('s1', v1, n1), ('s2', v2, n2)):
        d = ' '.join(f'{"M" if i==0 else "L"}{pt(i,v)[0]:.1f},{pt(i,v)[1]:.1f}'
                     for i, v in enumerate(vals))
        out.append(f'<path class="line {cls}" d="{d}"/>')
        ex, ey = pt(n - 1, vals[-1])
        out.append(f'<circle class="dot {cls}" cx="{ex:.1f}" cy="{ey:.1f}" r="4"/>')
        out.append(f'<text x="{ex+9:.1f}" y="{ey+4:.1f}" class="lab">{nm}</text>')
        for i, v in enumerate(vals):
            x, y = pt(i, v)
            out.append(f'<circle class="hit" cx="{x:.1f}" cy="{y:.1f}" r="9">'
                       f'<title>{mlist[i]} · {nm}: {v:,.0f} {unit}</title></circle>')
    ev = max(1, n // 8)
    for i, m in enumerate(mlist):
        if i % ev == 0:
            out.append(f'<text x="{pad_l+pw*i/max(n-1,1):.1f}" y="{H-8}" class="tick" '
                       f'text-anchor="middle">{m[2:]}</text>')
    out.append(f'<line x1="{pad_l}" y1="{pad_t+ph}" x2="{W-pad_r}" y2="{pad_t+ph}" class="axis"/>')
    out.append('</svg>')
    return ''.join(out)


def _median(vals):
    s = sorted(vals)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


INV_COLORS = ('#1a73e8', '#d93025', '#188038', '#f9ab00', '#9334e6', '#12b5cb', '#e8710a', '#5f6368')

# v232: the open maintenance ticket on an inverter - {(plant, sn): (number, status, priority)};
# empty before the ticket tables exist
TICKET_BY_INVERTER = {}
try:
    for r in q("SELECT plant_key, coalesce(inverter_sn,''), number, status, priority FROM ticket"
               " WHERE status IN ('NEW','IN_PROGRESS','WAITING','VERIFICATION') AND coalesce(inverter_sn,'') <> ''"
               " ORDER BY updated_at DESC;"):
        if len(r) >= 5 and (r[0], r[1]) not in TICKET_BY_INVERTER:
            TICKET_BY_INVERTER[(r[0], r[1])] = (r[2], r[3], r[4])
except RuntimeError:
    TICKET_BY_INVERTER = {}
TICKET_STATUS = {'NEW': ('New', 'Nuevo'), 'IN_PROGRESS': ('In progress', 'En curso'), 'WAITING': ('Waiting', 'En espera'),
                 'VERIFICATION': ('Verification', 'Verificación')}


def ticket_pill(tk):
    """A small link to the open ticket on a unit: 'TK-NL1-0002 · In progress'. Pure."""
    if not tk:
        return ''
    number, status, prio = tk
    lab = TICKET_STATUS.get(status, (status, status))
    return (f'<a href="/maintenance/t/{html.escape(number)}/" class="tkpill" title="{html.escape(prio)} · {html.escape(lab[0])}">'
            f'{html.escape(number)} · {t(lab[0], lab[1])}</a>')


def inverter_chart_svg(stats, meta, width=900, height=230, tickets=None, unit='kWh/kW'):
    """v231 (Tomasz: 'a graph like the Growatt server shows - inverter
    production over time'): one line per inverter, daily kWh from its
    own counter over the rolling 30 days. ``stats`` = inv30[plant]
    ({sn: {..., 'daily': {date: kwh}}}), ``meta`` = {sn: (label,
    yield denominator)} - v392: DC kWp when known, ``unit`` names it. v233: hovering a day shows every inverter's kWh for
    that day in one box (portal_chrome.argiaChartHover reads the series from
    data-chart; without JS the point titles still answer); a checkbox per inverter
    in the legend includes or excludes its line; tickets stay in the
    table (``tickets`` is accepted for compatibility, not drawn).
    Pure; '' when there is nothing to draw."""
    days = sorted({d for a in stats.values() for d in (a.get('daily') or {})})
    if len(days) < 2:
        return ''
    order = sorted(stats, key=lambda sn: (meta.get(sn) or (sn, 0))[0] or sn)
    vmax = max((v for a in stats.values() for v in (a.get('daily') or {}).values()), default=0)
    if vmax <= 0:
        return ''
    tks = yticks(vmax)
    pad_l, pad_b, pad_t, pad_r = 54, 28, 12, 40      # v232: room for the last date label
    W, H = width, height
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b
    n = len(days)

    def pt(i, v):
        return (pad_l + pw * i / (n - 1), pad_t + ph * (1 - v / tks[-1]))
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" style="width:100%;height:auto;display:block" onmousemove="argiaChartHover(event,this)" onmouseleave="argiaChartLeave(this)">']
    for tk in tks:
        y = pad_t + ph * (1 - tk / tks[-1])
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-pad_r}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" class="tick" text-anchor="end">{int(tk):,}</text>')
    out.append(f'<line class="chguide" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t+ph}" style="display:none"/>')
    legend, series = [], []
    for j, sn in enumerate(order):
        label, rated = meta.get(sn) or ('', 0)
        color = INV_COLORS[j % len(INV_COLORS)]
        daily = stats[sn].get('daily') or {}
        pts = [(i, daily[d]) for i, d in enumerate(days) if d in daily]
        d_attr = ' '.join(f'{"M" if k == 0 or pts[k-1][0] != i - 1 else "L"}{pt(i, v)[0]:.1f},{pt(i, v)[1]:.1f}'
                          for k, (i, v) in enumerate(pts))
        who = html.escape(label or sn)
        sid = html.escape(sn)
        out.append(f'<g class="ser" data-sn="{sid}"><path class="line" style="stroke:{color}" d="{d_attr}"><title>{who}</title></path>')
        for i, v in pts:
            x, y = pt(i, v)
            per_kw = f' · {v / rated:,.2f} {unit}' if rated else ''
            out.append(f'<circle class="pt" cx="{x:.1f}" cy="{y:.1f}" r="2.6" style="fill:{color}">'
                       f'<title>{days[i]} · {who} ({sid}): {v:,.0f} kWh{per_kw}</title></circle>')
        out.append('</g>')
        legend.append(f'<label class="invleg"><input type="checkbox" checked data-sn="{sid}" onchange="argiaInvToggle(this)">'
                      f'<span class="sw" style="background:{color}"></span>{who} <span class="sn">{sid}</span></label>')
        series.append({'sn': sn, 'label': label or sn, 'color': color, 'unit': 'kWh', 'dec': 0,
                       'vals': [round(daily[d], 1) if d in daily else None for d in days],
                       'extra': [f'{daily[d] / rated:,.2f} {unit}' if (d in daily and rated) else '' for d in days]})
    ev = max(1, n // 8)
    for i, d in enumerate(days):
        if i % ev == 0:
            out.append(f'<text x="{pad_l+pw*i/(n-1):.1f}" y="{H-8}" class="tick" text-anchor="middle">{d[5:]}</text>')
    out.append(f'<line x1="{pad_l}" y1="{pad_t+ph}" x2="{W-pad_r}" y2="{pad_t+ph}" class="axis"/>')
    out.append('</svg>')
    xs = [round(pad_l + pw * i / (n - 1), 1) for i in range(n)]
    data = html.escape(json.dumps({'W': W, 'xs': xs, 'labels': days, 'series': series}, separators=(',', ':')), quote=True)
    return (f'<div class="invchart" data-chart="{data}">' + ''.join(out)
            + '<div class="invlegs">' + ''.join(legend) + '</div></div>')


def inverter_card(k):
    """Per-inverter rolling-30d table: energy, specific yield, index vs
    plant median, availability. The solar director's inverter view,
    computed from the telemetry we already store - red/amber use his
    thresholds (index < 0.90 review, 0.90–0.96 monitor)."""
    stats = inv30.get(k) or {}
    if not stats:
        return (f'<div class="card"><h2>{t("Inverters - last 30 days","Inversores - últimos 30 días")}</h2>'
                f'<p class="note">{t("No inverter telemetry in the window.","Sin telemetría de inversores en la ventana.")}</p></div>')
    ac = {sn: (inv_meta.get((k, sn)) or ('', 0))[1] for sn in stats}
    denom, unit = MC.yield_basis(k, stats, inv_dc, ac)          # v392 R4: DC kWp when known
    yields = {}
    for sn, a in stats.items():
        dn = denom.get(sn)
        yields[sn] = a['kwh'] / dn if dn and a['kwh'] > 0 else None
    med = _median([y for y in yields.values() if y is not None])
    avail, plant_av = MC.availability_window(inv_avail_rows.get(k, []), ac)   # v392 R1
    tickets = {sn: TICKET_BY_INVERTER.get((k, sn)) for sn in stats}       # v232: open ticket per unit
    rows = []
    for sn in sorted(stats, key=lambda s: -(yields.get(s) or 0)):
        a = stats[sn]
        label, rated = inv_meta.get((k, sn)) or (sn, 0)
        sy = yields.get(sn)
        idx = sy / med if (sy is not None and med) else None
        since = inv_change.get((k, sn))
        win0 = min((d for a_ in stats.values() for d in (a_.get('daily') or {})), default=None)
        if since and win0 and since > win0:        # v394 R4: changed inside the window
            idx_s = MC.index_since({s: (stats[s].get('daily') or {}) for s in stats}, denom, sn, since)
            if idx_s is not None:
                idx = idx_s
        else:
            since = None
        av, cov = avail.get(sn, (None, None))
        if idx is None:
            pill = ' - '
        else:
            cls = ('' if idx >= 0.96 else 'warn' if idx >= 0.90 else 'bad')
            pill = (f'<span class="pill {cls}">{idx*100:,.1f}%</span>' if cls
                    else f'<span class="pill">{idx*100:,.1f}%</span>')
            if since:
                pill += f'<br><span class="sub">{t("since","desde")} {since[5:]} ({t("inputs changed","entradas cambiaron")})</span>'
        name = html.escape(label or sn)
        dc = inv_dc.get((k, sn))
        sub = html.escape(sn) + (f' · {dc:,.1f} kWp DC' if dc else '') + (f' · {rated:,.0f} kW AC' if rated else '')
        sy_txt = f'{sy:,.1f}' if sy is not None else ' - '
        av_txt = f'{av*100:,.1f}%' if av is not None else ' - '
        cov_txt = f'{cov*100:,.1f}%' if cov is not None else ' - '
        tkp = ticket_pill(tickets.get(sn))
        rows.append(f'<tr><td>{name}<br><span class="sub">{sub}</span>' + (f'<br>{tkp}' if tkp else '') + '</td>'
                    f'<td class="num">{a["kwh"]:,.0f}</td>'
                    f'<td class="num">{sy_txt}</td>'
                    f'<td class="num">{pill}</td>'
                    f'<td class="num">{av_txt}</td>'
                    f'<td class="num">{cov_txt}</td></tr>')
    if plant_av[0] is not None:     # v392 R1: the plant = capacity-weighted inverters, same steps
        rows.append(f'<tr class="total"><td><b>{t("Plant","Planta")}</b></td><td class="num"></td><td class="num"></td>'
                    f'<td class="num"></td><td class="num"><b>{plant_av[0]*100:,.1f}%</b></td>'
                    f'<td class="num"><b>{plant_av[1]*100:,.1f}%</b></td></tr>')
    tip = ti("Rolling 30 days ending at the data edge (fixed window - the date picker above does not move it). Energy = the inverter's own daily counters summed. Specific yield = energy ÷ the inverter's DC kWp from the string register (kWh/kWp); a plant without a complete register falls back to rated AC kW for every inverter (kWh/kW AC, said in the column). Index = specific yield ÷ the plant median inverter (1.000 = typical peer): below 0.90 needs review (red), 0.90–0.96 monitor (amber) - same thresholds the solar director's monthly closes use. Availability = the same evidence rule as the plant value: daylight 15-minute steps (sun above 15°) in which the inverter produced, ÷ the steps whose state is known; a reading at 0 W while its peers report counts as down, a step without information is left out (a connection gap is not an outage). Coverage = the share of those daylight steps with a real reading from the inverter; a value the vendor keeps repeating unchanged (same power, counter and temperature) is not a reading. The Plant row weights each inverter by its rated kW over the same steps. When an inverter's set of live string inputs changed inside the window (strings repaired or lost), its index is shown since that day, against the peers over the same days, so a repaired fault does not keep penalizing it. Caveat: inverters with a different orientation mix than their peers still sit structurally lower or higher - judge such units by their own trend.",
             "Ventana móvil de 30 días hasta el borde de datos (fija - el selector de fechas de arriba no la mueve). Energía = contadores diarios propios del inversor sumados. Rendimiento específico = energía ÷ kWp CC del inversor según el registro de strings (kWh/kWp); una planta sin registro completo usa kW CA nominales para todos sus inversores (kWh/kW CA, indicado en la columna). Índice = rendimiento específico ÷ la mediana de la planta (1.000 = par típico): bajo 0.90 requiere revisión (rojo), 0.90–0.96 vigilar (ámbar) - los mismos umbrales de los cierres mensuales del director solar. Disponibilidad = la misma regla de evidencia que el valor de planta: pasos diurnos de 15 minutos (sol sobre 15°) en que el inversor produjo, ÷ los pasos con estado conocido; una lectura de 0 W mientras sus pares reportan cuenta como caído, un paso sin información queda fuera (un hueco de conexión no es una falla). Cobertura = la fracción de esos pasos diurnos con una lectura real del inversor; un valor que el proveedor repite sin cambio (misma potencia, contador y temperatura) no es una lectura. La fila Planta pondera cada inversor por sus kW nominales sobre los mismos pasos. Cuando el conjunto de entradas de string activas de un inversor cambió dentro de la ventana (strings reparados o perdidos), su índice se muestra desde ese día, contra sus pares en los mismos días, para que una falla ya reparada no lo siga penalizando. Advertencia: inversores con orientación distinta a sus pares quedan estructuralmente más abajo o arriba - júzguelos por su propia tendencia.")
    chart = inverter_chart_svg(stats, {sn: ((inv_meta.get((k, sn)) or (sn, 0))[0], denom.get(sn) or 0) for sn in stats},
                               unit=unit)
    if chart:
        chart = (f'<p class="note" style="margin:0 20px 4px">{t("Daily kWh per inverter, each from its own counter - hover a point for the day and its " + unit + ".", "kWh diarios por inversor, cada uno de su propio contador - pase el cursor por un punto para ver el día y sus " + unit + ".")}</p>'
                 + chart)
    return (f'<div class="card"><h2 style="display:flex;align-items:center">{t("Inverters - last 30 days","Inversores - últimos 30 días")}{tip}</h2>'
            + chart +
            f'<table><tr><th>{t("Inverter","Inversor")}</th>'
            f'<th class="num">kWh</th>'
            f'<th class="num">{unit}</th>'
            f'<th class="num">{t("Index vs median","Índice vs mediana")}</th>'
            f'<th class="num">{t("Availability","Disponibilidad")}</th>'
            f'<th class="num">{t("Coverage","Cobertura")}</th></tr>'
            + ''.join(rows) + '</table></div>')


# ================= page: plant performance (PPA + CAPEX) =================
def epi_tile(k):
    """v395 (Arturo's R6 + R9): the performance headline - EPI-600 against the frozen design,
    month to date, with the last 7 days, the last day, and the month without the days with
    known events next to it."""
    # v399 (Arturo, 24 Nov 2026): no variant without the event days - EPI-600 already keeps
    # unavailable time out, Availability-150 covers the outage; an EPI above 100 % shows as 100 %
    sm = MC.epi_summary(epi_days[k], asof, {})
    pc = lambda v: ' - ' if v is None else f'{min(v, 1.0) * 100:,.1f}%'
    sub = (f'{t("last 7 days","últimos 7 días")} {pc(sm["d7"])} · '
           f'{t("last day","último día")} {pc(sm["day"])}' + (f' ({sm["day_date"][5:]})' if sm['day_date'] else ''))
    if sm['computed'] < sm['days']:
        sub += f'<br>{sm["computed"]}/{sm["days"]} {t("days computed","días calculados")}'
    tip = ti("EPI-600 = energy the inverters delivered ÷ energy the frozen design (HelioScope base v1: monthly design PR, soiling profile, string by string) expects for the measured irradiance and module temperature, over the 5-minute samples with plane-of-array irradiance of 600 W/m2 or more. Ratio of sums, never an average of daily ratios. Green ≥ 97%, amber 93-97%, red below 93%; a value above 100% is shown as 100%. Unavailable time is not part of EPI-600 (Availability-150 covers outages). Month to date is the headline; the last 7 days and the last day show whether a loss is current.",
             "EPI-600 = energía entregada por los inversores ÷ energía que el diseño congelado (HelioScope base v1: PR de diseño mensual, perfil de suciedad, cadena por cadena) espera para la irradiancia y la temperatura de módulo medidas, en las muestras de 5 minutos con irradiancia en el plano de 600 W/m2 o más. Cociente de sumas, nunca promedio de cocientes diarios. Verde ≥ 97%, ámbar 93-97%, rojo debajo de 93%; un valor sobre 100% se muestra como 100%. El tiempo no disponible no entra al EPI-600 (Availability-150 cubre los paros). El mes a la fecha es el titular; los últimos 7 días y el último día muestran si una pérdida es actual.")
    return (f'<div class="tile {sm["band"]}" id="t_epi"><div class="tlabel">'
            f'{t("EPI-600 vs design, month to date","EPI-600 vs diseño, mes a la fecha")}{tip}</div>'
            f'<div class="tval">{pc(sm["mtd"])}</div><div class="tsub">{sub}</div></div>')


def soiling_tile(k):
    """v397 (Arturo's R11): soiling measured from the plant's own temperature-corrected PR
    between clean events (rain >= 5 mm, logged cleanings) - loss now against the level right
    after the last event, the rate per day, and the measured gain of the last event."""
    from argia.analytics import soiling_measured as SOIL
    m = SOIL.measure(SOIL.valid_days({d: tuple(v) for d, v in soil_rows.get(k, {}).items()}),
                     SOIL.clean_events(soil_rain.get(k, {}), soil_clean.get(k, {})), asof)
    kind = {'rain': t('rain', 'lluvia'), 'cleaning': t('cleaning', 'lavado')}
    if m.last_event is None:
        val, sub, cls = ' - ', t('no rain or cleaning logged in 75 days', 'sin lluvia ni lavado registrado en 75 días'), ''
    elif m.loss is None:
        val, cls = ' - ', ''
        sub = (f'{t("since","desde")} {m.last_event.day[5:]} {kind[m.last_event.kind]}: '
               + t('measuring (needs 6 valid days after it)', 'midiendo (requiere 6 días válidos después)'))
    else:
        val = f'{m.loss * 100:,.1f}%'
        cls = 'bad' if m.loss >= 0.08 else 'warn' if m.loss >= 0.04 else ''
        sub = (f'{t("since","desde")} {m.last_event.day[5:]} {kind[m.last_event.kind]} ({m.days_since} {t("days","días")})'
               + (f', {m.rate_per_day * 100:,.2f}%/{t("day","día")}' if m.rate_per_day else ''))
    gains = [e for e in m.events if e.gain is not None]
    if gains:
        e = gains[-1]
        sub += f'<br>{t("gain of","ganancia de")} {kind[e.kind]} {e.day[5:]}: {e.gain * 100:+.1f}%'
    tip = ti("Measured, not modelled: the temperature-corrected PR (energy ÷ kWp × irradiance, at 25 °C cell) on valid days (measured sun of 3 kWh/m2 or more, availability ≥ 98%, station coverage ≥ 90%) is compared right after the last clean event - a logged module cleaning or a day with 5 mm of rain or more - and over the last 3 valid days. The loss is a lower bound (a rain does not wash everything). After each event the gain is measured the same way: 3 valid days after against 3 before. Amber from 4%, red from 8%.",
             "Medido, no modelado: el PR corregido por temperatura (energía ÷ kWp × irradiancia, a celda de 25 °C) en días válidos (sol medido de 3 kWh/m2 o más, disponibilidad ≥ 98%, cobertura de estación ≥ 90%) se compara justo después del último evento de limpieza - un lavado registrado o un día con 5 mm de lluvia o más - y en los últimos 3 días válidos. La pérdida es una cota inferior (una lluvia no lava todo). Tras cada evento se mide la ganancia igual: 3 días válidos después contra 3 antes. Ámbar desde 4%, rojo desde 8%.")
    return (f'<div class="tile {cls}" id="t_soil"><div class="tlabel">{t("Soiling, measured","Suciedad, medida")}{tip}</div>'
            f'<div class="tval">{val}</div><div class="tsub">{sub}</div></div>')


def station_tile(k):
    """v396 (Arturo's R10): the weather station behind every performance figure, checked daily
    - the last day's verdict, the failed days of the last 30 and why, and the plants sharing
    the station."""
    rows = station_d.get(k) or []
    if not rows:
        return ''
    last = rows[-1]
    failed = [r for r in rows if r[1] == 'fail']
    names = lambda csv_: ', '.join(plants[x]['customer'].split(' PPA')[0].split(',')[-1].strip().title()
                                   if x in plants else x for x in csv_.split(',') if x)
    cls = 'bad' if last[1] == 'fail' else ('' if last[1] == 'ok' else 'warn')
    verdict = {'ok': t('OK', 'OK'), 'fail': t('CHECK FAILED', 'VERIFICACIÓN FALLIDA'),
               'no_data': t('NO DATA', 'SIN DATOS')}.get(last[1], last[1])
    sub = f'{last[0][5:]}: ' + (html.escape(last[2]) if last[2] else t('all checks passed', 'todas las verificaciones pasaron'))
    sub += f'<br>{len(failed)}/{len(rows)} {t("days failed in 30","días fallidos en 30")}'
    if last[4]:
        sub += f'<br>{t("shared with","compartida con")} {html.escape(names(last[4]))}'
    tip = ti("Every day the plant's weather station is checked: coverage (irradiance, module and ambient temperature on 90% or more of the 08:00-17:00 five-minute steps - below that the day's PR is left out), the module sensor sitting on the modules (string voltage must fall as the module temperature rises, 7-day median), and the module-minus-ambient temperature at 700-950 W/m2 against the station's own start and the other stations (a sensor drifting warmer fails above 5 K). The satellite cross-check is shown elsewhere and does not fail the day. Wind and humidity are not stored, so those tests cannot run.",
             "Cada día se verifica la estación meteorológica de la planta: cobertura (irradiancia, temperatura de módulo y ambiente en 90% o más de los pasos de 5 minutos de 08:00 a 17:00 - debajo de eso el PR del día se deja fuera), el sensor de módulo montado en los módulos (el voltaje de las cadenas debe bajar al subir la temperatura del módulo, mediana de 7 días) y la temperatura módulo menos ambiente a 700-950 W/m2 contra el inicio de la propia estación y las demás estaciones (un sensor que se calienta de más falla arriba de 5 K). La verificación satelital se muestra en otra parte y no hace fallar el día. El viento y la humedad no se guardan, así que esas pruebas no pueden correr.")
    return (f'<div class="tile {cls}" id="t_station"><div class="tlabel">{t("Weather station check","Verificación de estación")}{tip}</div>'
            f'<div class="tval">{verdict}</div><div class="tsub">{sub}</div></div>')


def plant_parts(k):
    """Everything on a plant page, as parts (v209): the old page and the
    portal assemble them with their own chrome. Data and wording are
    identical on both - one implementation, two skins."""
    p = plants[k]
    is_ppa = p['portfolio'] == 'PPA'
    plant_sla = p.get('sla') or SLA_TARGET
    mrows = sorted((ym, v) for (kk, ym), v in monthly_kwh.items() if kk == k)
    life = sum(v for _, v in mrows)
    pr = pr30.get(k)
    stale = last_seen.get(k, asof) < asof

    # daily series for the client-side range engine (also decides which tiles exist)
    series = sorted((d, v) for (kk, d), v in daily.items() if kk == k)
    dlist = [d for d, _ in series]
    elist = [round(v, 1) for _, v in series]
    rlist = [round(v * tariff_for(k, d[:7]), 2) for d, v in series]
    if not any(rlist):
        rlist = None            # no tariff anywhere -> no money on this page
    clist = [round(contract.get((k, d[:7]), {}).get('kwh', 0.0)
                   / dim(int(d[:4]), int(d[5:7])), 1) for d, _ in series]
    if not any(clist):
        clist = None            # no contract/expected data
    avmap = {d: round(avail_d[(k, d)], 4) for d, _ in series if (k, d) in avail_d}
    cvmap = {d: round(cov_d[(k, d)], 4) for d, _ in series if (k, d) in cov_d}
    dqmap = {d: dq_d[(k, d)] for d, _ in series if (k, d) in dq_d}
    xlist = [round(exp_d[(k, d)], 1) if (k, d) in exp_d else None
             for d, _ in series]
    if not any(v for v in xlist if v):
        xlist = None            # no weather-expected data for this plant

    tiles = ['<div class="tiles">',
             f'<div class="tile"><div class="tlabel">{t("Lifetime production","Producción histórica")}</div>'
             f'<div class="tval">{life/1000:,.1f} <span class="unit">MWh</span></div>'
             f'<div class="tsub">{mrows[0][0] if mrows else ""} → {asof}</div></div>',
             f'<div class="tile"><div class="tlabel">{t("Capacity","Capacidad")}</div>'
             f'<div class="tval">{p["kwp"]:,.1f} <span class="unit">kWp DC</span></div>'
             f'<div class="tsub">{p["brand"]}</div></div>',
             f'<div class="tile flip" id="t_prod"><div class="flipin"><div class="face front">'
             f'<div class="tlabel">{t("Production, selected range","Producción, rango elegido")}'
             + ti("Metered generation summed over the selected days. '% vs contract' compares it to the contracted monthly volume prorated per day. Green ≥ 95% of contract, amber ≥ 80%, red below. A colored tile flips on hover to explain itself.",
                  "Generación medida sumada en el rango elegido. '% vs contrato' la compara con el volumen mensual contratado prorrateado por día. Verde ≥ 95% del contrato, ámbar ≥ 80%, rojo debajo. Un mosaico en color gira al pasar el cursor y se explica.")
             + f'</div><div class="tval"><span id="r_prod"> - </span> <span class="unit">MWh</span></div>'
             f'<div class="tsub"><span id="r_range"></span> · <span class="rdays"></span>'
             f'<span id="r_vsctr"></span></div></div>'
             f'<div class="face back"><div class="bwhy">{t("why this color","por qué este color")}</div>'
             f'<div class="twhy" id="r_prodwhy"></div></div></div></div>']
    if rlist:
        money_lab = (t("Est. revenue, selected range", "Ingreso est., rango elegido") if is_ppa
                     else t("Est. savings, selected range", "Ahorro est., rango elegido"))
        money_sub = (f'{p["tariff"]:.3f} MXN/kWh' if is_ppa
                     else t("production × your grid tariff", "producción × su tarifa de red"))
        money_tip = (ti("Production × the PPA tariff in force each month - an accrual estimate before invoicing, sin IVA. Issued monthly invoices are reconciled against vendor lifetime counters at the month close, so billed figures are exact even when telemetry had gaps.",
                        "Producción × la tarifa PPA vigente cada mes - estimación devengada antes de facturar, sin IVA. Las facturas emitidas se concilian con los contadores de vida del fabricante al cierre del mes, así que lo facturado es exacto aunque la telemetría tuviera huecos.")
                     if is_ppa else
                     ti("Production × your grid tariff: what this energy would have cost from CFE. An estimate for context, not an invoice.",
                        "Producción × su tarifa de red: lo que esta energía habría costado de CFE. Estimación de contexto, no una factura."))
        tiles.append(f'<div class="tile"><div class="tlabel">{money_lab}{money_tip}</div>'
                     f'<div class="tval"><span id="r_rev"> - </span> <span class="unit" id="r_rev_u">MXN</span></div>'
                     f'<div class="tsub">{money_sub}</div></div>')
    _cf = co2_factor(None, k)
    _csub = (f'{_cf} tCO2/MWh ' + t("contracted", "contratado")
             if k.upper() in CO2_PLANT_OVERRIDE
             else f'{_cf} tCO2/MWh ' + t("current", "actual"))
    tiles.append(f'<div class="tile"><div class="tlabel">{t("CO2 avoided, selected range","CO2 evitado, rango elegido")}</div>'
                 f'<div class="tval"><span id="r_co2"> - </span> <span class="unit">t</span></div>'
                 f'<div class="tsub">{_csub}</div></div>')
    if not is_ppa and p['inv'] > 0 and rlist:
        life_sav = sum(rlist)
        pct = life_sav / p['inv'] * 100
        last12 = [r for d2, r in zip(dlist, rlist) if d2 >= (
            dt.date.fromisoformat(asof) - dt.timedelta(days=365)).isoformat()]
        eta = ''
        if sum(last12) > 0:
            months_left = max(p['inv'] - life_sav, 0) / (sum(last12) / 12.0)
            eta_d = dt.date.fromisoformat(asof) + dt.timedelta(days=months_left * 30.4)
            eta = f' · {t("est. payback","recuperación est.")} {eta_d.strftime("%Y-%m")}'
        pcls = 'good' if pct >= 100 else ''
        tiles.append(f'<div class="tile {pcls}"><div class="tlabel">{t("Investment recovered","Inversión recuperada")}</div>'
                     f'<div class="tval">{pct:,.0f}%</div>'
                     f'<div class="tsub">{life_sav/1e6:,.2f} / {p["inv"]/1e6:,.2f} M MXN{eta}</div></div>')
    tiles.append(f'<div class="tile flip" id="t_avail"><div class="flipin"><div class="face front">'
                 f'<div class="tlabel">{t("Availability, selected range","Disponibilidad, rango elegido")}'
                 + ti("Share of daylight polling slots (06:00–20:00) in which each configured inverter reported online, averaged over inverters and days. Communication dropouts count as unavailable, so this is a conservative floor - a comms gap looks identical to real downtime until checked. 'Energy at risk' = weather-expected kWh × unavailable share: an upper bound on what those slots could have cost. When availability misses the target but metered energy still met the weather expectation for the same days, the verdict shows REVIEW instead of BREACH: the plant produced through the gap, so it was almost certainly telemetry, not downtime. SLA 98% is an assumed target until per-contract SLAs are loaded. Green ≥ 98%, amber ≥ 95%, red below.",
                      "Fracción de intervalos diurnos (06:00–20:00) en que cada inversor configurado reportó en línea, promediada por inversores y días. Los cortes de comunicación cuentan como no disponible: es un piso conservador - un hueco de comunicación se ve igual que una parada real hasta verificarlo. 'Energía en riesgo' = kWh esperados por clima × fracción no disponible: cota superior de lo que esos intervalos pudieron costar. Si la disponibilidad no llega al objetivo pero la energía medida cumplió la expectativa por clima de esos mismos días, el veredicto muestra REVIEW en vez de BREACH: la planta produjo durante el hueco, así que casi seguro fue telemetría, no una parada. El SLA 98% es un objetivo supuesto hasta cargar los SLA por contrato. Verde ≥ 98%, ámbar ≥ 95%, rojo debajo.")
                 + f'</div><div class="tval" id="r_avail"> - </div>'
                 f'<div class="tsub">SLA {plant_sla*100:.0f}%: <b id="r_sla"> - </b> · '
                 + (t("configured", "configurado") if p.get('sla')
                    else t("assumed target", "objetivo supuesto"))
                 + '</div></div>'
                 f'<div class="face back"><div class="bwhy">{t("why this color","por qué este color")}</div>'
                 f'<div class="twhy" id="r_avwhy"></div></div></div></div>')
    # dedicated loss tile (Tomasz round 3: "maybe it should be a new
    # tile like it used to be in reports before")
    tiles.append(f'<div class="tile" id="t_loss"><div class="tlabel">'
                 f'{t("Est. loss - unavailability","Pérdida est. - indisponibilidad")}'
                 + ti("Upper bound on what the unavailable slots could have cost over the selected range: weather-expected kWh × the unavailable share, day by day, priced at the PPA tariff. Communication gaps count as unavailable, so when the availability verdict says REVIEW the energy actually arrived and the real loss is near zero - this figure is the ceiling, not the bill.",
                      "Cota superior de lo que los intervalos no disponibles pudieron costar en el rango: kWh esperados por clima × la fracción no disponible, día por día, valuada a la tarifa PPA. Los huecos de comunicación cuentan como no disponible, así que cuando el veredicto dice REVIEW la energía sí llegó y la pérdida real es casi cero - esta cifra es el techo, no la factura.")
                 + f'</div><div class="tval" id="r_loss"> - </div>'
                 f'<div class="tsub" id="r_loss_sub">{t("upper bound","cota superior")}</div></div>')
    tiles.append(f'<div class="tile" id="t_dq"><div class="tlabel">{t("Telemetry coverage, selected range","Cobertura de telemetría, rango elegido")}'
                 + ti("Share of selected days with complete inverter telemetry (every inverter reported the full day). A lower value means monitoring gaps - NOT lost revenue: monthly billing is reconciled to vendor lifetime counters at the close and is exact. Coverage tells you how much confidence to put in PR and availability on partial days. Days with no telemetry at all count as zero. Informational - red only when the range holds no data at all.",
                      "Fracción de días del rango con telemetría completa (todos los inversores reportaron todo el día). Un valor bajo significa huecos de monitoreo - NO ingreso perdido: la facturación mensual se concilia con los contadores de vida del fabricante al cierre y es exacta. La cobertura indica cuánta confianza dar al PR y a la disponibilidad en días parciales. Los días sin telemetría cuentan como cero. Informativo - en rojo solo cuando el rango no tiene ningún dato.")
                 + f'</div><div class="tval" id="r_dq"> - </div>'
                 f'<div class="tsub">{t("full-coverage days","días con cobertura completa")}</div></div>')
    if k in epi_days:
        tiles.append(epi_tile(k))
    if k in station_d:
        tiles.append(station_tile(k))
    if k in epi_days and k in soil_rows:
        tiles.append(soiling_tile(k))
    if pr:
        base = p.get('prb') or 0
        prstc = prstc30.get(k)
        # color on the temperature-normalized PR when we have it - a hot
        # month must not paint a healthy plant red (solar director's
        # NL1 July->August case: the whole PR drop was cell temperature)
        pr_for_color = prstc if prstc else pr
        prc = ('good' if pr_for_color >= base else
               'warn' if pr_for_color >= base - 0.05 else 'bad') if base else ''
        if base:
            drift = (base - pr_for_color) * 100
            pr_sub = (t("at/above clean baseline", "en/sobre línea base limpia")
                      if drift <= 0 else
                      f'−{drift:,.1f} pts {t("vs clean baseline (soiling + other losses)","vs línea base limpia (suciedad + otras pérdidas)")}')
            pr_sub = (f'{t("gap on temp-normalized PR vs configured clean baseline","brecha del PR norm. por temperatura vs línea base limpia configurada")}'
                      f' {base*100:,.0f}% · {pr_sub}')    # v395 R6: say which basis the gap uses
        else:
            pr_sub = t("no baseline configured", "sin línea base configurada")
        if prstc:
            pr_sub += (f' · {t("temp-normalized","norm. por temperatura")}'
                       f' {prstc*100:,.1f}%')
        # amber/red must SAY WHY (Tomasz 2026-09-02): name the most
        # likely cause instead of leaving management to guess
        pr_why = ''
        if prc in ('warn', 'bad'):
            cut30 = (dt.date.fromisoformat(asof)
                     - dt.timedelta(days=30)).isoformat()
            avs30 = [v for (kk, d2), v in avail_d.items()
                     if kk == k and d2 > cut30]
            av30 = sum(avs30) / len(avs30) if avs30 else None
            if av30 is not None and av30 < 0.97:
                why = t(f"includes low-availability days (30d avg {av30*100:.0f}%) - outage/comms time depresses PR; see the availability tile",
                        f"incluye días de baja disponibilidad (prom. 30d {av30*100:.0f}%) - el tiempo de paro/comunicación deprime el PR; vea la disponibilidad")
            elif not prstc:
                why = t("no module-temperature data to normalize - hot months read low on the raw figure",
                        "sin datos de temperatura de módulo para normalizar - los meses calurosos leen bajo en la cifra cruda")
            else:
                why = t("sustained deficit vs clean baseline even after temperature - points to soiling or string-level losses; see the inverter table",
                        "déficit sostenido vs línea base limpia aun tras temperatura - apunta a suciedad o pérdidas por string; vea la tabla de inversores")
            pr_why = (f'<div class="face back"><div class="bwhy">'
                      f'{t("why this color","por qué este color")}</div>'
                      f'<div class="twhy">⚠ {why}</div></div>')
        tiles.append(f'<div class="tile flip {prc}{" haswhy" if pr_why else ""}" id="t_pr">'
                     f'<div class="flipin"><div class="face front">'
                     f'<div class="tlabel">{t("Performance ratio, 30d (raw)","Performance ratio, 30d (crudo)")}'
                     + ti("PR = metered energy ÷ (kWp DC × plane-of-array irradiance): how well the plant converts the sun it actually received. Averaged over the last 30 days, so the number moves a little every day as the window rolls. Hot cells depress PR (about −0.7 pts per °C), so the temp-normalized figure (PR at 25 °C cell) is also shown, and the color and drift are judged on it - a hot month is not a fault. Baseline is this plant's clean-state PR from the Plant configuration (editable by admins in Setup → Finance); the gap to it approximates soiling plus other recoverable losses. Green ≥ baseline, amber within 5 pts, red below.",
                          "PR = energía medida ÷ (kWp DC × irradiancia en el plano): qué tan bien la planta convierte el sol que realmente recibió. Promedio de los últimos 30 días: el número se mueve un poco cada día al rodar la ventana. Las celdas calientes deprimen el PR (≈ −0.7 pts por °C), así que también se muestra la cifra normalizada por temperatura (PR a celda de 25 °C), y el color y la deriva se juzgan con ella - un mes caluroso no es una falla. La línea base es el PR en estado limpio de la configuración de planta (editable por administradores en Setup → Finanzas); la brecha contra ella aproxima suciedad más otras pérdidas recuperables. Verde ≥ línea base, ámbar hasta 5 pts, rojo debajo.")
                     + f'</div><div class="tval">{pr*100:,.1f}%</div>'
                     f'<div class="tsub">{pr_sub}</div></div>{pr_why}</div></div>')
    tiles.append('</div>')

    warn = ''
    if stale:
        # v241: a dark plant is an ERROR state, not a footnote - red card,
        # the number of silent days in words (Tetra Pak sat on a neutral
        # page for six weeks)
        silent = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(last_seen.get(k, asof))).days
        warn = (f'<div class="card bad" style="padding:14px 20px;border-color:#f3b9b9;background:#fdeaea;color:#c2554e"><b>'
                f'{t("No data since " + last_seen.get(k, "?") + " - " + str(silent) + " day(s) without any telemetry or energy. Collection for this plant is interrupted - check the site and the vendor portal.", "Sin datos desde " + last_seen.get(k, "?") + " - " + str(silent) + " día(s) sin telemetría ni energía. La captura de datos de esta planta está interrumpida - revise el sitio y el portal del fabricante.")}'
                '</b></div>')

    # Three groups instead of nine loose buttons: the dates you type,
    # the shortcuts that fill them (one segmented control), and - pushed
    # to the far right because it leaves the page - live monitoring.
    # "Last 30 days" and "Full range" are gone: 30 days is what the page
    # already opens on, and the full range is what From/To empty means.
    controls = f'''<div class="controls rangebar noprint">
 <div class="rgroup">
  <label class="sub">{t("From","Desde")} <input type="date" id="d0" class="btn" value="{(dt.date.fromisoformat(asof) - dt.timedelta(days=29)).isoformat()}"></label>
  <label class="sub">{t("To","Hasta")} <input type="date" id="d1" class="btn" value="{asof}"></label>
 </div>
 <div class="rgroup seg">
  <button class="btn" onclick="preset('mtd')">{t("Month to date","Mes en curso")}</button>
  <button class="btn" onclick="preset('prev')">{t("Previous month","Mes anterior")}</button>
  <button class="btn" onclick="preset('ytd')">{t("Year to date","Año en curso")}</button>
 </div>
 <span class="sub rdays"></span>
 <a class="btn live" href="/monitoring/{k.lower()}/">{t("Live monitoring","Monitoreo en vivo")}</a>
</div>'''

    parts = {'controls': controls, 'tiles': ''.join(tiles), 'warn': warn,
             'last_seen': last_seen.get(k, asof), 'is_ppa': is_ppa, 'pr': pr}
    body = []

    rev_leg = ''
    if clist:
        exp_word = t("contract (daily)", "contrato (diario)") if is_ppa else t("expected (daily)", "esperado (diario)")
        rev_leg += f' · <span class="key" style="background:var(--s2)"></span>{exp_word}'
    if xlist:
        rev_leg += (' · <span class="key" style="background:#eab308"></span>'
                    + t("expected from weather (kWp × irradiance × typical PR, self-calibrated)",
                        "esperado por clima (kWp × irradiancia × PR típico, autocalibrado)"))
    if rlist:
        money_word = (t("revenue (right axis)", "ingreso (eje derecho)") if is_ppa
                      else t("savings (right axis)", "ahorro (eje derecho)"))
        rev_leg += f' · <span class="key" style="background:#1e8e3e"></span>{money_word}'
    parts['daily'] = (f'<div class="card"><h2>{t("Daily production - selected range","Producción diaria - rango elegido")}</h2>'
                      f'<p class="note"><span id="d_unit">kWh</span>{rev_leg}</p>'
                      '<div id="dchart"></div></div>')
    body.append(parts['daily'])
    parts['inverters'] = inverter_card(k)
    body.append(parts['inverters'])
    parts['thermal'] = thermal_card(k)
    body.append(parts['thermal'])

    y12, yfl, cur_exp = year_months_with_flags([k], drop_silent=False)
    cml = [contract.get((k, m), {}).get('kwh', 0.0) / 1000.0 for m, _ in y12]
    if not any(cml):
        cml = None
    rml = [round(v * tariff_for(k, m) / 1000.0, 1) for m, v in y12]
    if not any(rml):
        rml = None
    legend = (f'<div class="legend"><span><span class="key" style="background:var(--s1)"></span>'
              f'{t("actual MWh","MWh real")}</span>'
              f'<span><span class="key" style="background:#c9ced4"></span>'
              f'{t("expected MWh","MWh esperado")}</span>')
    if cml:
        base_word = (t("contract baseline", "línea base contractual") if is_ppa
                     else t("expected baseline", "línea base esperada"))
        legend += f'<span><span class="key" style="background:var(--s2)"></span>{base_word}</span>'
    if rml:
        m_word = (t("revenue, k MXN (right axis)", "ingreso, k MXN (eje derecho)") if is_ppa
                  else t("savings, k MXN (right axis)", "ahorro, k MXN (eje derecho)"))
        legend += f'<span><span class="key" style="background:#1e8e3e"></span>{m_word}</span>'
    legend += '</div>'
    parts['monthly'] = (f'<div class="card"><h2>{t("Monthly production","Producción mensual")} · {asof[:4]}</h2>'
                        + legend + monthly_svg(y12, yfl, contract_mwh=cml, revenue_kmxn=rml,
                                               cur_expected_kwh=cur_exp,
                                               money_label='revenue' if is_ppa else 'savings') + '</div>')
    body.append(parts['monthly'])

    vs_lab = 'vs contract' if is_ppa else 'vs expected'
    parts['script'] = ('<script>const D=' + json.dumps(dlist) + ';const E=' + json.dumps(elist)
                + ';const RV=' + (json.dumps(rlist) if rlist else 'null')
                + ';const C=' + (json.dumps(clist) if clist else 'null')
                + ';const X=' + (json.dumps(xlist) if xlist else 'null')
                + ';const AV=' + json.dumps(avmap)
                + ';const CV=' + json.dumps(cvmap)
                + ';const DQ=' + json.dumps(dqmap)
                + f';const VSL="{vs_lab}";const CO2F={co2_factor(None, k)};'
                + ';const CO2Y=' + json.dumps(co2_factors_js(k)) + ';'
                + f'const SLA={plant_sla};const TARIFF={p["tariff"] if is_ppa else 0};'
                + f'const ASOF="{asof}";'
                + 'const CH_L=' + json.dumps({'actual': 'actual', 'contract': 'contract' if is_ppa else 'expected',
                                             'weather': 'expected from weather', 'money': 'revenue' if is_ppa else 'savings'})
                + ';</script>' + PLANT_JS)
    body.append(parts['script'])

    parts['months'] = ''
    if is_ppa or clist or rlist:
        # (the 13-month "Actual vs. contracted" line chart that used to
        # sit here was removed 2026-09-02 - it duplicated the monthly
        # production card directly above and confused readers, and the
        # in-progress month's tiny actual made the actual line nosedive)
        ms = [m for m, _ in mrows][-13:]
        cvals = {m: contract.get((k, m), {}).get('kwh', 0.0) for m in ms}
        avals = {m: monthly_kwh.get((k, m), 0.0) for m in ms}
        rows = []
        ta = tc = trv = 0.0
        av_ms = []
        part_note = ''
        for m in ms[-6:]:
            a, cc = avals.get(m, 0), cvals.get(m, 0)
            # v392 (Arturo's methodology R7): the month at the data edge is
            # compared with its contract prorated to the days with data - the
            # header tile's rule - marked partial, and kept out of the total
            cb, pct, partial = MC.month_vs_contract(m, a, cc, asof)
            tr = tariff_for(k, m)
            avs = [v for (kk, d), v in avail_d.items() if kk == k and d[:7] == m]
            mav = sum(avs) / len(avs) if avs else None
            av_cell = f'{mav*100:,.1f}%' if mav is not None else ' - '
            pct_cell = f'{pct:,.0f}%' if pct is not None else ' - '
            if partial:
                part_note = t(f"{m} is partial: data to {asof}, contract prorated to {int(asof[8:10])} days; left out of the total until the month closes.",
                              f"{m} es parcial: datos al {asof}, contrato prorrateado a {int(asof[8:10])} días; fuera del total hasta el cierre del mes.")
                rows.append(f'<tr class="partial"><td>{m} <span class="sub">{t("partial, to","parcial, al")} {asof[8:10]}</span></td>'
                            f'<td class="num">{a:,.0f}</td><td class="num">{cb:,.0f}</td>'
                            f'<td class="num">{pct_cell}</td><td class="num">{av_cell}</td>'
                            f'<td class="num">{a*tr:,.0f}</td></tr>')
                continue
            if mav is not None:
                av_ms.append(mav)
            ta += a; tc += cc; trv += a * tr
            rows.append(f'<tr><td>{m}</td><td class="num">{a:,.0f}</td><td class="num">{cc:,.0f}</td>'
                        f'<td class="num">{pct_cell}</td><td class="num">{av_cell}</td>'
                        f'<td class="num">{a*tr:,.0f}</td></tr>')
        tav = (f'{sum(av_ms)/len(av_ms)*100:,.1f}%' if av_ms else ' - ')
        tpct = f'{ta/tc*100:,.0f}%' if tc else ' - '
        rows.append(f'<tr><td><b>{t("TOTAL closed months","TOTAL meses cerrados") if part_note else "TOTAL"}</b></td><td class="num"><b>{ta:,.0f}</b></td>'
                    f'<td class="num"><b>{tc:,.0f}</b></td><td class="num"><b>{tpct}</b></td>'
                    f'<td class="num"><b>{tav}</b></td><td class="num"><b>{trv:,.0f}</b></td></tr>')
        ctr_h = t("Contract kWh", "kWh contrato") if is_ppa else t("Expected kWh", "kWh esperado")
        mon_h = t("Revenue MXN", "Ingreso MXN") if is_ppa else t("Savings MXN", "Ahorro MXN")
        parts['months'] = (f'<div class="card"><h2>{t("Last 6 months","Últimos 6 meses")}</h2><table>'
                           f'<tr><th>{t("Month","Mes")}</th><th class="num">{t("Actual kWh","kWh real")}</th>'
                           f'<th class="num">{ctr_h}</th><th class="num">%</th>'
                           f'<th class="num">{t("Availability","Disponibilidad")}</th>'
                           f'<th class="num">{mon_h}</th></tr>'
                           + ''.join(rows) + '</table>'
                           + (f'<p class="note">{part_note}</p>' if part_note else '') + '</div>')
        body.append(parts['months'])

    parts['footer'] = f'<footer>{t("Source: PostgreSQL argia_mont (v1 history + v2 KPI). Revenue is an estimate (energy × tariff), not invoiced amounts.","Fuente: PostgreSQL argia_mont (historia v1 + KPI v2). El ingreso es estimado (energía × tarifa), no facturado.")}</footer>'
    parts['body'] = body
    return parts


def plant_page(k):
    """The old site's plant page - unchanged output, built from plant_parts."""
    p = plants[k]
    parts = plant_parts(k)
    body = [chrome_top(p['customer'], p['customer'],
                       f'{k} · {p["portfolio"]} · {t("data","datos")} → {parts["last_seen"]} · {gen_at}',
                       home='..'), parts['controls'], parts['tiles'], parts['warn']]
    body += parts['body']
    body.append(pdf_bottom())
    body.append(parts['footer'])
    return page(''.join(body), f'{k} - ARGIA')


# ================= page: financial (PPA + LaaS, interactive) =================
def financial_page():
    """The old site's financial page (chrome + financial_body)."""
    body = [chrome_top('Financial Report', 'Reporte Financiero', '', home='..',
                       range_id='hdr_range',
                       right_sub=f'{t("generated","generado")} {gen_at} · '
                                 f'{t("actuals through","reales hasta")} {asof} · '
                                 f'{t("all amounts MXN, sin IVA","todos los montos en MXN, sin IVA")}'),
            financial_body()]
    return page(''.join(body), 'Financial Report - ARGIA')


def financial_body():
    """Everything below the title: range bar, tiles, tables, the range
    engine (v210: shared with the portal). Needs a #hdr_range element
    somewhere on the page."""
    meta_js = json.dumps(assets_meta, ensure_ascii=False)
    atoms_js = json.dumps(atoms, separators=(',', ':'))
    body = []
    body.append(f'''
<div class="controls rangebar noprint">
 <div class="rgroup">
  <label class="sub">{t("From","Desde")} <input type="date" id="d0" class="btn" value="{FIN_D0}"></label>
  <label class="sub">{t("To","Hasta")} <input type="date" id="d1" class="btn" value="{asof}"></label>
 </div>
 <div class="rgroup seg">
  <button class="btn" onclick="preset('mtd')">{t("Month to date","Mes en curso")}</button>
  <button class="btn" onclick="preset('prev')">{t("Previous month","Mes anterior")}</button>
  <button class="btn" onclick="preset('ytd')">{t("Year to date","Año en curso")}</button>
 </div>
 <span class="sub" id="ndays"></span>
 <a class="btn live" href="/invoices/">{t("Invoice annexes","Anexos de facturación")}</a>
</div>
<style>
/* v204: the mailed PDF is this page printed - one A4 page, no exceptions.
   v255: that page is now LANDSCAPE. The per-asset table had nine columns
   (asset, type, expected, actual, O&M, debt service, loan position and both
   DSCRs; eight since v423 dropped O&M) and never fitted the 194mm of A4 portrait at 8mm margins. Nobody
   noticed for months because the two ways of making this PDF disagree about
   overflow: a person pressing Ctrl+P gets Chrome's print dialog, which
   shrinks to fit, while scripts/financial_mail.py renders with
   `chromium --print-to-pdf`, which has NO shrink-to-fit and simply clips.
   So every weekly mail lost debt service, loan position and both DSCR
   columns off the right edge - silently, including the amber covenant
   warnings, which are the whole point of the report. Landscape gives 281mm
   and the table fits at its normal size; the page has always had vertical
   room to spare. Never let this table depend on a print dialog again. */
td.asset{{white-space:nowrap;}}
@media print{{
 @page{{size:A4 landscape;margin:8mm;}}
 /* safety valve: if a tenth column ever arrives, the asset name wraps and
    the report gets taller - it does not silently lose a column. */
 td.asset{{white-space:normal;}}
 #tbl_assets{{width:100%;max-width:100%;}}
 body{{font-size:11px;}}
 .tiles.oneline{{grid-template-columns:repeat(5,minmax(0,1fr))!important;gap:6px;margin:8px 0;}}
 .tile{{padding:6px 8px;}} .thero{{font-size:20px;}} .tlabel{{font-size:10px;}}
 .card{{padding:8px 10px;margin:6px 0;}} .card h2{{font-size:12px;margin:0 0 4px;}}
 td,th{{padding:3px 5px;font-size:10.5px;}} .sub{{font-size:9px;}}
 .badge{{font-size:9px;padding:0 5px;}}
 .audit,.rangebar,.pdfrow,footer{{display:none!important;}}
 tr{{page-break-inside:avoid;}}
}}
</style>
<div class="tiles oneline">
 <div class="tile"><div class="tlabel">{t("Expected revenue","Ingreso esperado")}</div><div class="thero"><span id="k_exp"> - </span> <span class="unit">MXN</span></div></div>
 <div class="tile"><div class="tlabel">{t("Actual revenue","Ingreso real")}</div><div class="thero"><span id="k_act"> - </span> <span class="unit">MXN</span></div></div>
 <div class="tile"><div class="tlabel">{t("Net cash (actual)","Flujo neto (real)")}</div><div class="thero"><span id="k_net"> - </span> <span class="unit">MXN</span></div></div>
 <div class="tile"><div class="tlabel">{t("DSCR expected","DSCR esperado")}</div><div class="thero" id="k_de"> - </div></div>
 <div class="tile"><div class="tlabel">{t("DSCR actual","DSCR real")}</div><div class="thero" id="k_da"> - </div></div>
</div>
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;">
 <div class="card"><h2>{t("Expected - contracted","Esperado - contratado")}</h2><table id="tbl_exp"></table></div>
 <div class="card"><h2>{t("Actual - accrued","Real - devengado")}</h2><table id="tbl_act"></table></div>
</div>
<div class="card"><h2>{t("Per-asset detail","Detalle por activo")}</h2>
 <table id="tbl_assets"></table></div>
<div class="card audit"><details><summary>{t("How these numbers are calculated","Cómo se calculan estos números")}</summary>
<p><b>{t("Revenue (PPA):","Ingreso (PPA):")}</b> {t("measured daily energy × the contract tariff in force THAT month, from the migrated contract table (v1 ContractData). Revenue accrues daily by nature; it is an accrual estimate, never invoiced amounts. No IVA in any figure.","energía diaria medida × la tarifa contractual vigente ESE mes, de la tabla de contratos migrada (v1 ContractData). El ingreso se devenga por día; es un estimado devengado, nunca montos facturados. Ninguna cifra incluye IVA.")}</p>
<p><b>{t("Expected revenue:","Ingreso esperado:")}</b> {t("contracted monthly kWh prorated per day × the same tariff - partial periods prorate by elapsed days.","kWh mensuales contratados prorrateados por día × la misma tarifa - periodos parciales se prorratean por días transcurridos.")}</p>
<p><b>{t("LaaS fees:","Cuotas LaaS:")}</b> {t("monthly fee in native currency from the service contract (contract table, month by month); MXN value = fee × the exchange rate of that month.","cuota mensual en moneda nativa del contrato de servicio (tabla de contratos, mes a mes); valor MXN = cuota × tipo de cambio del mes.")}</p>
<p><b>{t("Debt service:","Servicio de deuda:")}</b> {t("DERIVED as the sum of loan_schedule installments for the period - never a stored per-plant figure. Months up to December 2026: what BanBajio really charged, from the bank movements (v426), and the amounts it announced for the installments due from 28 December. Later months: the scheduled principal plus interest at the rate in BanBajio's December 2026 notices - a projection, the rates are variable. USD loans: the USD payment × the exchange rate of the month. Partial periods prorate by elapsed days. Principal and interest are shown together.","DERIVADO como la suma de las cuotas de loan_schedule del periodo - nunca una cifra almacenada por planta. Meses hasta diciembre 2026: lo que BanBajío realmente cobró, según los movimientos bancarios (v426), y los importes que anunció para las cuotas que vencen desde el 28 de diciembre. Meses posteriores: el capital programado más el interés a la tasa de los avisos de BanBajío de diciembre 2026 - una proyección, las tasas son variables. Créditos USD: el pago en USD × el tipo de cambio del mes. Periodos parciales se prorratean por días. Capital e interés se muestran juntos.")}</p>
<p><b>{t("Loan position:","Posición del crédito:")}</b> {t("bank installment number reached / the bank's total, for every ACTIVE loan in the month of the period's end date, from loan_schedule (completed loans drop out; an asset with two credits shows both, e.g. L1 18/72 · L2 2/72).","número de cuota bancaria alcanzado / total del banco, por cada crédito ACTIVO en el mes de la fecha final del periodo, según loan_schedule (créditos concluidos salen; un activo con dos créditos muestra ambos, p. ej. L1 18/72 · L2 2/72).")}</p>
<p><b>{t("No O&M cost:","Sin costo O&M:")}</b> {t("operating costs are not on this page - the flat per-plant figure used before v423 was a manual setting, not a calculation. Net cash = revenue - bank debt service.","los costos de operación no están en esta página - la cifra fija por planta usada antes de v423 era un ajuste manual, no un cálculo. Flujo neto = ingreso - servicio de deuda bancario.")}</p>
<p><b>DSCR:</b> {t("Σ revenue ÷ Σ debt service for the same period - a debt-weighted aggregate, NOT an average of per-asset ratios (an average would let a small loan's high ratio mask a large loan's shortfall). An asset with no debt has no DSCR.","Σ ingreso ÷ Σ servicio de deuda del mismo periodo - agregado ponderado por deuda, NO un promedio de razones por activo (un promedio dejaría que la razón alta de un crédito pequeño oculte el déficit de uno grande). Un activo sin deuda no tiene DSCR.")}</p>
<p><b>{t("Exchange rate:","Tipo de cambio:")}</b> {t(f"Banxico's official FIX, read automatically every day (v426), last value of {fx_day}. Closed month = the average of its FIX values; current month = the average so far ({asof[:7]}: {xr_m.get(asof[:7], FX_FALLBACK):.4f} MXN/USD); future months = the latest FIX. LaaS fees and USD debt use the same rate.", f"FIX oficial de Banxico, leído automáticamente cada día (v426), último valor del {fx_day}. Mes cerrado = promedio de sus valores FIX; mes en curso = promedio a la fecha ({asof[:7]}: {xr_m.get(asof[:7], FX_FALLBACK):.4f} MXN/USD); meses futuros = último FIX. Las cuotas LaaS y la deuda en USD usan la misma tasa.")}</p>
<p><b>{t("FX position:","Posición cambiaria:")}</b> {usd_share:,.1f}% {t("of portfolio debt service is USD-denominated, matched by USD-indexed LaaS fees at the same rate - net portfolio FX exposure ≈ zero.","del servicio de deuda del portafolio está denominado en USD, cubierto por cuotas LaaS indexadas a USD a la misma tasa - exposición cambiaria neta ≈ cero.")}</p>
<p><b>{t("Pipeline:","Origen de datos:")}</b> {t("PostgreSQL argia_mont on pio06 (v1 history + v2 KPI, migrated 2026-08-25, totals verified against the v1/v2 reconciliation). This page embeds per-day figures computed server-side by the generator; the date picker only sums them - no financial logic runs in the browser.","PostgreSQL argia_mont en pio06 (historia v1 + KPI v2, migrado 2026-08-25, totales verificados contra la conciliación v1/v2). Esta página incluye cifras por día calculadas en el servidor; el selector de fechas solo las suma - ninguna lógica financiera corre en el navegador.")}</p>
</details></div>
{pdf_bottom()}
<script>
const META={meta_js};
const A={atoms_js};
const ASOF="{asof}", FIRST="2024-02-29";
const fmt=n=>n.toLocaleString('en-US',{{maximumFractionDigits:0}});
function pill(v){{const c=v>=1.2?'pill':(v>=1.0?'pill warn':'pill warn');return `<span class="${{c}}">${{(v*100).toFixed(0)}}%</span>`;}}
function compute(){{
 const d0=document.getElementById('d0').value, d1=document.getElementById('d1').value;
 if(!d0||!d1||d0>d1)return;
 const days=Math.round((new Date(d1)-new Date(d0))/864e5)+1;
 document.getElementById('ndays').textContent=days+' d';
 const hr=document.getElementById('hdr_range'); if(hr)hr.textContent=d0+' – '+d1;
 const per={{}};
 for(const k in META) per[k]={{act:0,exp:0,debt:0}};
 for(const a of A){{ if(a[0]>=d0&&a[0]<=d1&&per[a[1]]){{const p=per[a[1]];p.act+=a[2];p.exp+=a[3];p.debt+=a[4];}} }}
 let T={{act:0,exp:0,debt:0}};
 for(const k in per){{T.act+=per[k].act;T.exp+=per[k].exp;T.debt+=per[k].debt;}}
 document.getElementById('k_exp').textContent=fmt(T.exp);
 document.getElementById('k_act').textContent=fmt(T.act);
 document.getElementById('k_net').textContent=fmt(T.act-T.debt);
 document.getElementById('k_de').textContent=T.debt? (100*T.exp/T.debt).toFixed(0)+'%':' - ';
 document.getElementById('k_da').textContent=T.debt? (100*T.act/T.debt).toFixed(0)+'%':' - ';
 const rows=(o,which)=>`
  <tr><th></th><th class="num">MXN</th></tr>
  <tr><td data-en="Revenue" data-es="Ingreso">Revenue</td><td class="num">${{fmt(which==='e'?o.exp:o.act)}}</td></tr>
  <tr><td data-en="Debt service" data-es="Servicio de deuda">Debt service</td><td class="num">(${{fmt(o.debt)}})</td></tr>
  <tr><td><b data-en="Net cash after debt service" data-es="Flujo neto tras deuda">Net cash after debt service</b></td>
      <td class="num"><b>${{fmt((which==='e'?o.exp:o.act)-o.debt)}}</b></td></tr>
  <tr><td data-en="Portfolio DSCR" data-es="DSCR portafolio">Portfolio DSCR</td>
      <td class="num">${{o.debt?pill((which==='e'?o.exp:o.act)/o.debt):' - '}}</td></tr>`;
 document.getElementById('tbl_exp').innerHTML=rows(T,'e');
 document.getElementById('tbl_act').innerHTML=rows(T,'a');
 let h=`<tr><th data-en="Asset" data-es="Activo">Asset</th><th data-en="Type" data-es="Tipo">Type</th>
   <th class="num" data-en="Exp. revenue MXN" data-es="Ingreso esp. MXN">Exp. revenue MXN</th>
   <th class="num" data-en="Actual revenue MXN" data-es="Ingreso real MXN">Actual revenue MXN</th>
   <th class="num" data-en="Debt service MXN" data-es="Serv. deuda MXN">Debt service MXN</th>
   <th class="num" data-en="Loan position" data-es="Posición crédito">Loan</th>
   <th class="num">DSCR exp.</th><th class="num">DSCR act.</th></tr>`;
 const order=Object.keys(per).sort((a,b)=>per[b].act-per[a].act);
 for(const k of order){{const p=per[k],m=META[k];
  if(p.act===0&&p.exp===0&&p.debt===0)continue;
  // plant assets link to their performance report (LaaS has no page)
  // v204: short asset name on one line (the long customer string wrapped
  // to five lines and pushed the PDF onto a second page)
  const shortName=(m.name||k).split(/ PPA| CAPEX| roof| land| LaaS|,|\\(/)[0].trim();
  const nm=m.type==='LaaS'?`<b title="${{m.name}}">${{shortName}}</b>`
   :`<a href="../${{k.toLowerCase()}}/" style="color:inherit" title="${{m.name}}"><b>${{shortName}}</b></a>`;
  h+=`<tr><td class="asset">${{nm}} <span class="sub">${{k}}${{m.kwp?' · '+Math.round(m.kwp)+' kWp':''}}</span></td>
   <td><span class="badge ${{m.type==='LaaS'?'laas':''}}">${{m.type}}</span></td>
   <td class="num">${{fmt(p.exp)}}</td><td class="num">${{fmt(p.act)}}</td>
   <td class="num">${{fmt(p.debt)}}</td>
   <td class="num">${{m.lp[d1.slice(0,7)]||' - '}}</td>
   <td class="num">${{p.debt?pill(p.exp/p.debt):' - '}}</td>
   <td class="num">${{p.debt?pill(p.act/p.debt):' - '}}</td></tr>`;}}
 h+=`<tr><td><b>PORTFOLIO</b></td><td></td><td class="num"><b>${{fmt(T.exp)}}</b></td>
   <td class="num"><b>${{fmt(T.act)}}</b></td>
   <td class="num"><b>${{fmt(T.debt)}}</b></td><td></td>
   <td class="num">${{T.debt?pill(T.exp/T.debt):''}}</td>
   <td class="num">${{T.debt?pill(T.act/T.debt):''}}</td></tr>`;
 document.getElementById('tbl_assets').innerHTML=h;
 try{{const l=localStorage.getItem('argia_lang')||'en';setLang(l);}}catch(e){{}}
}}
function preset(w){{
 const d1=document.getElementById('d1'), d0=document.getElementById('d0');
 const end=new Date(ASOF+'T00:00:00');
 if(w==='mtd'){{d0.value=ASOF.slice(0,8)+'01';d1.value=ASOF;}}
 else if(w==='prev'){{const fd2=x=>x.getFullYear()+'-'+String(x.getMonth()+1).padStart(2,'0')+'-'+String(x.getDate()).padStart(2,'0');
  d0.value=fd2(new Date(end.getFullYear(),end.getMonth()-1,1));
  d1.value=fd2(new Date(end.getFullYear(),end.getMonth(),0));}}
 else if(w==='ytd'){{d0.value=ASOF.slice(0,4)+'-01-01';d1.value=ASOF;}}
 else{{d0.value=FIRST;d1.value=ASOF;}}
 compute();
}}
window.addEventListener('DOMContentLoaded',()=>{{
 // window override via #d0=YYYY-MM-DD&d1=YYYY-MM-DD (or ?d0=&d1=) -
 // the financial mailer prints a chosen period; humans get the default
 let w0='{FIN_D0}', w1=ASOF;   // v281: month to date of the data edge (the HTML inputs carry the same default)
 try{{
  const raw=(location.hash||'').replace(/^#/,'')+'&'+(location.search||'').replace(/^\\?/,'');
  const p=new URLSearchParams(raw);
  const ok=s=>/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(s||'');
  if(ok(p.get('d0')))w0=p.get('d0');
  if(ok(p.get('d1')))w1=p.get('d1');
 }}catch(e){{}}
 document.getElementById('d0').value=w0;
 document.getElementById('d1').value=w1;
 document.getElementById('d0').addEventListener('change',compute);
 document.getElementById('d1').addEventListener('change',compute);
 compute();
}});
</script>''')
    return ''.join(body)


# ================= page: CAPEX overview =================
def capex_index():
    body = [chrome_top('CAPEX Plants - Overview', 'Plantas CAPEX - Resumen',
                       f'{t("data through","datos hasta")} {asof} · {gen_at}', home='..')]
    cap = sum(plants[k]['kwp'] for k in CAPEX)
    tot30 = sum(sum(daily.get((k, (dt.date.fromisoformat(asof) - dt.timedelta(days=i)).isoformat()), 0.0)
                    for i in range(30)) for k in CAPEX)
    body.append(f'''<div class="tiles">
<div class="tile"><div class="tlabel">{t("Plants","Plantas")}</div><div class="tval">{len(CAPEX)}</div></div>
<div class="tile"><div class="tlabel">{t("Capacity","Capacidad")}</div>
 <div class="tval">{cap/1000:,.2f} <span class="unit">MWp DC</span></div></div>
<div class="tile"><div class="tlabel">{t("Production, last 30 days","Producción, últimos 30 días")}</div>
 <div class="tval">{tot30/1000:,.1f} <span class="unit">MWh</span></div></div>
</div>''')
    rows = []
    tkwp = t30sum = tsav = 0.0
    for k in CAPEX:
        p = plants[k]
        l30 = sum(daily.get((k, (dt.date.fromisoformat(asof) - dt.timedelta(days=i)).isoformat()), 0.0)
                  for i in range(30))
        pr = pr30.get(k)
        ls = last_seen.get(k, ' - ')
        status = ('<span class="pill">OK</span>' if ls == asof
                  else f'<span class="pill warn">{t("data ends","datos hasta")} {ls}</span>')
        pr_cell = f'{pr*100:,.1f}%' if pr else ' - '
        sav30 = sum(daily.get((k, d2), 0.0) * tariff_for(k, d2[:7]) for d2 in
                    [(dt.date.fromisoformat(asof) - dt.timedelta(days=i)).isoformat()
                     for i in range(30)])
        sav_cell = f'{sav30:,.0f}' if sav30 else ' - '
        tkwp += p['kwp']; t30sum += l30; tsav += sav30
        rows.append(f'<tr><td><a href="../{k.lower()}/"><b>{k}</b></a><br><span class="sub">'
                    f'{html.escape(p["customer"][:40])}</span></td>'
                    f'<td class="num">{p["kwp"]:,.0f}</td>'
                    f'<td class="num">{l30/1000:,.2f}</td>'
                    f'<td class="num">{sav_cell}</td>'
                    f'<td class="num">{pr_cell}</td>'
                    f'<td>{status}</td></tr>')
    rows.append(f'<tr><td><b>TOTAL</b></td><td class="num"><b>{tkwp:,.0f}</b></td>'
                f'<td class="num"><b>{t30sum/1000:,.2f}</b></td>'
                f'<td class="num"><b>{tsav:,.0f}</b></td>'
                f'<td class="num"> - </td><td></td></tr>')
    body.append(f'<div class="card"><h2>{t("Per plant","Por planta")}</h2><table>'
                f'<tr><th>{t("Plant","Planta")}</th><th class="num">kWp DC</th>'
                f'<th class="num">{t("30d MWh","MWh 30d")}</th>'
                f'<th class="num">{t("30d savings MXN","Ahorro 30d MXN")}</th>'
                f'<th class="num">PR 30d</th>'
                f'<th>{t("Status","Estado")}</th></tr>' + ''.join(rows) + '</table></div>')
    body.append(pdf_bottom())
    body.append(f'<footer>{t("Each plant has a standalone performance page - click its key.","Cada planta tiene su propia página de desempeño - haz clic en su clave.")}</footer>')
    return page(''.join(body), 'CAPEX - ARGIA')


# ================= page: landing (report.argia.com.mx) =================
# Grid emission factor register - LITERAL COPY of argia/core/co2.py,
# because the bundle runs outside the package. test_constants.py keeps
# the two byte-comparable: change one and the test names the other.
# kg CO2e per kWh (= t CO2 per MWh, same number).
CO2_BY_YEAR = {2020: 0.494, 2021: 0.423, 2022: 0.435,
               2023: 0.438, 2024: 0.444}
CO2_PLANT_OVERRIDE = {'MEX1': 0.202}   # SAG - contracted, all years
CO2_T_PER_MWH = CO2_BY_YEAR[max(CO2_BY_YEAR)]   # currently applicable


def co2_factor(year=None, plant_key=None):
    """kg CO2e/kWh for a year and plant. Years outside the table clamp
    to the nearest published one; a contracted plant override wins."""
    if plant_key and plant_key.upper() in CO2_PLANT_OVERRIDE:
        return CO2_PLANT_OVERRIDE[plant_key.upper()]
    if year is None:
        return CO2_T_PER_MWH
    y = int(year)
    lo, hi = min(CO2_BY_YEAR), max(CO2_BY_YEAR)
    return CO2_BY_YEAR[min(max(y, lo), hi)]


def co2_factors_js(plant_key=None):
    """{'2024': 0.444, ...} for the page's range calculator, so a
    multi-year selection is summed per year instead of one scalar."""
    last = max(max(CO2_BY_YEAR), int(asof[:4]) + 1)
    return {str(y): co2_factor(y, plant_key)
            for y in range(min(CO2_BY_YEAR), last + 1)}
HOME_KWH_YR = 2000.0       # avg Mexican household consumption per year, approx.


def landing_page():
    life = sum(monthly_kwh.values())                       # kWh
    fleet_kwp = sum(p['kwp'] for p in plants.values())
    this_m = asof[:7]
    mtd = sum(v for (k2, m2), v in monthly_kwh.items() if m2 == this_m)
    rev_life = sum(a[2] for a in atoms)                    # actual MXN, PPA + LaaS
    # per plant per year - SAG's contracted factor differs, and the
    # published national factor changes year to year (v186)
    co2 = sum(v / 1000.0 * co2_factor(m2[:4], k2)
              for (k2, m2), v in monthly_kwh.items())        # tonnes

    body = [chrome_top('ARGIA - Reports', 'ARGIA - Reportes',
                       f'{len(plants)} {t("plants","plantas")} · 2 LaaS · '
                       f'{t("data","datos")} {first} → {asof} · {gen_at}',
                       show_home=False)]
    body.append(f'''<div class="tiles oneline">
<div class="tile"><div class="tlabel">{t("Clean energy generated","Energía limpia generada")}</div>
 <div class="thero">{life/1e6:,.2f} <span class="unit">GWh</span></div>
 <div class="tsub">{first} → {asof}</div></div>
<div class="tile"><div class="tlabel">{t("CO2 avoided","CO2 evitado")}</div>
 <div class="thero">{co2:,.0f} <span class="unit">t</span></div>
 <div class="tsub">{t("grid factor by year","factor de red por año")} · {CO2_T_PER_MWH} tCO2/MWh {t("current","actual")}</div></div>
<div class="tile"><div class="tlabel">{t("Revenue generated","Ingreso generado")}</div>
 <div class="thero">{rev_life/1e6:,.1f} <span class="unit">M MXN</span></div>
 <div class="tsub">PPA + LaaS · {t("accrued","devengado")}</div></div>
<div class="tile"><div class="tlabel">{t("Fleet capacity","Capacidad instalada")}</div>
 <div class="tval">{fleet_kwp/1000:,.2f} <span class="unit">MWp DC</span></div>
 <div class="tsub">6 PPA · 4 CAPEX · 2 LaaS</div></div>
<div class="tile"><div class="tlabel">{t("Last month","Mes anterior") if FM.month_complete(asof) else t("This month","Este mes")}</div>
 <div class="tval">{mtd/1000:,.0f} <span class="unit">MWh</span></div>
 <div class="tsub">{(this_m + " · " + t("complete","completo")) if FM.month_complete(asof) else (this_m + " → " + asof[8:])}</div></div>
</div>''')
    y12, yfl, fleet_cur_exp = year_months_with_flags(list(plants))
    body.append(f'<div class="card"><h2>{t("Monthly production - whole fleet","Producción mensual - flota completa")} · {asof[:4]}</h2>'
                f'<p class="note">MWh · <span style="color:#9aa1a8">&#9632;</span> {t("grey = expected (contract / prior year); current month: actual over expected","gris = esperado (contrato / año anterior); mes en curso: real sobre esperado")}</p>'
                + columns_svg(y12, 'MWh', scale=1000.0, show_values=True, month_names=True,
                              flags=yfl, cur_expected=fleet_cur_exp)
                + '</div>')
    ic_fin = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round">'
              '<path d="M3 21h18M6 21V10M11 21V4M16 21v-8M21 21V7"/></svg>')
    ic_cap = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M3 21V9l6 4V9l6 4V5h6v16H3z"/></svg>')
    ic_map = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 1 1 16 0Z"/>'
              '<circle cx="12" cy="10" r="3"/></svg>')
    ic_set = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.6 1.6 0 0 0 .32 1.76l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.6 1.6 0 0 0-1.76-.32 1.6 1.6 0 0 0-.97 1.47V21a2 2 0 1 1-4 0v-.09a1.6 1.6 0 0 0-1.05-1.47 1.6 1.6 0 0 0-1.76.32l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.6 1.6 0 0 0 .32-1.76 1.6 1.6 0 0 0-1.47-.97H3a2 2 0 1 1 0-4h.09a1.6 1.6 0 0 0 1.47-1.05 1.6 1.6 0 0 0-.32-1.76l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.6 1.6 0 0 0 1.76.32h.01A1.6 1.6 0 0 0 9.8 4.1V4a2 2 0 1 1 4 0v.09a1.6 1.6 0 0 0 .97 1.47 1.6 1.6 0 0 0 1.76-.32l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.6 1.6 0 0 0-.32 1.76v.01c.26.6.85.99 1.5.99H21a2 2 0 1 1 0 4h-.09a1.6 1.6 0 0 0-1.47.97z"/></svg>')
    ic_cfe = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M13 2L4 14h6l-1 8 9-12h-6l1-8z"/></svg>')
    ic_mon = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M3 12h4l2-6 4 12 2-6h6"/></svg>')
    body.append(f'<h1 class="sect">{t("Reports","Reportes")}</h1>')
    # a receipt-ish document icon for the invoice annexes
    ic_inv = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8"'
              ' stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0'
              ' 0 0 2-2V8z"/><path d="M14 2v6h6"/>'
              '<path d="M8 13h8M8 17h5"/></svg>')
    # a speech bubble for the assistant
    ic_ask = ('<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8"'
              ' stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M21 12a8 8 0 0 1-8 8H8l-5 3 1.5-4.5A8 8 0 1 1 21 12z"/>'
              '<path d="M9 12h6M9 9h6"/></svg>')
    body.append(f'''<div class="nav navbig">
<a href="financial/">{ic_fin}<span class="nb"><b>{t("Financial Report","Reporte Financiero")}</b>
 <span>{t("PPA + LaaS · revenue, debt service, DSCR","PPA + LaaS · ingreso, deuda, DSCR")}</span></span></a>
<a href="invoices/">{ic_inv}<span class="nb"><b>{t("Invoice Annexes","Anexos de Facturación")}</b>
 <span>{t("monthly PPA annex per plant · PDF download","anexo PPA mensual por planta · descarga PDF")}</span></span></a>
<a href="capex/">{ic_cap}<span class="nb"><b>{t("CAPEX Plants - Overview","Plantas CAPEX - Resumen")}</b>
 <span>{t("portfolio overview + status","resumen del portafolio + estado")}</span></span></a>
<a href="monitoring/">{ic_mon}<span class="nb"><b>{t("Live Monitoring","Monitoreo en Vivo")}</b>
 <span>{t("5-minute fleet view · inverters · reconciliation","vista de flota cada 5 min · inversores · conciliación")}</span></span></a>
<a href="ask/" class="askonly">{ic_ask}<span class="nb"><b>{t("Ask ARGIA","Pregunta a ARGIA")}</b>
 <span>{t("questions over the monitoring data · phase 0","preguntas sobre los datos de monitoreo · fase 0")}</span></span></a>
</div>''')
    body.append(f'<h1 class="sect" style="margin-top:14px">{t("Plant performance","Desempeño por planta")}</h1>')
    import re as _re
    cards = []
    for k in PPA + CAPEX:
        p = plants[k]
        name, logo = CLIENT_LOGOS.get(k, (p['customer'][:30], ''))
        img = (f'<img src="{logo}" alt="{html.escape(name)}" class="clogo">' if logo else '')
        locm = _re.search(r'\(([^)]+)\)', p['customer'])
        loc = locm.group(1) if locm else ''
        cards.append(f'<a href="{k.lower()}/" class="pcard">{img}'
                     f'<b>{html.escape(name)}</b>'
                     f'<span>{p["kwp"]:,.0f} kWp DC{(" · " + html.escape(loc)) if loc else ""}</span>'
                     f'<span>{k} · {p["portfolio"]}</span></a>')
    body.append('<div class="nav">' + ''.join(cards) + '</div>')
    body.append(f'''<div class="card audit"><details><summary>{t("How these numbers are calculated","Cómo se calculan estos números")}</summary>
<p><b>{t("Clean energy:","Energía limpia:")}</b> {t("sum of measured daily production of all 10 plants (PostgreSQL argia_mont: v1 history 2024-02-29 → 2026-06-30 + v2 KPI from 2026-07-01; totals verified against the v1/v2 reconciliation).","suma de la producción diaria medida de las 10 plantas (PostgreSQL argia_mont: historia v1 2024-02-29 → 2026-06-30 + KPI v2 desde 2026-07-01; totales verificados contra la conciliación v1/v2).")}</p>
<p><b>{t("CO2 avoided:","CO2 evitado:")}</b> {t(f"energy × the official Mexican grid emission factor (SEMARNAT/CRE) for the year the energy was produced - {CO2_T_PER_MWH} tCO2/MWh from 2024 onward, lower in earlier years - except where a customer contracted a different factor. An estimate of displaced grid generation.", f"energía × el factor de emisión oficial de la red mexicana (SEMARNAT/CRE) del año en que se produjo - {CO2_T_PER_MWH} tCO2/MWh desde 2024, menor en años anteriores - salvo donde el cliente contrató un factor distinto. Estimación de generación de red desplazada.")}</p>
<p><b>{t("Revenue generated:","Ingreso generado:")}</b> {t("accrued PPA revenue (measured energy × contract tariff of each month) + LaaS fees at the loan-schedule FX of each month. An accrual estimate, not invoiced amounts; no IVA.","ingreso PPA devengado (energía medida × tarifa contractual de cada mes) + cuotas LaaS al tipo de cambio mensual de la tabla del crédito. Estimado devengado, no facturado; sin IVA.")}</p>
<p>{t("Access is restricted to authorized ARGIA users. Data through","Acceso restringido a usuarios autorizados de ARGIA. Datos hasta")} {asof}.</p>
</details></div>''')
    # CFE freshness: the lightning goes CFE-yellow when scraped
    # (portal-verified) rates cover the current month - and it GLOWS
    # only when the whole pipeline is healthy too (fresh Pi heartbeat,
    # probe ok, nothing rejected). Yellow-but-not-glowing = rates are
    # current but the pipeline needs a look (v179, Tomasz 2026-09-03).
    cfe_cov = ''
    try:
        # a month counts as verified only when ALL 10 scrapeable
        # tariffs are in (partial loads must not turn the tile yellow)
        _rows = q("SELECT month::text FROM cfe_tariff"
                  " WHERE source='cfe_scrape' GROUP BY month"
                  " HAVING count(DISTINCT tariff_code) >= 10"
                  " ORDER BY month DESC LIMIT 1;")
        cfe_cov = _rows[0][0] if _rows and _rows[0] else ''
    except Exception:
        cfe_cov = ''
    cfe_fresh = bool(cfe_cov) and cfe_cov[:7] >= asof[:7]
    cfe_healthy = False
    try:
        _st = q("SELECT (now() - heartbeat_ts) < interval '48 hours',"
                " coalesce(probe_status,''),"
                " coalesce(last_csv_result,'')"
                " FROM cfe_pipeline_status WHERE id = 1;")
        if _st and len(_st[0]) >= 3:
            cfe_healthy = (_st[0][0] == 't'
                           and _st[0][1] == 'ok'
                           and _st[0][2] != 'rejected')
    except Exception:
        cfe_healthy = False
    if cfe_fresh and cfe_healthy:
        cfe_style = (' style="color:#e3a008;text-shadow:0 0 9px'
                     ' rgba(227,160,8,.75),0 0 2px rgba(227,160,8,.9)"')
    elif cfe_fresh:
        cfe_style = ' style="color:#e3a008"'
    else:
        cfe_style = ''
    # plain text: title attributes cannot carry the t() span markup
    if cfe_fresh and cfe_healthy:
        cfe_title = (f'CFE rates verified through {cfe_cov[:7]},'
                     ' pipeline healthy · Tarifas verificadas hasta'
                     f' {cfe_cov[:7]}, sistema al día')
    elif cfe_fresh:
        cfe_title = (f'CFE rates verified through {cfe_cov[:7]}, but the'
                     ' update pipeline needs attention · Tarifas'
                     f' verificadas hasta {cfe_cov[:7]}, pero el sistema'
                     ' de actualización requiere atención')
    else:
        cfe_title = ('CFE rates not yet verified for the current month · '
                     'Tarifas aún no verificadas para el mes actual')
    # No account link down here: the identity chip at the top right is
    # the single entry point to /account/ (user feedback 2026-08-28).
    body.append(f'''<div class="flinks">
<a href="setup/" class="adminonly">{ic_set}{t("Setup","Configuración")}</a>
<a href="invoices/">{ic_inv}{t("Invoice annexes","Anexos de facturación")}</a>
<a href="portfolio/">{ic_map}{t("Portfolio map","Mapa del portafolio")}</a>
<a href="cfe/"{cfe_style} title="{cfe_title}">{ic_cfe}{t("CFE Tariffs","Tarifas CFE")}</a>
</div>''')
    body.append(pdf_bottom())
    return page(''.join(body), 'ARGIA - Reports')


# ================= write =================
def write(rel, content):
    p = os.path.join(OUTROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(plain(content))                     # v262
    os.chmod(p, 0o644)
    print(f'  {rel:24} {len(content):>8,} B')

print(f'generating into {OUTROOT} (asof {asof})')
def logged_out_page():
    """Shown after /logout has already deleted the session row.

    Until v153 this page had to apologise: under HTTP Basic there was
    no session to end and the browser re-sent the password on the next
    click, so the honest advice was "close all your windows".  With a
    server-side session that is over - the sign-out has happened before
    this page renders, and the only thing left to offer is the way back
    in.
    """
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex,nofollow">'
            '<title>Signed out - ARGIA</title>'
            f'<style>{STYLE}</style></head><body><div class="wrap" style="max-width:520px;'
            'text-align:center;padding-top:80px">'
            f'{LOGO}<h1 style="margin:26px 0 10px">'
            'You are signed out / Sesi\u00f3n cerrada</h1>'
            '<p class="sub">Your session has ended on the server. Nobody '
            'can continue as you from this browser.<br><br>'
            'Su sesi\u00f3n ha terminado en el servidor. Nadie puede '
            'continuar con su cuenta desde este navegador.</p>'
            '<p style="margin-top:24px"><a class="btn" href="/login">'
            'Sign in again / Volver a entrar</a></p></div></body></html>')


def no_access_page():
    """Body nginx serves with any 401 - i.e. what you see after
    cancelling the browser's sign-in box. Without it you landed on
    the bare 'Authorization Required' wall with no way back."""
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex,nofollow">'
            '<meta http-equiv="refresh" content="6;url=/">'
            '<title>No access - ARGIA</title>'
            f'<style>{STYLE}</style></head><body><div class="wrap" '
            'style="max-width:520px;text-align:center;padding-top:80px">'
            f'{LOGO}<h1 style="margin:26px 0 10px">No access / Sin acceso</h1>'
            '<p class="sub">This part of the site is not open to your '
            'account, or no password was entered. Taking you back to the '
            'reports…<br><br>'
            'Esta sección no está disponible para su cuenta, o no se '
            'introdujo una contraseña. Volviendo a los reportes…</p>'
            '<p style="margin-top:24px"><a class="btn" href="/">Back to '
            'reports / Volver a reportes</a></p></div></body></html>')


def main():
    write('index.html', landing_page())
    write('logged-out.html', logged_out_page())
    write('no-access.html', no_access_page())
    write('financial/index.html', financial_page())
    write('capex/index.html', capex_index())
    for k in PPA + CAPEX:
        write(f'{k.lower()}/index.html', plant_page(k))
    print('DONE')


if __name__ == '__main__':      # v208: portal_gen imports the data + helpers
    main()
