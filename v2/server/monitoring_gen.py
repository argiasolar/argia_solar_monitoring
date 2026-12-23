#!/usr/bin/env python3
"""Generate the ARGIA live monitoring portal - monitoring.argia.com.mx.

v109: day archive pages + date picker, PPA cumulative tiles + gauge,
data-completeness banners, maintenance badge, invoice-gate column.
Static regeneration from PostgreSQL every 5 minutes.

Pages:
  /monitoring/                 fleet overview (PPA / CAPEX sections)
  /monitoring/<key>/           per-plant, TODAY (live)
  /monitoring/<key>/d/<date>.html   per-plant, one archived day
  /monitoring/ppa/             all-PPA live + month-to-date + gauge
  /monitoring/recon/           reconciliation board (invoice gate)

Run:  python3 monitoring_gen.py [outroot]
Deploy: repo v2/server/ -> cp to /opt/argia/bundle/ after each pull.
"""
import datetime as dt
import html
import os
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from argia_logo import LOGO_ALT, LOGO_URI
from plain_text import plain                       # v262: no em dash leaves a page

# fault-code catalog from the repo checkout (documented vendor states)
sys.path.insert(0, '/root/argia_v2/v2')
# v302: a reading that only repeats the inverter's last values (logger
# offline, the vendor cloud answering with stale data) is not live data
from argia.telemetry.fresh import not_repeat, repeat_cte   # noqa: E402
from argia.analytics.acute import zero_while_producing     # noqa: E402  (v366)
# v372: the HelioScope as-connected designs (server-only file) are the INTERNAL expectation of the PPA
# plants on these pages; never on the demo instance; the checkout missing it changes nothing
try:
    from argia.kpi import design_model as _DM
    DESIGNS = {} if os.environ.get('ARGIA_INSTANCE') == 'demo' else _DM.load()
except Exception:                                     # noqa: BLE001
    _DM, DESIGNS = None, {}


def design_expected(pk, day, irr, stored):
    """The design for the measured sun when the plant has one, else the stored expected (v372)."""
    if not DESIGNS or _DM is None:
        return stored
    return _DM.internal_expected(DESIGNS, pk, day, irr, stored)[0]


try:
    from argia.alerts.fault_catalog import explain_fault, is_normal_state
except Exception:                                     # noqa: BLE001
    def explain_fault(vendor, raw):
        return raw or None

    def is_normal_state(vendor, raw):
        return (raw or '').strip() in ('', '0')

# v225: names first, codes as detail - on the portal too (Tomasz). The
# naming layer of the mails (argia/alerts/naming.py); a codes-only
# fallback keeps the page rendering without the checkout.
try:
    from argia.alerts import naming as _naming
except Exception:                                     # noqa: BLE001
    _naming = None

# Grid emission factor register (argia/core/co2.py). The fallback keeps
# the page rendering if the checkout is missing; test_constants.py pins
# the fallback numbers to the canonical table.
try:
    from argia.core.co2 import factor as co2_factor
except Exception:                                     # noqa: BLE001
    _CO2_BY_YEAR = {2020: 0.494, 2021: 0.423, 2022: 0.435,
                    2023: 0.438, 2024: 0.444}
    _CO2_OVERRIDE = {'MEX1': 0.202}

    def co2_factor(year=None, plant_key=None):
        if plant_key and str(plant_key).upper() in _CO2_OVERRIDE:
            return _CO2_OVERRIDE[str(plant_key).upper()]
        if year is None:
            return _CO2_BY_YEAR[max(_CO2_BY_YEAR)]
        lo, hi = min(_CO2_BY_YEAR), max(_CO2_BY_YEAR)
        return _CO2_BY_YEAR[min(max(int(year), lo), hi)]

OUTROOT = sys.argv[1] if len(sys.argv) > 1 else '/www/hosting/portal.argia.com.mx/www'   # v214: the portal root
MX = ZoneInfo('America/Mexico_City')
STALE_MIN = 30
WINDOW = (6, 20)
DAY_PAGES = 30          # how many past days get an archive page
# Everything lives on ONE host now (report.argia.com.mx): reports at
# the root, live monitoring under /monitoring/. One basic-auth prompt
# instead of two - browsers cache credentials per hostname, so two
# hostnames could never share a login. monitoring.argia.com.mx 301s
# here. BASE prefixes every monitoring link; REPORT_BASE is now
# same-origin, so the per-plant "Open report" button needs no host.
BASE = os.environ.get('ARGIA_MON_BASE', '/monitoring')
REPORT_BASE = os.environ.get('ARGIA_REPORT_BASE', '')


def q(sql):
    r = subprocess.run(['runuser', '-u', 'postgres', '--', 'psql', '-d',
                        'argia_mont', '-t', '-A', '-F', '\t', '-c', sql],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-500:])
    return [ln.split('\t') for ln in r.stdout.splitlines() if ln.strip()]


def f(s):
    try:
        return float(s) if s not in ('', None) else None
    except ValueError:
        return None


def esc(s):
    return html.escape(str(s), quote=True)


NOW_MX = dt.datetime.now(MX)
TODAY = NOW_MX.date().isoformat()
MX_D = "(ts_utc AT TIME ZONE 'America/Mexico_City')::date"
MX_H = "extract(hour FROM ts_utc AT TIME ZONE 'America/Mexico_City')::int"

# ---------------------------------------------------------------- plants
PLANTS = {}
for r in q("SELECT plant_key, customer, brand, kwp_dc, coalesce(portfolio,''),"
           " active, pr_baseline FROM plant ORDER BY plant_key;"):
    if len(r) >= 7 and r[5] == 't':
        PLANTS[r[0]] = {'customer': r[1], 'brand': r[2], 'kwp': f(r[3]) or 0,
                        'portfolio': r[4], 'pr': f(r[6]) or 0.80}

# ------------------------------------------- reference links + photos
# Public reference pages on argia.com.mx. NL1 and QRO1 have no page on
# the website, so their references are the official PDF sheets, hosted
# under /monitoring/assets/refs/ (repo v2/server/assets/refs/, both
# languages). TAM1 (Ryder) joined in v177.3. A missing entry simply
# renders without the link/photo, never a broken one.
# v236 (Tomasz): the button follows the interface language - the table
# holds the ES address, ref_link() derives the EN one (/en/ pages and
# _EN.pdf sheets all exist, checked 2026-09-07) and the anchor carries
# both so portal_chrome.setLang can swap the href.
REF_LINKS = {
    'NL1': '/monitoring/assets/refs/'
           'ARGIA_SOLAR_ref_Plastic_Omnium_ES.pdf',
    'QRO1': '/monitoring/assets/refs/'
            'ARGIA_SOLAR_ref_Tetra_Pak_ES.pdf',
    'TAM1': '/monitoring/assets/refs/'
            'ARGIA_ref_Ryder_Nuevo_Laredo_ES.pdf',
    # v328: Teneria Panamericana and Holiday Inn Quijote, both languages
    'GTO3': '/monitoring/assets/refs/'
            'ARGIA_ref_Teneria_Panamericana_Leon_ES.pdf',
    'SLP3': '/monitoring/assets/refs/'
            'ARGIA_ref_Holiday_Inn_Quijote_SLP_ES.pdf',
    'GTO1': 'https://argia.com.mx/es/references/-guanajuato-taigene',
    'GTO2': 'https://argia.com.mx/es/references/'
            '-san-miguel-de-allende-hirschmann-automotive',
    'MEX1': 'https://argia.com.mx/es/references/-san-pedro-sag-mexico',
    'MEX2': 'https://argia.com.mx/es/references/-cdmx-vitalmex',
    'MEX3': 'https://argia.com.mx/es/references/'
            '-tlalnepantla-service-management-solutions',
    'NL2': 'https://argia.com.mx/es/references/-monterrey-budenheim',
    'SLP1': 'https://argia.com.mx/es/references/coyoacan',
    'SLP2': 'https://argia.com.mx/es/references/holiday-inn',
}



def ref_link(pk, lang='en'):
    """The reference address in one language ('' when the plant has none)."""
    es = REF_LINKS.get(pk, '')
    if not es or lang == 'es':
        return es
    return es.replace('/es/references/', '/en/references/').replace('_ES.pdf', '_EN.pdf')


def ref_button(pk):
    """The '⧉ Reference ↗' button, both addresses aboard (EN shown first -
    the portal's default language); '' without a reference."""
    en, es = ref_link(pk, 'en'), ref_link(pk, 'es')
    if not es:
        return ''
    return (f'<a class="btn" href="{en}" data-href-en="{en}" data-href-es="{es}" target="_blank" rel="noopener" '
            'title="Project reference on argia.com.mx" '
            'data-en="⧉ Reference ↗" data-es="⧉ Referencia ↗">'
            '⧉ Reference ↗</a>')


# Vendor monitoring portals - clicking an inverter Status pill opens the
# brand's own portal in a new tab (login is the vendor's, not ours).
VENDOR_PORTAL = {
    'GROWATT': 'https://server.growatt.com/',
    'HUAWEI': 'https://la5.fusionsolar.huawei.com/'
              'pvmswebsite/login/build/index.html',
    'SOLAREDGE': 'https://monitoring.solaredge.com/mfe/auth/',
}


def photo_uri(pk, thumb=False):
    """Site photo (fetched once from the reference page into
    assets/<pk>.jpg in the web root; <pk>_t.jpg is the ~520px thumbnail
    for fleet tiles). Missing file -> None; every page must render fine
    without it."""
    name = f'{pk.lower()}_t.jpg' if thumb else f'{pk.lower()}.jpg'
    p = os.path.join(OUTROOT, 'monitoring', 'assets', name)
    if os.path.exists(p):
        return f'{BASE}/assets/{name}'
    if thumb:                       # thumbnail missing -> try the full one
        return photo_uri(pk, thumb=False)
    return None


# configured ACTIVE inverters - the honest denominator. Counting only
# inverters that answer hides a dead one inside a green plant (GTO2
# Inverter 2, found 2026-08-26).
CONFIG_INV = {}   # plant -> [(sn, label, rated_kw)]
for r in q("SELECT plant_key, inverter_sn,"
           " coalesce(inverter_label, inverter_sn), rated_kw"
           " FROM inverter WHERE active ORDER BY 1, 3;"):
    if len(r) >= 4:
        CONFIG_INV.setdefault(r[0], []).append((r[1], r[2], f(r[3])))

NAMES = (_naming.names_from_rows([(pk, m['customer']) for pk, m in PLANTS.items()],
                                 [(pk, sn, lab) for pk, lst in CONFIG_INV.items() for sn, lab, _r in lst])
         if _naming else None)
_SEV_TAG = re.compile(r"\s*\[(?:CRITICAL|WARNING|INFO)\]\s*$")


def alert_phrase(metric):
    """'inverter_temp_high' -> 'inverter running hot' (codes without the layer)."""
    return _naming.phrase(metric) if _naming else (metric or '').replace('_', ' ')


def alert_text(msg, pk, sn):
    """The ledger message for people: no 'PK SN: ' prefix, no trailing
    '[SEVERITY]' (the pill says it), plant codes as names, serials as labels."""
    txt = _SEV_TAG.sub('', msg or '')
    if NAMES is None:
        return txt
    return NAMES.text(re.sub(r"^\[[A-Z0-9]{3,6}\]\s*", '', txt), pk, sn)


def inverter_name(pk, sn):
    """Text: 'Inverter 3 (JGMAE65009)' - label and serial, always (v230)."""
    return NAMES.inverter(pk, sn) if (NAMES and sn) else (sn or 'plant')


def inverter_html(pk, sn):
    """Pages: 'Inverter 3 <span class="sn">JGMAE65009</span>' (escaped)."""
    return NAMES.inverter_html(pk, sn) if (NAMES and sn) else esc(sn or 'plant')


def inverter_sort(pk, sn):
    """'Inverter 10' after 'Inverter 2'; unlabelled units last, by serial."""
    lab = NAMES.inverter_short(pk, sn) if NAMES else (sn or '')
    m = re.search(r'(\d+)\s*$', lab)
    return (0, int(m.group(1)), sn) if (m and not lab.startswith('inverter ')) else (1, 0, sn or '')


# Dates with REAL collection (newest first, capped). Vendors sometimes
# return rows carrying stale timestamps, which would create hollow
# archive days - a real fleet collection day has hundreds of rows.
DATES = [r[0] for r in q(
    f"SELECT {MX_D} AS d FROM telemetry GROUP BY 1"
    " HAVING count(*) >= 60 ORDER BY d DESC "
    f"LIMIT {DAY_PAGES};") if r and r[0]]
FIRST_DATE = DATES[-1] if DATES else TODAY

# ---------------------------------------------- v202: temperature + peers
# The GCS dashboard (dashboard_html) always showed the DAY-PEAK inverter
# temperature with amber >= 65 / red >= 75 and a per-kW peer comparison;
# the portal only showed the latest sample. Tomasz 2026-09-05: "inverter
# temperatures ... not on new dashboards", "peer inverter comparisons".
TEMP_WARN_C, TEMP_CRIT_C = 65.0, 75.0     # = argia.analytics.acute
PEER_WARN, PEER_CRIT = 0.85, 0.70         # = inverter_relative thresholds


def temp_class(t):
    """'' | 'warn' | 'bad' for a temperature (None -> ''). Pure."""
    if t is None:
        return ''
    return 'bad' if t >= TEMP_CRIT_C else ('warn' if t >= TEMP_WARN_C else '')


def peer_ratios(etoday_by_sn, rated_by_sn):
    """{sn: ratio} - each inverter's kWh per rated kW against the MEDIAN
    of its producing peers (leave-one-out), the inverter_relative rule.
    Needs >= 1 producing peer (a two-inverter plant compares against its
    sibling, like the alert rule) and a rating for every unit compared;
    unrated units are skipped, an unrated peer is left out of the pool.
    Pure."""
    perkw = {sn: e / rated_by_sn[sn] for sn, e in etoday_by_sn.items()
             if e is not None and rated_by_sn.get(sn) and e > 0}
    out = {}
    for sn in etoday_by_sn:
        if sn not in rated_by_sn or not rated_by_sn[sn]:
            continue
        peers = sorted(v for k, v in perkw.items() if k != sn)
        if len(peers) < 1:
            continue
        mid = len(peers) // 2
        med = peers[mid] if len(peers) % 2 else (peers[mid - 1] + peers[mid]) / 2
        if med <= 0:
            continue
        mine = (etoday_by_sn[sn] or 0.0) / rated_by_sn[sn]
        out[sn] = mine / med
    return out


def peer_class(r):
    if r is None:
        return ''
    return 'bad' if r < PEER_CRIT else ('warn' if r < PEER_WARN else '')


RATED = {pk: {sn: rated for sn, _l, rated in lst} for pk, lst in CONFIG_INV.items()}

PEAK_T = {}   # date -> plant -> sn -> day-peak temperature
for r in q(f"SELECT {MX_D}, plant_key, inverter_sn, max(temperature_c)"
           " FROM telemetry WHERE temperature_c IS NOT NULL"
           " AND ts_utc > now() - interval '32 days' GROUP BY 1, 2, 3;"):
    if len(r) >= 4 and f(r[3]) is not None:
        PEAK_T.setdefault(r[0], {}).setdefault(r[1], {})[r[2]] = f(r[3])

# open alerts from the ledger (the same records the daily PDF lists);
# the digest row is a mail vehicle, not an issue
ALERTS_OPEN = {}   # plant -> [dict]
for r in q("SELECT plant_key, coalesce(inverter_sn,''), metric, severity,"
           " left(opened_utc, 10), message, alert_key FROM alert_ledger"
           " WHERE state = 'OPEN' AND metric <> 'daily_digest'"
           " ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END,"
           " opened_utc;"):
    if len(r) >= 7:
        ALERTS_OPEN.setdefault(r[0], []).append({
            'sn': r[1], 'metric': r[2], 'sev': r[3], 'since': r[4],
            'msg': r[5], 'key': r[6]})

# v226: the maintenance ticket behind an alert (open tickets only) -
# {alert_key: (number, status)}; empty before the first ticket exists
# v383: open tickets per plant, so the string / inverter views show the ticket that
# already covers an input instead of offering a second one (argia.maintenance.ticket_links)
try:
    from argia.maintenance import ticket_links as TL
except Exception:                                     # noqa: BLE001
    TL = None
OPEN_TICKETS = []                                     # [(number, plant_key, inverter_sn, title)]
if TL is not None:
    try:
        OPEN_TICKETS = [tuple(r[:4]) for r in q(TL.OPEN_SQL) if len(r) >= 4]
    except RuntimeError:                              # no ticket table yet
        OPEN_TICKETS = []


def tickets_on(pk):
    """Ticket buttons only on internal plant pages: PPA plants (CAPEX owners see their own page)."""
    return TL is not None and PLANTS.get(pk, {}).get('portfolio') == 'PPA'


TICKET_BY_ALERT = {}
try:
    for r in q("SELECT a.alert_key, t.number, t.status FROM ticket_alert a JOIN ticket t ON t.id = a.ticket_id"
               " WHERE t.status IN ('NEW','IN_PROGRESS','WAITING','VERIFICATION');"):
        if len(r) >= 3:
            TICKET_BY_ALERT[r[0]] = (r[1], r[2])
except RuntimeError:
    pass


# ------------------------------------------------- per-date aggregates
# Latest USABLE sample per inverter per date (empty vendor replies are
# data gaps, not outages - see 2026-08-26 MEX1 incident).
LATEST = {}   # date -> plant -> [inverter dict]
REP33 = repeat_cte("now() - interval '33 days'")     # v302: one day more than the rows read
for r in q(f"WITH {REP33}"
           " SELECT DISTINCT ON (d, plant_key, inverter_sn) * FROM ("
           f" SELECT {MX_D} AS d, plant_key, inverter_sn,"
           "  coalesce(inverter_label, inverter_sn) AS label, status,"
           "  power_w, etoday_kwh, temperature_c,"
           "  coalesce(fault_code::text,'') AS fault,"
           "  to_char(ts_utc AT TIME ZONE 'America/Mexico_City',"
           "   'HH24:MI') AS mx,"
           "  extract(epoch FROM now() - ts_utc)/60 AS age, ts_utc"
           "  FROM telemetry WHERE (etoday_kwh IS NOT NULL"
           "   OR power_w IS NOT NULL)"
           f"   AND ts_utc > now() - interval '32 days' AND {not_repeat()}) t"
           " ORDER BY d, plant_key, inverter_sn, ts_utc DESC;"):
    if len(r) >= 11:
        d = r[0]
        if d not in DATES:
            continue
        LATEST.setdefault(d, {}).setdefault(r[1], []).append({
            # v230: the label from the inverter table (the registry), never the
            # one stored with the sample - a renumbered unit must read the same on every day
            'sn': r[2], 'label': NAMES.inverter_short(r[1], r[2]) if NAMES else r[3], 'status': int(f(r[4]) or 0),
            'power_w': f(r[5]), 'etoday': f(r[6]), 'temp': f(r[7]),
            'fault': r[8] if r[8] not in ('', '0') else '',
            'last_mx': r[9], 'age_min': f(r[10]) or 9e9})

# hourly cumulative maxima -> per-hour energy
_HM = {}      # date -> plant -> sn -> {hour: cum}
for r in q(f"SELECT {MX_D}, plant_key, inverter_sn, {MX_H},"
           " max(etoday_kwh) FROM telemetry WHERE etoday_kwh IS NOT NULL"
           " GROUP BY 1, 2, 3, 4;"):
    if len(r) >= 5 and r[0] in DATES:
        _HM.setdefault(r[0], {}).setdefault(r[1], {}).setdefault(
            r[2], {})[int(r[3])] = f(r[4])

HOURLY = {}   # date -> plant -> sn -> {hour: kwh}
FIRST_TICK = {}  # date -> plant -> first hour with data (banner input)
for d, plants_ in _HM.items():
    for pk, invs in plants_.items():
        for sn, by_h in invs.items():
            prev = None
            out = {}
            for h in sorted(by_h):
                v = by_h[h]
                if v is None:
                    continue
                if prev is not None:
                    out[h] = max(0.0, v - prev)
                elif h <= 7:
                    out[h] = v      # dawn: first cumulative is real
                # else: sampling started mid-day -> catch-up, no bar
                prev = v
            HOURLY.setdefault(d, {}).setdefault(pk, {})[sn] = out
        hrs = [h for i in invs.values() for h in i]
        if hrs:
            FIRST_TICK.setdefault(d, {})[pk] = min(hrs)

CLOUD_H, IRR_H = {}, {}   # date -> plant -> {hour: val}
for r in q(f"SELECT {MX_D}, plant_key, {MX_H}, avg(cloud_cover_pct),"
           " avg(irradiance_wm2) FROM telemetry GROUP BY 1, 2, 3;"):
    if len(r) >= 5 and r[0] in DATES:
        h = int(r[2])
        if f(r[3]) is not None:
            CLOUD_H.setdefault(r[0], {}).setdefault(r[1], {})[h] = f(r[3])
        if f(r[4]) is not None:
            IRR_H.setdefault(r[0], {}).setdefault(r[1], {})[h] = f(r[4])

VENDOR_DAY = {}   # (plant, date) -> kwh
for r in q("SELECT plant_key, snap_date::text, daily_kwh"
           " FROM vendor_counter_snapshot WHERE daily_kwh IS NOT NULL;"):
    if len(r) >= 3:
        VENDOR_DAY[(r[0], r[1])] = f(r[2])

DAILY = {}        # plant -> [(date, energy, expected-or-None)]
for r in q("SELECT plant_key, prod_date::text, energy_kwh, expected_kwh, irradiance_kwh_m2"
           " FROM daily_production"
           f" WHERE prod_date >= DATE '{TODAY}' - 31 ORDER BY 1, 2;"):
    if len(r) >= 4:
        DAILY.setdefault(r[0], []).append(
            (r[1], f(r[2]), design_expected(r[0], r[1], r[4] if len(r) > 4 else None,
                                            f(r[3]) if r[3] not in ('', None) else None)))

# v385: the grid meters (scripts/meter_collect.py -> meter_sample) - consumption and solar coverage.
# Missing table (before the first collection) or a failed read = no card, never a crash.
METER_DAY, METER_HOUR = {}, {}   # (plant, date) -> {'imp','exp','basis'} / {hour: [imp, exp]}
METER_SS = {}                    # v386: plant -> [samples of each meter] (the troubleshooting card's kW curve)
try:
    from argia.telemetry import meter as MTR
    from argia.report import consumption_html as CONS
    _ms = {}
    for r in q("SELECT plant_key, meter_id, to_char(ts_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'), grid_w,"
               " imp_total_kwh, exp_total_kwh, imp_day_kwh, exp_day_kwh FROM meter_sample"
               f" WHERE ts_utc > DATE '{TODAY}' - 33"
               " AND plant_key IN (" + ", ".join(f"'{k}'" for k in MTR.VALIDATED_PLANTS) + ")"
               " ORDER BY 1, 2, 3;"):
        if len(r) >= 8:
            _ms.setdefault((r[0], r[1]), []).append(MTR.MeterSample(
                dt.datetime.fromisoformat(r[2]).replace(tzinfo=dt.timezone.utc), r[0], r[1],
                f(r[3]), f(r[4]), f(r[5]), f(r[6]), f(r[7])))
    for (pk, _mid), ss in _ms.items():
        for d in sorted({s.ts_utc.astimezone(MX).date().isoformat() for s in ss}):
            e = MTR.day_energy(ss, d, MX)
            if e is None:
                continue
            acc = METER_DAY.setdefault((pk, d), {'imp': 0.0, 'exp': 0.0, 'basis': set()})
            acc['imp'] += e['imp']
            acc['exp'] += e['exp']
            acc['basis'].add(e['basis'])
        METER_SS.setdefault(pk, []).append(ss)
        for (d, h), (imp, exp) in MTR.hourly(ss, MX).items():   # v386: counters where the meter has them
            hh = METER_HOUR.setdefault((pk, d), {}).setdefault(h, [0.0, 0.0])
            hh[0] += imp
            hh[1] += exp
    del _ms
except Exception as _e:                                   # noqa: BLE001
    print(f'meter data unavailable: {type(_e).__name__}: {str(_e)[:200]}', file=sys.stderr)
    MTR = CONS = None
    METER_DAY, METER_HOUR, METER_SS = {}, {}, {}


# v264/v266: the day's loss (scripts/loss_daily.py) - expected with 100%
# availability (peers, else the weather model) and the cause. Missing table
# (first deploy) = no loss columns, never a crash.
LOSS = {}         # (plant, date) -> dict
# v276: every column, so each figure can explain itself (argia.analytics.losses.explain_day);
# before loss_daily has run once with v276 the new columns do not exist - the old query then
_LOSS_COLS = ("expected_kwh", "expected_basis", "lost_kwh", "lost_mxn", "unavailability_kwh", "overheating_kwh",
              "underperformance_kwh", "peers", "kwp_dc", "expected_weather_kwh", "expected_peers_kwh", "actual_kwh",
              "excused_kwh", "tariff_mxn", "counter_kwh", "catchup_kwh", "peer_ratio", "weather_ratio", "tolerance_kwh")
for _cols in (_LOSS_COLS, _LOSS_COLS[:7]):
    try:
        for r in q("SELECT plant_key, prod_date::text, " + ", ".join(_cols) + " FROM loss_daily"
                   f" WHERE prod_date >= DATE '{TODAY}' - 31;"):
            if len(r) >= 2 + len(_cols):
                row = dict(zip(_cols, r[2:]))
                for c in _cols:
                    if c not in ("expected_basis", "peers"):
                        row[c] = f(row[c]) if row[c] not in ("", None) else None
                row.update({"exp": row["expected_kwh"], "basis": row["expected_basis"], "lost": row["lost_kwh"],
                            "mxn": row["lost_mxn"], "unavailability": row["unavailability_kwh"],
                            "overheating": row["overheating_kwh"], "underperformance": row["underperformance_kwh"],
                            "act": row.get("actual_kwh")})
                LOSS[(r[0], r[1])] = row
        break
    except Exception:
        LOSS = {}

try:
    from argia.analytics import losses as _losses       # v276: the explanations
except Exception:                                     # noqa: BLE001
    _losses = None


def _tip(inner, en, es):
    """A number with its explanation on mouse-over (title; ES via data-title-es)."""
    return (f'<span class="tipn" title="{esc(en)}" data-title-es="{esc(es)}" '
            f'style="border-bottom:1px dotted #9aa0a6;cursor:help">{inner}</span>')


def loss_tip(pk, dd):
    """(EN, ES) explanation of one plant-day's loss figures, or None."""
    L = LOSS.get((pk, dd))
    if not L or _losses is None:
        return None
    return _losses.explain_day(dict(L, kwp_dc=L.get("kwp_dc") or PLANTS.get(pk, {}).get("kwp")),
                               lambda k: display_name(PLANTS[k]['customer']) if k in PLANTS else k)

CAUSE_LABEL = {"unavailability": ("unavailability", "indisponibilidad"),
               "overheating": ("overheating", "sobrecalentamiento"),
               "underperformance": ("underperformance", "bajo desempeño")}


def loss_cells(pk, dd, e, xx):
    """(expected shown, the % cell, lost kWh / MXN / cause cells) for one day of
    the 'Last 7 days' table. Expected = the loss figure's 100%-available
    expectation when loss_daily has the day, else the weather model.
    v276: the % is the RECONCILED actual (day counter + what the next night's
    lifetime counter proved) vs expected, and every figure that is not 100%
    carries its explanation on mouse-over."""
    L = LOSS.get((pk, dd))
    exp = L["exp"] if L and L["exp"] else xx
    act = L["act"] if (L and L.get("act") is not None) else e
    pct = " - " if not act or not exp else f"{100*act/exp:,.0f}%"
    tip = loss_tip(pk, dd)
    if tip and pct.strip() not in ("-", "100%"):
        pct = _tip(pct, *tip)
    if not L or L["lost"] is None:
        return exp, pct, '<td> - </td><td> - </td><td> - </td>'
    lost = L["lost"] or 0.0
    if lost < 1:
        return exp, pct, '<td>0</td><td>' + ('$0' if L["mxn"] is not None else ' - ') + '</td><td> - </td>'
    main = max(CAUSE_LABEL, key=lambda c: L[c] or 0.0)
    share = 100 * (L[main] or 0.0) / lost
    en, es = CAUSE_LABEL[main]
    cls = ' class="st-FAIL"' if exp and lost > 0.10 * exp else ''
    money = ' - ' if L["mxn"] is None else f'${L["mxn"]:,.0f}'
    lost_txt, money_txt = f'{lost:,.0f}', money
    if tip:
        lost_txt, money_txt = _tip(lost_txt, *tip), _tip(money, *tip)
    return exp, pct, (f'<td{cls}>{lost_txt}</td><td{cls}>{money_txt}</td>'
                      f'<td data-en="{en} {share:.0f}%" data-es="{es} {share:.0f}%">{en} {share:.0f}%</td>')


# MTD from the day pairs, not a blind SQL sum: 'exp' counts only days
# the KPI pipeline stamped, and 'pm' is production on THOSE SAME days -
# so vs-expected never divides a full month of production by a partial
# month of expectation (the Sep-2026 outage made that failure visible:
# Sep 1 was vendor-backfilled without an expected value and the whole
# column read ' - ' / a full-vs-partial ratio).
# v408 (Tomasz, 1 Dec 2026: "make sure we are consistent through the whole portal"): the month is the month
# of the LAST CLOSED DAY, as on the report overview - on the 1st that is the finished month, not an empty
# "0.0 of 0.0 MWh" for a month without a closed day yet. MTD_TITLE names it once it is complete.
from argia.report import fleet_months as FM          # noqa: E402
MTD_LAST_DAY = max((d for rows_ in DAILY.values() for d, _e, _x in rows_ if d <= TODAY), default=TODAY)
MTD_TITLE = FM.month_title(MTD_LAST_DAY, "Month to date", "Mes a la fecha")
MTD = {}          # plant -> {'prod', 'exp', 'pm'}
_month = MTD_LAST_DAY[:7]
for pk, rows_ in DAILY.items():
    prod = exp = pm = 0.0
    have_exp = False
    for d, e, x in rows_:
        if d[:7] != _month or d > MTD_LAST_DAY:
            continue
        prod += e
        if x is not None and x > 0:
            exp += x
            pm += e
            have_exp = True
    MTD[pk] = {'prod': prod, 'exp': exp if have_exp else None, 'pm': pm}

RECON_D = {}      # plant -> [rows newest first]
RECON_BY_PD = {}  # (plant, date) -> (completeness, status)
for r in q("SELECT plant_key, prod_date::text, interval_kwh,"
           " vendor_daily_kwh, kpi_kwh, completeness_pct, variance_pct,"
           " status, coalesce(note,'') FROM reconciliation_daily"
           f" WHERE prod_date >= DATE '{TODAY}' - 31 ORDER BY 2 DESC, 1;"):
    if len(r) >= 9:
        RECON_D.setdefault(r[0], []).append(r[1:])
        RECON_BY_PD[(r[0], r[1])] = (f(r[5]), r[7])

# ---------------------------------------------- v216: inverter thermal health
# thermal_daily rows of the last 31 days (scripts/thermal_daily.py): per
# inverter-day peak, hours hot, events, dT vs peers / ambient, suspected
# derating minutes, lost kWh, cooling health. Empty until the job ran.
THERMAL = {}      # (plant, date) -> [row dict]
THERMAL_DATES = {}  # plant -> [dates desc]
try:
    for r in q("SELECT plant_key, prod_date::text, inverter_sn, peak_c, minutes_over_65, events,"
               " dt_peer_peak_c, dt_ambient_peak_c, derating_minutes, lost_kwh, band, cooling_health,"
               " minutes_over_70, coalesce(vendor_derating_minutes, 0) FROM thermal_daily"
               f" WHERE prod_date >= DATE '{TODAY}' - 31 ORDER BY prod_date DESC, inverter_sn;"):
        if len(r) >= 14:
            THERMAL.setdefault((r[0], r[1]), []).append({
                'sn': r[2], 'peak': f(r[3]), 'min65': int(f(r[4]) or 0), 'events': int(f(r[5]) or 0),
                'dt_peer': f(r[6]), 'dt_amb': f(r[7]), 'derating_min': int(f(r[8]) or 0),
                'lost': f(r[9]) or 0.0, 'band': r[10], 'health': r[11], 'min70': int(f(r[12]) or 0),
                'vendor_min': int(f(r[13]) or 0)})
            if r[1] not in THERMAL_DATES.setdefault(r[0], []):
                THERMAL_DATES[r[0]].append(r[1])
except RuntimeError:
    pass


def thermal_card(pk, d):
    """The day's thermal health per inverter - the evidence behind a
    temperature alarm. On the live page the newest evaluated day (the
    job runs at night for the day before)."""
    dates = THERMAL_DATES.get(pk, [])
    if not dates:
        return ''
    use = d if (pk, d) in THERMAL else (dates[0] if d >= dates[0] else None)
    if use is None:
        return ''
    rows = THERMAL.get((pk, use), [])
    tone = {'normal': 'good', 'watch': 'good', 'warning': 'warn', 'high': 'warn', 'critical': 'bad'}
    # v392 (Arturo's methodology R8): no cooling grade until validated
    trs = []
    tot_lost = 0.0
    def hm(minutes):
        return ' - ' if not minutes else '%dh %02d' % (minutes // 60, minutes % 60)

    def signed(v):
        return ' - ' if v is None else '%+.1f' % v

    tot_vendor = 0
    for r in rows:
        tot_lost += r['lost'] or 0
        tot_vendor += r.get('vendor_min', 0)
        trs.append(
            '<tr><td>%s</td><td><span class="pill %s">%s °C</span></td><td>%s</td><td>%d</td>'
            '<td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
            % (inverter_html(pk, r['sn']), tone.get(r['band'], 'off'), fmt1(r['peak']),
               hm(r['min65']) if r['min65'] else '0h 00', r['events'], signed(r['dt_peer']),
               signed(r['dt_amb']), hm(r['derating_min']), fmt1(r['lost']) if r['lost'] else ' - ',
               ('<span class="pill bad">%s</span>' % hm(r['vendor_min'])) if r.get('vendor_min') else ' - '))
    when = ('' if use == d else
            f' <span class="note" data-en="(last evaluated day: {use})" data-es="(último día evaluado: {use})">(last evaluated day: {use})</span>')
    return f'''
<div class="card"><h2><span data-en="Thermal health - inverter temperature vs peers, suspected derating" data-es="Salud térmica - temperatura del inversor vs pares, derrateo sospechado">Thermal health - inverter temperature vs peers, suspected derating</span>{when}</h2>
<table><tr><th data-en="Inverter" data-es="Inversor">Inverter</th><th data-en="Peak" data-es="Pico">Peak</th><th>≥65 °C</th><th data-en="Events" data-es="Eventos">Events</th><th data-en="ΔT peers" data-es="ΔT pares">ΔT peers</th><th data-en="ΔT ambient" data-es="ΔT ambiente">ΔT ambient</th><th data-en="Derating" data-es="Derrateo">Derating</th><th data-en="Lost kWh" data-es="kWh perdidos">Lost kWh</th><th data-en="Vendor derating" data-es="Derrateo del fabricante">Vendor derating</th></tr>
{''.join(trs)}<tr class="total"><td><b data-en="Plant" data-es="Planta">Plant</b></td><td></td><td></td><td></td><td></td><td></td><td></td><td><b>{fmt1(tot_lost) if tot_lost else " - "}</b></td><td><b>{hm(tot_vendor) if tot_vendor else " - "}</b></td></tr></table>
<p class="note" data-en="ARGIA operational bands on the inverter's internal temperature (not warranty limits): normal <50, watch 50–60, warning 60–65, high 65–70, critical ≥70 °C. ΔT peers = this unit minus the median of the plant's other inverters, only while the unit and those peers all run at 20% of rated or more (similar load) - the strongest sign of a cooling problem (heat sink, fan, clearance). No cooling grade is shown until the grading is validated against raw temperatures. ΔT ambient = internal minus site ambient. Derating = intervals ≥65 °C where the unit, hotter than its cooler peers by ≥5 °C, produced ≥3% less per rated kW than they did; Lost kWh = that shortfall summed. Vendor derating = minutes the inverter ITSELF reported a temperature derating mode (Growatt DeratingMode Tinv/Tboost) - the device's own confirmation, independent of the peer comparison; Huawei and SolarEdge publish no such register. Measured on ARGIA's own 5-minute data; manufacturer manuals require ventilation and derate on heat but never quantify it."
 data-es="Bandas operativas ARGIA sobre la temperatura interna del inversor (no límites de garantía): normal <50, vigilancia 50–60, aviso 60–65, alta 65–70, crítica ≥70 °C. ΔT pares = esta unidad menos la mediana de los demás inversores de la planta, solo mientras la unidad y esos pares operan al 20% de su potencia nominal o más (carga similar) - la señal más fuerte de un problema de enfriamiento. No se muestra calificación de enfriamiento hasta validarla. ΔT ambiente = interna menos ambiente del sitio. Derrateo = intervalos ≥65 °C en que la unidad, ≥5 °C más caliente que sus pares fríos, produjo ≥3% menos por kW nominal que ellos; kWh perdidos = esa diferencia sumada. Derrateo del fabricante = minutos en que el propio inversor reportó un modo de derrateo por temperatura (Growatt DeratingMode Tinv/Tboost) - la confirmación del equipo, independiente de la comparación con pares; Huawei y SolarEdge no publican ese registro. Medido con los datos de 5 minutos de ARGIA.">
ARGIA operational bands (not warranty limits): normal &lt;50, watch 50–60, warning 60–65, high 65–70, critical ≥70 °C. ΔT peers = this unit minus the plant's other inverters, at similar load only. No cooling grade until validated. Derating = hot intervals where the unit produced ≥3% less per rated kW than its cooler peers; Lost kWh = that shortfall summed. Vendor derating = minutes the inverter itself reported a temperature derating mode (Growatt Tinv/Tboost).</p></div>'''


RECON_M = [r for r in q(
    "SELECT plant_key, to_char(ref_month,'YYYY-MM'), billing_kwh,"
    " billing_basis, status, coalesce(closed_by,''),"
    " coalesce(note,'') FROM reconciliation_monthly"
    " ORDER BY ref_month DESC, plant_key LIMIT 400;") if len(r) >= 7]   # v242: the archive is collapsed, not cut

# performance, last 30 days (Phase F v1): PR, availability, vs expected.
# v242 (Mirek's QA, 2026-09-08): the averages used to run over the days
# that HAD a value - Ryder showed PR 0.996 / PR_STC 1.084 / availability
# 100% from ONE day while dark for six. Now: a PR needs MIN_PR_DAYS days
# and a day above PR_MAX is an input error, not a value.
# v310 (Tomasz, 2026-10-04: "double check it if it was really the case ...
# we have to deliver solid results"): availability is weighted by the
# known share of each day (avail_coverage, argia/kpi/availability.py) and a
# dark day (no telemetry, no energy - or no row at all up to yesterday) is
# time WITHOUT DATA: it lowers the coverage shown under the figure, not the
# availability. It used to count as 0 % available, so a datalogger outage
# read as a plant outage (Budenheim 70 %, 9 dark days).
MIN_PR_DAYS = 7
PR_MAX = 1.05
COVERAGE_SHOW = 0.95          # below this the page says how much of the time had data


def perf_summary(rows, today, first_dates, min_pr_days=MIN_PR_DAYS, pr_max=PR_MAX):
    """rows: (plant_key, 'YYYY-MM-DD', pr, pr_stc, availability,
    energy_kwh, expected_kwh[, avail_coverage[, irradiance_kwh_m2]]) for the last 30 days as
    strings ('' = NULL); first_dates: plant -> its first daily_production
    date. v372: with the irradiance, a plant with a design is judged against the design for the
    measured sun (design_expected). Pure given DESIGNS."""
    import datetime as _dt
    from argia.kpi.availability import window as _avail_window
    end = _dt.date.fromisoformat(today) - _dt.timedelta(days=1)
    start = _dt.date.fromisoformat(today) - _dt.timedelta(days=30)
    by = {}
    for r in rows:
        if len(r) < 7:
            continue
        if len(r) > 8:
            r = list(r[:6]) + [design_expected(r[0], r[1], r[8], r[6])] + list(r[7:8])
        by.setdefault(r[0], []).append(r)
    out = {}
    for pk, rs in by.items():
        prs = [f(r[2]) for r in rs if f(r[2]) is not None]
        good = [v for v in prs if v <= pr_max]
        stcs = [f(r[3]) for r in rs if f(r[3]) is not None and f(r[3]) <= pr_max]
        fd = first_dates.get(pk)
        owed_from = max(start, _dt.date.fromisoformat(fd)) if fd else start
        owed = (end - owed_from).days + 1 if owed_from <= end else 0
        inwin = [r for r in rs if owed_from.isoformat() <= r[1] <= end.isoformat()]
        pairs, dark = [], 0
        for r in inwin:
            a = f(r[4])
            if a is not None:
                pairs.append((a, f(r[7]) if len(r) > 7 else None))
            elif (f(r[5]) or 0.0) <= 0:
                dark += 1                      # a row with nothing in it
        norow = max(0, owed - len(inwin))
        av, cov = _avail_window(pairs, owed)      # a day without inverter readings is uncovered time
        out[pk] = {
            'pr': round(sum(good) / len(good), 3) if len(good) >= min_pr_days else None,
            'pr_stc': round(sum(stcs) / len(stcs), 3) if len(stcs) >= min_pr_days else None,
            'avail': round(av, 3) if av is not None else None,
            'coverage': round(cov, 3) if cov is not None else None,
            'prod': sum(f(r[5]) or 0.0 for r in rs),
            'exp': sum(f(r[6]) or 0.0 for r in rs),
            'pr_days': len(prs), 'pr_bad': len(prs) - len(good),
            'dark_days': dark + norow,
        }
    return out


FIRST_DATES = {r[0]: r[1] for r in q(
    "SELECT plant_key, min(prod_date)::text FROM daily_production GROUP BY 1;") if len(r) >= 2}
PERF = perf_summary(q(
    "SELECT plant_key, prod_date::text, pr, pr_stc, availability, energy_kwh, expected_kwh,"
    " avail_coverage"
    ", irradiance_kwh_m2"                              # v372: the design's expectation (perf_summary)
    f" FROM daily_production WHERE prod_date >= DATE '{TODAY}' - 30;"), TODAY, FIRST_DATES)

# v421: the contract curve for the same 30 days (Performance page "Contract kWh"); CAPEX plants have none
CONTRACT_M = {}
for r in q("SELECT plant_key, year, month, contract_kwh FROM contract_monthly WHERE contract_kwh IS NOT NULL"
           f" AND year >= extract(year from DATE '{TODAY}')::int - 1;"):
    if len(r) >= 4 and f(r[3]) is not None:
        CONTRACT_M[(r[0], int(r[1]), int(r[2]))] = f(r[3])

PR_TREND = {}   # plant -> [(date, pr)] last 30d, for sparklines
for r in q("SELECT plant_key, prod_date::text, pr FROM daily_production"
           f" WHERE prod_date >= DATE '{TODAY}' - 30 AND pr IS NOT NULL"
           f" AND pr <= {PR_MAX} ORDER BY 1, 2;"):
    if len(r) >= 3 and f(r[2]) is not None:
        PR_TREND.setdefault(r[0], []).append((r[1], f(r[2])))


def perf_avail_tiles(keys, grp=''):
    """Two KPI tiles - Performance (30-day PR) and Availability (30d) -
    kWp-weighted across `keys` (a single plant gives its own values).
    Bands match the performance page: PR >=0.75 green / >=0.65 amber;
    availability >=98% green / >=95% amber (IEC 63019). Missing data
    renders an em dash, never 0."""
    w_pr = kwp_pr = w_av = kwp_av = 0.0
    for k in keys:
        p = PERF.get(k, {})
        kwp = PLANTS[k]['kwp']
        if p.get('pr') is not None:
            w_pr += p['pr'] * kwp; kwp_pr += kwp
        if p.get('avail') is not None:
            cw = kwp * (p['coverage'] if p.get('coverage') is not None else 1.0)   # v310: known time only
            w_av += p['avail'] * cw; kwp_av += cw
    pr = (w_pr / kwp_pr) if kwp_pr else None
    av = (w_av / kwp_av) if kwp_av else None
    pr_cls = ('' if pr is None else
              (' class="st-PASS"' if pr >= 0.75 else
               (' class="st-REVIEW"' if pr >= 0.65 else ' class="st-FAIL"')))
    av_cls = ('' if av is None else
              (' class="st-PASS"' if av >= 0.98 else
               (' class="st-REVIEW"' if av >= 0.95 else ' class="st-FAIL"')))
    g = (grp + ' ') if grp else ''
    return (
        f'<div class="kpi"><div class="v"><span{pr_cls}>'
        f'{" - " if pr is None else f"{pr:.3f}"}</span></div>'
        f'<div class="l" data-en="{g}performance · PR 30d"'
        f' data-es="Desempeño {grp} · PR 30d">{g}performance · PR 30d'
        '</div></div>'
        f'<div class="kpi"><div class="v"><span{av_cls}>'
        f'{" - " if av is None else f"{100 * av:,.1f}%"}</span></div>'
        f'<div class="l" data-en="{g}availability · 30d"'
        f' data-es="Disponibilidad {grp} · 30d">{g}availability · 30d'
        '</div></div>')

# active maintenance events (PG table; portal badge + invoicing input)
MAINT_TODAY = {}
try:
    for r in q("SELECT plant_key, category, coalesce(note,''),"
               " (end_ts IS NULL) FROM maintenance_event"
               " WHERE start_ts <= now()"
               " AND (end_ts IS NULL OR end_ts >= now() - interval '1 day');"):
        if len(r) >= 4:
            MAINT_TODAY.setdefault(r[0], []).append(
                {'category': r[1], 'note': r[2], 'ongoing': r[3] == 't'})
except RuntimeError:
    pass


# ------------------------------------------------------------- semaphore
DEVICE_METRICS = ('inverter_relative', 'inverter_fault', 'vendor_alarm')


def device_alerts(pk):
    """v366: OPEN CRITICAL alerts that name a device problem - a plant with
    one of these is never shown green, whatever the newest readings say."""
    return [a for a in ALERTS_OPEN.get(pk, []) if a['sev'] == 'CRITICAL' and a['metric'] in DEVICE_METRICS]


def semaphore(pk):
    """(cls, label_en, label_es) for a plant RIGHT NOW (today's data)."""
    invs = LATEST.get(TODAY, {}).get(pk, [])
    in_window = WINDOW[0] <= NOW_MX.hour < WINDOW[1]
    if not invs:
        if in_window:
            return 'bad', 'no data today', 'sin datos hoy'
        return 'off', 'night - no data yet', 'noche - aún sin datos'
    fresh = [i for i in invs if i['age_min'] <= STALE_MIN]
    faults = [i for i in invs if i['status'] == 3]
    powered = [i for i in fresh if i['power_w'] is not None]
    zero_power = [i for i in powered if i['power_w'] < 10]
    conf_n = len(CONFIG_INV.get(pk, [])) or len(invs)
    silent = conf_n - len(invs)
    if in_window:
        if not fresh:
            return 'bad', f'stale > {STALE_MIN} min', f'sin señal > {STALE_MIN} min'
        if silent > 0:
            return 'warn', f'{silent}/{conf_n} inverter(s) SILENT today', f'{silent}/{conf_n} inversor(es) SIN DATOS hoy'
        if faults:
            return 'warn', f'{len(faults)} inverter(s) flag fault', f'{len(faults)} inversor(es) con falla'
        # v366: a unit REPORTING 0 W while a sibling produces (Vitalmex 7 Nov:
        # 2 of 3 inverters stopped, the tile stayed green all day)
        zeros = zero_while_producing({i['sn']: i['power_w'] for i in powered})
        if zeros:
            return 'warn', f'{len(zeros)}/{conf_n} inverter(s) at 0 W while others produce', \
                f'{len(zeros)}/{conf_n} inversor(es) en 0 W mientras los demás producen'
        if len(fresh) < len(invs):
            return 'warn', f'{len(invs)-len(fresh)}/{len(invs)} inverters stale', f'{len(invs)-len(fresh)}/{len(invs)} inversores sin señal'
        if powered and len(zero_power) == len(powered) and NOW_MX.hour in range(9, 17):
            return 'warn', 'zero power midday', 'potencia cero a mediodía'
        dev = device_alerts(pk)
        if dev:
            return 'warn', f'{len(dev)} critical device alert(s) open', f'{len(dev)} alerta(s) crítica(s) de equipo abierta(s)'
        return 'good', 'all reporting', 'todo reportando'
    return 'off', 'night', 'noche'


# ------------------------------------------------------------------ css
STYLE = '''
body{margin:0;font-family:"Segoe UI",system-ui,sans-serif;background:#f6f7f8;color:#202124;font-size:15px;}
.wrap{max-width:1180px;margin:0 auto;padding:24px 18px 48px;}
.top{display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;}
h1{font-size:23px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:#1c2733;margin:4px 0 0;}
.sub{color:#5f6368;font-size:13.5px;margin-top:4px;}
.logo{height:34px;width:auto;margin-top:2px;}
.controls{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:14px 0;}
.btn{background:#fff;border:1px solid #dadce0;border-radius:8px;padding:6px 13px;font-size:13.5px;color:#202124;cursor:pointer;text-decoration:none;display:inline-block;}
.btn.primary{background:#1c2733;color:#fff;border-color:#1c2733;}
.banner{background:#fdf6e3;border:1px solid #f0e2b6;border-radius:8px;padding:10px 14px;font-size:13.5px;color:#6b5900;margin:10px 0;}
.banner.info{background:#eef3fb;border-color:#d3e0f2;color:#2a4f7c;}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(255px,1fr));gap:14px;margin-top:8px;}
.tile{background:#fff;border:1px solid #e4e7ea;border-radius:12px;padding:14px 16px;text-decoration:none;color:inherit;display:block;position:relative;}
.tile.good{box-shadow:0 0 0 2px #e6f4ea, 0 0 18px 2px rgba(30,142,62,.25);}
.tile.warn{box-shadow:0 0 0 2px #fdf0dc, 0 0 18px 2px rgba(160,92,0,.3);}
.tile.bad{box-shadow:0 0 0 2px #fde7e9, 0 0 18px 2px rgba(197,34,49,.3);}
.tile.off{opacity:.75;}
.tname{font-weight:700;font-size:15.5px;color:#1c2733;}
.tkey{color:#80868b;font-size:12px;margin-left:6px;font-weight:400;}
.trow{display:flex;justify-content:space-between;margin-top:7px;font-size:13.5px;color:#5f6368;}
.trow b{color:#202124;font-weight:600;}
.pill{display:inline-block;padding:2px 9px;border-radius:11px;font-size:12px;background:#e6f4ea;color:#137333;}
.pill.warn{background:#fdf0dc;color:#a05c00;}
.pill.bad{background:#fde7e9;color:#c5221f;}
.pill.off{background:#eceef0;color:#5f6368;}
a.statlink{text-decoration:none;}
a.statlink .pill:hover{outline:1px solid #1a73e8;cursor:pointer;}
.card{background:#fff;border:1px solid #e4e7ea;border-radius:10px;padding:16px 18px;margin:14px 0;overflow-x:auto;}
.card h2{font-size:14.5px;margin:0 0 10px;}
table{border-collapse:collapse;width:100%;font-size:13.5px;}
th,td{text-align:right;padding:6px 8px;border-bottom:1px solid #eceef0;white-space:nowrap;}
th{color:#5f6368;font-size:12px;}
td:first-child,th:first-child{text-align:left;}
th.wrap-text,td.wrap-text{white-space:normal;text-align:left;min-width:260px;}
.note{font-size:13px;color:#80868b;}
.st-PASS{color:#137333;font-weight:600;} .st-REVIEW{color:#a05c00;font-weight:600;}
.st-FAIL{color:#c5221f;font-weight:600;} .st-NO_DATA{color:#80868b;}
h2.sect{font-size:15px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#1c2733;margin:22px 0 4px;}
.kpis{display:flex;gap:26px;flex-wrap:wrap;margin:10px 0 2px;align-items:flex-end;}
.kpi .v{font-size:24px;font-weight:700;color:#1c2733;}
.kpi .l{font-size:12.5px;color:#5f6368;margin-top:2px;}
/* gauge tile: column, bottom-aligned so its caption sits on the same
   line as the other KPI labels (svg is display:block, no descender gap) */
.kpi.gauge{display:flex;flex-direction:column;align-items:center;align-self:flex-end;}
.kpi.gauge .l{margin-top:3px;text-align:center;}
input[type=date]{background:#fff;border:1px solid #dadce0;border-radius:8px;padding:5px 10px;font-size:13.5px;font-family:inherit;}
.tphoto{width:100%;height:88px;object-fit:cover;border-radius:10px;margin-bottom:8px;display:block;}
.pphoto{width:100%;max-height:190px;object-fit:cover;border-radius:14px;margin:10px 0 4px;display:block;}
.kgroup{display:flex;gap:26px;align-items:flex-end;padding-right:26px;}
.kgroup+.kgroup{border-left:1px solid #e3e6e9;padding-left:26px;}
.usermenu{margin-left:auto;position:relative;}
.whoami{background:#eef1f4;border:1px solid #dadce0;border-radius:20px;
 padding:5px 12px;font-size:13px;color:#1c2733;font-weight:600;
 text-decoration:none;cursor:pointer;font-family:inherit;}
.whoami:hover{border-color:#b9bec4;}
.whoami .wu{font-weight:400;color:#5f6368;}
.whoami .wa{margin-left:6px;padding:1px 7px;border-radius:9px;font-size:11px;
 font-weight:600;background:#ecebf6;color:#4f4a94;}
.whoami .car{margin-left:6px;color:#5f6368;font-size:10px;}
.umenu{display:none;position:absolute;right:0;top:calc(100% + 6px);z-index:50;
 min-width:210px;background:#fff;border:1px solid #e4e7ea;border-radius:10px;
 box-shadow:0 6px 24px rgba(0,0,0,.12);padding:6px;text-align:left;}
.umenu.open{display:block;}
.umenu a,.umenu button{display:block;width:100%;box-sizing:border-box;text-align:left;
 background:none;border:0;border-radius:7px;padding:8px 10px;font-size:13.5px;
 color:#202124;text-decoration:none;cursor:pointer;font-family:inherit;}
.umenu a:hover,.umenu button:hover{background:#f1f3f5;}
.umenu .umsep{border-top:1px solid #e4e7ea;margin:5px 2px;}
.umenu .umrow{display:flex;gap:6px;padding:4px 6px 2px;}
.umenu .umrow button{border:1px solid #dadce0;text-align:center;padding:5px 0;}
.umenu .umrow button.active{border-color:#2a78d6;box-shadow:inset 0 0 0 1px #2a78d6;}
.umenu .umlabel{font-size:11px;color:#80868b;padding:6px 10px 0;
 text-transform:uppercase;letter-spacing:.08em;}
.adminonly{display:none;}
@media print{.controls{display:none}body{background:#fff}}
'''

LANGJS = '''
function setLang(l){document.querySelectorAll('[data-en]').forEach(e=>{e.textContent=e.dataset[l]||e.dataset.en;});
document.querySelectorAll('.lang-btn').forEach(b=>b.classList.toggle('active',b.dataset.l===l));
try{localStorage.setItem('argia_lang',l);}catch(e){}}
function argiaMenu(ev){ev.stopPropagation();
 const m=document.getElementById('umenu'),b=document.getElementById('whoami');
 const open=m.classList.toggle('open');b.setAttribute('aria-expanded',open);}
document.addEventListener('click',()=>{
 const m=document.getElementById('umenu');
 if(m&&m.classList.contains('open')){m.classList.remove('open');
  document.getElementById('whoami').setAttribute('aria-expanded','false');}});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){
 const m=document.getElementById('umenu');if(m)m.classList.remove('open');}});
window.addEventListener('DOMContentLoaded',()=>{let l='en';
try{l=localStorage.getItem('argia_lang')||'en';}catch(e){};setLang(l);});
// Name the signed-in account on every page. nginx re-sends cached
// basic-auth credentials silently, so without this you cannot tell
// which user the page in front of you actually belongs to.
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
    document.querySelectorAll('.adminonly')
     .forEach(x=>x.style.display='inline-flex');}
   const c=document.createElement('span');c.className='car';
   c.textContent='▾';el.appendChild(c);})
  .catch(()=>{el.remove();});});
// straight to the public page - a pre-flight fetch that returns 401
// makes the browser pop its own sign-in dialog (reported 2026-08-28)
function argiaLogout(){location.href='/logout';}  // server ends the session, then redirects
'''


def page(title, body, subtitle='', refresh=True):
    meta_r = '<meta http-equiv="refresh" content="300">' if refresh else ''
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">{meta_r}
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="shortcut icon" href="/favicon.ico">
<title>{esc(title)} - ARGIA Monitoring</title>
<style>{STYLE}</style></head><body><div class="wrap">
<div class="top"><div><h1>{esc(title)}</h1>
<div class="sub">{subtitle}</div></div>
<a href="/" title="ARGIA reports"><img class="logo" src="{LOGO_URI}" alt="{LOGO_ALT}"></a></div>
{body}
<p class="note" data-en="Generated {NOW_MX.strftime('%Y-%m-%d %H:%M')} MX from PostgreSQL telemetry on pio06.{' Live pages auto-refresh every 5 minutes.' if refresh else ' Archived day - static.'}"
 data-es="Generado {NOW_MX.strftime('%Y-%m-%d %H:%M')} MX desde PostgreSQL en pio06.{' Las páginas en vivo se actualizan cada 5 minutos.' if refresh else ' Día archivado - estático.'}">
Generated {NOW_MX.strftime('%Y-%m-%d %H:%M')} MX from PostgreSQL telemetry on pio06.</p>
<script>{LANGJS}</script></div></body></html>'''


def controls(extra=''):
    # "← Reports" LAST (v152): it leaves this portal, so it belongs
    # at the end of the row next to the person's own menu, not in
    # front of the views this page is actually made of.
    return (f'<div class="controls">'
            f'<a class="btn" href="{BASE}/" data-en="Fleet"'
            ' data-es="Flota">Fleet</a>'
            f'<a class="btn" href="{BASE}/ppa/" data-en="All PPA" data-es="Todo PPA">All PPA</a>'
            f'<a class="btn" href="{BASE}/capex/" data-en="CAPEX" data-es="CAPEX">CAPEX</a>'
            f'<a class="btn" href="{BASE}/performance/" data-en="Performance" data-es="Desempeño">Performance</a>'
            f'<a class="btn" href="{BASE}/recon/" data-en="Reconciliation" data-es="Conciliación">Reconciliation</a>'
            '<a class="btn" href="/portfolio/" data-en="Map" data-es="Mapa">Map</a>'
            f'{extra}'
            '<a class="btn" href="/" data-en="← Reports"'
            ' data-es="← Reportes">← Reports</a>'
            # identity + language + log out, one menu (filled by whoami)
            '<div class="usermenu">'
            '<button class="whoami" id="whoami" onclick="argiaMenu(event)"'
            ' aria-haspopup="true" aria-expanded="false">…</button>'
            '<div class="umenu" id="umenu">'
            '<a href="/account/" data-en="My account" data-es="Mi cuenta">My account</a>'
            '<div class="umsep"></div>'
            '<div class="umlabel" data-en="Language" data-es="Idioma">Language</div>'
            '<div class="umrow">'
            '<button class="lang-btn" data-l="en" onclick="setLang(\'en\')">EN</button>'
            '<button class="lang-btn" data-l="es" onclick="setLang(\'es\')">ES</button>'
            '</div><div class="umsep"></div>'
            '<button onclick="argiaLogout()" data-en="Log out"'
            ' data-es="Cerrar sesión">Log out</button>'
            '</div></div>'
            '</div>')


def date_picker(pk, current):
    return (f'<input type="date" min="{FIRST_DATE}" max="{TODAY}" '
            f'value="{current}" onchange="location.href='
            f'(this.value==\'{TODAY}\')?\'{BASE}/{pk.lower()}/\''
            f':\'{BASE}/{pk.lower()}/d/\'+this.value+\'.html\'" '
            'title="5-minute data exists from '
            f'{FIRST_DATE} (server collection start)">')


def fmt_kwh(v, dash=' - '):
    return dash if v is None else f'{v:,.1f}'


def fmt1(v, dash=' - '):
    return dash if v is None else f'{v:,.1f}'


def fmt_kw(v, dash=' - '):
    return dash if v is None else f'{v/1000.0:,.1f}'


GAUGE_CX, GAUGE_CY, GAUGE_R = 76.0, 74.0, 58.0
GAUGE_MAX = 130.0          # full sweep of the scale, in %


def gauge_svg(pct, lo=70, hi=90, width=132):
    """Semicircle meter: red<lo, amber lo-hi, green>hi, scale 0-130%.

    The value arc spans at most 180 degrees, so the SVG large-arc flag
    is ALWAYS 0. The old code used ``1 if frac > 0.5``, which made every
    gauge above 65% draw the MAJOR arc the long way round - the broken,
    clipped segments Tomasz reported on /ppa (108%) and /capex (69%) on
    2026-08-28. Regression-tested in tests/unit/test_gauge.py.

    Geometry is sized so the drawing fills the viewBox with no dead
    margin, and the svg is display:block so no inline-text descender
    gap shifts the caption out of line with the other KPI tiles.
    """
    import math
    color = '#c5221f' if pct < lo else ('#e8a13d' if pct < hi else '#1e8e3e')
    frac = max(0.0, min(pct / GAUGE_MAX, 1.0))
    cx, cy, r = GAUGE_CX, GAUGE_CY, GAUGE_R
    a1 = math.pi * (1 - frac)                 # 180 deg (empty) -> 0 (full)
    x1, y1 = cx + r * math.cos(a1), cy - r * math.sin(a1)
    val = (f'<path d="M{cx - r:.1f},{cy:.1f} A{r:.0f},{r:.0f} 0 0 1'
           f' {x1:.1f},{y1:.1f}" fill="none" stroke="{color}"'
           ' stroke-width="12" stroke-linecap="round"/>') if frac > 0.004 else ''
    # The colour-band legend lives in the tile's tooltip, not in the
    # svg: at this scale it rendered ~6px tall and clipped on both
    # edges, and being svg text it was never translated by the ES
    # toggle (which only rewrites data-en/data-es elements).
    return f'''<svg viewBox="0 0 152 84" style="width:{width}px;height:auto;display:block" role="img" aria-label="{pct:,.0f}% of expected ({GAUGE_MAX:.0f}% full scale)">
<path d="M{cx - r:.1f},{cy:.1f} A{r:.0f},{r:.0f} 0 0 1 {cx + r:.1f},{cy:.1f}" fill="none" stroke="#eceef0" stroke-width="12" stroke-linecap="round"/>
{val}
<text x="{cx:.0f}" y="{cy - 6:.0f}" text-anchor="middle" font-size="25" font-weight="700" fill="#1c2733">{pct:,.0f}%</text></svg>'''


GAUGE_TIP = ('&lt;70 % red · 70–90 % amber · &gt;90 % green'
             ' · rojo / ámbar / verde · full scale 130 %')


def completeness_banner(pk, d):
    """Honest data-quality note for a plant-day (item 8)."""
    comp, status = RECON_BY_PD.get((pk, d), (None, None))
    first_h = FIRST_TICK.get(d, {}).get(pk)
    msgs = []
    if d == TODAY and first_h is not None and first_h > 7:
        msgs.append((
            f"Intraday data today starts at ~{first_h:02d}:00 MX - 5-minute "
            "collection on this server began 2026-08-26 ~12:04 MX (Pi→server "
            "migration). Daily TOTALS are still complete: they come from the "
            "inverter's own cumulative counter.",
            f"Los datos intradía de hoy comienzan ~{first_h:02d}:00 MX - la "
            "colección cada 5 min en este servidor inició el 2026-08-26 "
            "~12:04 MX (migración Pi→servidor). Los TOTALES diarios están "
            "completos: provienen del contador acumulado del inversor."))
    elif comp is not None and comp < 95 and d != TODAY:
        msgs.append((
            f"Interval data for this day is {comp:.0f}% complete - the "
            "hourly bars may undercount. The daily total is vendor-counter "
            "verified" + (f" (reconciliation: {status})" if status else "") + ".",
            f"Los datos de intervalos de este día están al {comp:.0f}% - las "
            "barras horarias pueden subestimar. El total diario está "
            "verificado contra el contador del fabricante."))
    if d < FIRST_DATE:
        msgs.append((
            "No 5-minute data exists for this day (before server collection "
            "start); only the daily total is available.",
            "No existen datos de 5 minutos para este día; solo el total "
            "diario está disponible."))
    return ''.join(
        f'<div class="banner" data-en="{esc(en)}" data-es="{esc(es)}">{esc(en)}</div>'
        for en, es in msgs)


# ------------------------------------------------------- fleet overview
def plant_now(pk):
    invs = LATEST.get(TODAY, {}).get(pk, [])
    powers = [i['power_w'] for i in invs if i['power_w'] is not None]
    etodays = [i['etoday'] for i in invs if i['etoday'] is not None]
    power = sum(powers) / 1000.0 if powers else None
    etoday = sum(etodays) if etodays else None
    fresh = [i for i in invs if i['age_min'] <= STALE_MIN]
    total = len(CONFIG_INV.get(pk, [])) or len(invs)
    return power, etoday, len(fresh), total


def _tile(pk, meta):
    cls, len_, les = semaphore(pk)
    power, etoday, fresh, total = plant_now(pk)
    maint = ('<div class="trow"><span class="pill off" data-en="maintenance logged" '
             'data-es="mantenimiento registrado">maintenance logged</span></div>'
             if MAINT_TODAY.get(pk) else '')
    ph = photo_uri(pk, thumb=True)
    photo = (f'<img class="tphoto" src="{ph}" alt="" loading="lazy">'
             if ph else '')
    return power, etoday, f'''<a class="tile {cls}" href="{BASE}/{pk.lower()}/">
{photo}<div><span class="tname">{esc(meta['customer'])}</span><span class="tkey">{pk} · {meta['kwp']:,.0f} kWp</span></div>
<div class="trow"><span data-en="Power now" data-es="Potencia">Power now</span><b>{fmt1(power)} kW</b></div>
<div class="trow"><span data-en="Today" data-es="Hoy">Today</span><b>{fmt_kwh(etoday)} kWh</b></div>
<div class="trow"><span data-en="Inverters live" data-es="Inversores">Inverters live</span><b>{fresh}/{total}</b></div>
<div class="trow"><span class="pill {cls}" data-en="{esc(len_)}" data-es="{esc(les)}">{esc(len_)}</span></div>
{maint}</a>'''


def fleet_page():
    # PPA and CAPEX are different businesses and must never blend: each
    # portfolio gets its OWN summary row directly above its own grid
    # (user feedback 2026-08-26 + 2026-08-27). PPA is internal to Argia;
    # CAPEX plant pages carry client-grade access (see nginx vhost).
    sections = []
    for label_en, label_es, keys in (
            ('PPA plants', 'Plantas PPA',
             [k for k in sorted(PLANTS) if PLANTS[k]['portfolio'] == 'PPA']),
            ('CAPEX plants', 'Plantas CAPEX',
             [k for k in sorted(PLANTS) if PLANTS[k]['portfolio'] == 'CAPEX']),
            ('Other', 'Otras',
             [k for k in sorted(PLANTS)
              if PLANTS[k]['portfolio'] not in ('PPA', 'CAPEX')])):
        if not keys:
            continue
        grp = label_en.split()[0]
        tiles = []
        p_ = e_ = 0.0
        for pk in keys:
            power, etoday, tile = _tile(pk, PLANTS[pk])
            p_ += power or 0
            e_ += etoday or 0
            tiles.append(tile)
        kpis = f'''<div class="kpis">
<div class="kpi"><div class="v">{p_:,.1f} kW</div><div class="l" data-en="{grp} power now" data-es="Potencia {grp} ahora">{grp} power now</div></div>
<div class="kpi"><div class="v">{e_:,.0f} kWh</div><div class="l" data-en="{grp} energy today" data-es="Energía {grp} hoy">{grp} energy today</div></div>
<div class="kpi"><div class="v">{len(keys)}</div><div class="l" data-en="{grp} plants" data-es="Plantas {grp}">{grp} plants</div></div>
{perf_avail_tiles(keys, grp)}
</div>'''
        sections.append(
            f'<h2 class="sect" data-en="{label_en}" data-es="{label_es}">'
            f'{label_en}</h2>{kpis}<div class="grid">{"".join(tiles)}</div>')
    kpis = ''
    banner = ''
    ft = FIRST_TICK.get(TODAY, {})
    if ft and min(ft.values()) > 7:
        banner = ('<div class="banner" data-en="Intraday data today starts late: 5-minute collection moved from the Pi to this server on 2026-08-26 ~12:04 MX. Daily totals stay complete (inverter cumulative counters). From tomorrow charts cover the full day."'
                  ' data-es="Los datos intradía de hoy comienzan tarde: la colección de 5 min migró del Pi a este servidor el 2026-08-26 ~12:04 MX. Los totales diarios están completos (contadores acumulados). Desde mañana las gráficas cubren todo el día.">'
                  'Intraday data today starts late: 5-minute collection moved from the Pi to this server on 2026-08-26 ~12:04 MX. Daily totals stay complete (inverter cumulative counters). From tomorrow charts cover the full day.</div>')
    return page('Fleet Monitoring', controls() + banner + kpis + ''.join(sections),
                'Live O&amp;M view · 5-minute data · all vendors')


# ------------------------------------------------------- intraday chart
def _inv_color(i, n):
    n = max(n, 1)
    light = 26 + int(38 * (i / max(n - 1, 1))) if n > 1 else 38
    return f'hsl(152,42%,{light}%)'


def intraday_svg(pk, kwp, pr, d):
    invs = HOURLY.get(d, {}).get(pk, {})
    sns = sorted(invs, key=lambda s: inverter_sort(pk, s))
    hours = list(range(6, 21))
    if not sns:
        return ('<p class="note" data-en="No 5-minute samples for this day." '
                'data-es="Sin muestras de 5 minutos para este día.">'
                'No 5-minute samples for this day.</p>')
    stack = {h: [invs[sn].get(h, 0.0) for sn in sns] for h in hours}
    totals = {h: sum(stack[h]) for h in hours}
    irr = IRR_H.get(d, {}).get(pk, {})
    per_sun = kwp * pr                                   # kWh per kWh/m2: nameplate x clean PR
    if pk in DESIGNS:                                    # v372: the design's own month, aged
        per_sun = DESIGNS[pk].factor(dt.date.fromisoformat(d))
    theo = {h: irr[h] * per_sun / 1000.0 for h in hours if irr.get(h) is not None}
    vmax = max(list(totals.values()) + list(theo.values()) + [1.0]) * 1.12
    cloud = CLOUD_H.get(d, {}).get(pk, {})

    W, H, PL, PR_, PB, PT = 940, 260, 52, 46, 30, 14
    plot_w, plot_h = W - PL - PR_, H - PB - PT
    slot = plot_w / len(hours)
    x = lambda h: PL + (h - 6) * slot
    y = lambda v: PT + plot_h - (v / vmax) * plot_h
    yr = lambda p: PT + plot_h - (p / 100.0) * plot_h

    parts = []
    for gv in (0.25, 0.5, 0.75, 1.0):
        vy = y(vmax * gv / 1.12)
        parts.append(f'<line x1="{PL}" y1="{vy:.1f}" x2="{W-PR_}" y2="{vy:.1f}" stroke="#eceef0"/>'
                     f'<text x="{PL-6}" y="{vy+4:.1f}" text-anchor="end" font-size="11" fill="#80868b">{vmax*gv/1.12:,.0f}</text>')
    for gp in (0, 50, 100):
        parts.append(f'<text x="{W-PR_+6}" y="{yr(gp)+4:.1f}" font-size="11" fill="#b9bec4">{gp}</text>')
    bw = slot * 0.62
    for h in hours:
        x0 = x(h) + (slot - bw) / 2
        acc = 0.0
        for idx, v in enumerate(stack[h]):
            if v <= 0:
                continue
            y1_, y0_ = y(acc + v), y(acc)
            parts.append(f'<rect x="{x0:.1f}" y="{y1_:.1f}" width="{bw:.1f}" '
                         f'height="{max(y0_-y1_,0.5):.1f}" fill="{_inv_color(idx, len(sns))}"/>')
            acc += v
        parts.append(f'<text x="{x(h)+slot/2:.1f}" y="{H-10}" text-anchor="middle" font-size="11" fill="#80868b">{h:02d}</text>')
    cpts = [(x(h) + slot / 2, yr(cloud[h])) for h in hours if h in cloud]
    if len(cpts) >= 2:
        dd = ' '.join(f'{"M" if i == 0 else "L"}{px:.1f},{py:.1f}' for i, (px, py) in enumerate(cpts))
        parts.append(f'<path d="{dd}" fill="none" stroke="#9aa1a8" stroke-width="1.6" stroke-dasharray="5 4"/>')
    tpts = [(x(h) + slot / 2, y(theo[h])) for h in sorted(theo)]
    if len(tpts) >= 2:
        dd = ' '.join(f'{"M" if i == 0 else "L"}{px:.1f},{py:.1f}' for i, (px, py) in enumerate(tpts))
        parts.append(f'<path d="{dd}" fill="none" stroke="#1c2733" stroke-width="1.8" stroke-dasharray="7 4"/>')
    svg = f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto">' + ''.join(parts) + '</svg>'
    leg = ['<span class="note" style="margin-right:14px"><span style="color:#9aa1a8">╌╌</span> <span data-en="Cloud cover % (right)" data-es="Nubosidad % (der.)">Cloud cover % (right)</span></span>']
    if tpts:
        leg.append('<span class="note" style="margin-right:14px"><span style="color:#1c2733">╌╌</span> <span data-en="Theoretical (irr × kWp × PR)" data-es="Teórico (irr × kWp × PR)">Theoretical (irr × kWp × PR)</span></span>')
    for idx, sn in enumerate(sns):
        leg.append(f'<span class="note" style="margin-right:12px"><span style="display:inline-block;width:10px;height:10px;background:{_inv_color(idx, len(sns))};border-radius:2px"></span> {esc(inverter_name(pk, sn))}</span>')
    return svg + '<div style="margin-top:6px">' + ''.join(leg) + '</div>'


# ------------------------------------------------------- v317 string layout
# Each PPA plant's drawing with its strings, coloured by each string's
# current against its peers (argia.analytics.string_layout). The layout
# files are server-only (/opt/argia/layouts/<PK>.json + drawing images:
# customer engineering data, the repo is public); a plant without a file
# simply has no card. A file that fails validation is not used and says
# why in the generator log.
LAYOUT_DIR = os.environ.get('ARGIA_LAYOUT_DIR', '/opt/argia/layouts')
try:
    from argia.analytics import string_layout as SLA
    from argia.report import string_layout_html as SLH
except Exception:                                     # noqa: BLE001
    SLA = SLH = None
LAYOUTS, LAYOUT_PROBLEMS, _LAYOUT_IMG = {}, {}, {}


def _load_layouts():
    if SLA is None or not os.path.isdir(LAYOUT_DIR):
        return
    for pk in PLANTS:
        path = os.path.join(LAYOUT_DIR, f'{pk}.json')
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding='utf-8') as fh:
                LAYOUTS[pk] = SLA.load(fh.read(), [sn for sn, _l, _r in CONFIG_INV.get(pk, [])])
        except Exception as e:                        # noqa: BLE001
            LAYOUT_PROBLEMS[pk] = str(e)[:300]
            print(f'monitoring_gen: string layout of {pk} not used: {e}', file=sys.stderr)


_load_layouts()


def layout_images(pk):
    """[(file name, bytes)] of the plant's drawings; the name carries a
    content hash so a new drawing is never served from a browser cache."""
    if pk in _LAYOUT_IMG:
        return _LAYOUT_IMG[pk]
    import hashlib
    out = []
    for d in (LAYOUTS.get(pk) or {}).get('drawings') or []:
        try:
            with open(os.path.join(LAYOUT_DIR, os.path.basename(d['image'])), 'rb') as fh:
                data = fh.read()
        except OSError as e:
            print(f'monitoring_gen: layout image {d["image"]} of {pk}: {e}', file=sys.stderr)
            continue
        out.append((f'layout-{d["id"]}-{hashlib.sha1(data).hexdigest()[:10]}.jpg', data, d['id']))
    _LAYOUT_IMG[pk] = out
    return out


_SS = {}        # date -> plant -> [(ts_mx, sn, str_a, mppt_a)]
_SD = {}        # date -> plant -> {(sn, channel): q_ah}


def _arr(txt):
    return [f(x) for x in txt.split(',')] if txt else []


def string_samples(d):
    if d not in _SS:
        out = {}
        keys = ','.join(f"'{k}'" for k in LAYOUTS)
        if keys:
            try:
                rows = q("SET statement_timeout='30s'; SELECT plant_key, inverter_sn,"
                         " to_char(ts_utc AT TIME ZONE 'America/Mexico_City', 'YYYY-MM-DD HH24:MI'),"
                         " array_to_string(str_a, ',', ''), array_to_string(mppt_a, ',', '')"
                         f" FROM string_sample WHERE plant_key IN ({keys})"
                         f" AND ts_utc >= (DATE '{d}')::timestamp AT TIME ZONE 'America/Mexico_City'"
                         f" AND ts_utc < (DATE '{d}' + 1)::timestamp AT TIME ZONE 'America/Mexico_City'"
                         " ORDER BY ts_utc;")
            except Exception:                         # noqa: BLE001  (table not created yet)
                rows = []
            for r in rows:
                if len(r) < 3:
                    continue
                r = r + [''] * (5 - len(r))
                out.setdefault(r[0], []).append((dt.datetime.strptime(r[2], '%Y-%m-%d %H:%M'), r[1],
                                                 _arr(r[3]), _arr(r[4])))
        _SS[d] = out
    return _SS[d]


def string_daily_ah(d):
    if d not in _SD:
        out = {}
        keys = ','.join(f"'{k}'" for k in LAYOUTS)
        if keys:
            try:
                rows = q("SET statement_timeout='30s'; SELECT plant_key, inverter_sn, channel, q_ah FROM string_daily"
                         f" WHERE prod_date = DATE '{d}' AND kind = 'string' AND plant_key IN ({keys});")
            except Exception:                         # noqa: BLE001
                rows = []
            for r in rows:
                if len(r) >= 4 and f(r[3]) is not None:
                    out.setdefault(r[0], {})[(r[1], r[2])] = f(r[3])
        _SD[d] = out
    return _SD[d]


_HIST = None    # plant -> {date: {(sn, channel): Ah}}  (v318: each string's own normal)


def string_history():
    """Day amp-hours per string channel over the last 70 days: the 5-minute
    record (string_sample, every vendor) where it exists, else the nightly
    Growatt string_daily. One query each, cached for the run."""
    global _HIST
    if _HIST is not None:
        return _HIST
    _HIST = {}
    keys = ','.join(f"'{k}'" for k in LAYOUTS)
    if not keys:
        return _HIST
    since = (dt.date.fromisoformat(TODAY) - dt.timedelta(days=70)).isoformat()
    try:
        for r in q("SET statement_timeout='30s'; SELECT plant_key, inverter_sn, 's' || channel_n, prod_date, q_ah FROM ("
                   " SELECT plant_key, inverter_sn, substring(channel from 2) AS channel_n, prod_date, q_ah FROM string_daily"
                   f" WHERE kind = 'string' AND plant_key IN ({keys}) AND prod_date >= DATE '{since}') x;"):
            if len(r) >= 5 and f(r[4]) is not None:
                _HIST.setdefault(r[0], {}).setdefault(dt.date.fromisoformat(r[3]), {})[(r[1], r[2])] = f(r[4])
    except Exception:                                 # noqa: BLE001
        pass
    for arr, pre in (('str_a', 's'), ('mppt_a', 'm')):
        try:
            rows = q("SET statement_timeout='30s'; SELECT plant_key, inverter_sn,"
                     " (ts_utc AT TIME ZONE 'America/Mexico_City')::date AS d, u.i, round((sum(u.v) * 5 / 60.0)::numeric, 2)"
                     f" FROM string_sample, unnest({arr}) WITH ORDINALITY AS u(v, i)"
                     f" WHERE plant_key IN ({keys}) AND ts_utc >= (DATE '{since}')::timestamp AT TIME ZONE 'America/Mexico_City'"
                     " AND u.v IS NOT NULL AND u.v > 0 GROUP BY 1, 2, 3, 4;")
        except Exception:                             # noqa: BLE001  (table not created yet)
            rows = []
        days = {}
        for r in rows:
            if len(r) >= 5 and f(r[4]) is not None:
                days.setdefault((r[0], r[2]), {})[(r[1], f'{pre}{r[3]}')] = f(r[4])
        for (pk, d), vals in days.items():
            day = _HIST.setdefault(pk, {}).setdefault(dt.date.fromisoformat(d), {})
            if pre == 's':
                for k in [k for k in day if k[1].startswith('s')]:
                    del day[k]                        # the 5-minute record replaces the nightly one that day
            day.update(vals)
    return _HIST


def _per_string(strings, q):
    """History values for MPPT channels are per string (an MPPT carries ``per`` strings)."""
    per = {(s['sn'], s['ch']): int(s.get('per') or 1) for s in strings}
    return {k: (v / per[k] if k in per else v) for k, v in q.items()}


def string_layout_card(pk, d):
    """The v317 / v318 card for one plant-day ('' when the plant has no layout)."""
    lay = LAYOUTS.get(pk)
    if lay is None or SLH is None:
        return ''
    strings = lay['strings']
    labels = {sn: label for sn, label, _r in CONFIG_INV.get(pk, [])}
    imgs = {did: f'{BASE}/{pk.lower()}/{name}' for name, _b, did in layout_images(pk)}
    live = d == TODAY
    smp = string_samples(d).get(pk) or []
    try:
        hist = {day: _per_string(strings, qq) for day, qq in (string_history().get(pk) or {}).items()}
        normal = SLA.normals(strings, hist, dt.date.fromisoformat(d))
        common = dict(img_url=imgs, normal=normal, monitored_inverters=len(CONFIG_INV.get(pk, [])))
        if smp:
            buckets, cur = SLA.series(strings, smp)
            ev = SLA.evaluate(strings, buckets, cur, normal)
            age = int((NOW_MX.replace(tzinfo=None) - max(s[0] for s in smp)).total_seconds() // 60) if live else None
            p = SLH.payload(pk, lay, labels, live=live, source='5min', buckets=buckets, cur=cur, ev=ev,
                            age_min=age, **common)
        else:
            ah = string_daily_ah(d).get(pk) or {}
            if ah:
                p = SLH.payload(pk, lay, labels, live=live, source='daily',
                                day=SLA.evaluate_daily(strings, _per_string(strings, ah), normal), **common)
            else:
                p = SLH.payload(pk, lay, labels, live=live, source='none', **common)
        if tickets_on(pk):                            # v383
            p['tk'] = {'on': True, 'open': TL.layout_open(strings, pk, OPEN_TICKETS), 'day': d,
                       'pn': display_name(PLANTS[pk].get('customer') or pk)}
        return SLH.card(p)
    except Exception as e:                            # noqa: BLE001  (a card must never cost the page)
        print(f'monitoring_gen: string layout card {pk} {d} failed: {e}', file=sys.stderr)
        return ''


# ------------------------------------------- v382 troubleshooting views
# Spec v0.7 section 8 (Plant / Inverters / Strings in W per kWp against the
# EPI design curve). Configuration is server-only (/opt/argia/epi: Arturo's
# annexes, B_m, inverter limits, plant map); a plant without it has no card.
# Closed days are cached in /var/lib/argia/epi (argia.epi.live).
try:
    from argia.epi import config as EPC
    from argia.epi import live as EPL
    from argia.report import epi_views_html as EPH
    EPI_CFG = EPC.load(EPC.EPI_DIR, LAYOUT_DIR)
    EPI_B = EPL.Builder(q, EPI_CFG, MX, NOW_MX, {k: EPL.fingerprint(EPC.EPI_DIR, LAYOUT_DIR, k) for k in EPI_CFG})
except Exception as e:                                # noqa: BLE001
    EPI_CFG, EPI_B = {}, None
    print(f'monitoring_gen: EPI views off: {e}', file=sys.stderr)


EPI_LAST = {}                                         # (plant, day) -> the card's payload, for the inverter table


def pv_day(pk, d):
    """v385: the plant's solar of a day - the daily production row, else (today) the inverters' counters."""
    for dd, e, _x in DAILY.get(pk, []):
        if dd == d and e is not None:
            return e
    invs = _HM.get(d, {}).get(pk, {})
    vals = [max(v for v in by_h.values() if v is not None) for by_h in invs.values()
            if any(v is not None for v in by_h.values())]
    return sum(vals) if vals else None


def meter_payload(pk, d, times=None):
    """v386: the consumption data the troubleshooting card draws (None without validated meter data).
    times = the card's 'HH:MM' axis of day d; grid_kw is the meters' power on it (+ import)."""
    if CONS is None or pk not in MTR.VALIDATED_PLANTS or not any(k[0] == pk for k in METER_DAY):
        return None
    r1 = lambda v: None if v is None else round(v, 1)
    days = []
    for k in range(29, -1, -1):
        dd = (dt.date.fromisoformat(d) - dt.timedelta(days=k)).isoformat()
        m = METER_DAY.get((pk, dd))
        b = MTR.balance(pv_day(pk, dd), m['imp'], m['exp']) if m else None
        days.append((dd, b, ', '.join(sorted(m['basis'])) if m else ''))
    pvh = {}
    for by_h in HOURLY.get(d, {}).get(pk, {}).values():
        for h, v in by_h.items():
            pvh[h] = pvh.get(h, 0.0) + (v or 0.0)
    hours = []
    for h in range(24):
        hm = METER_HOUR.get((pk, d), {}).get(h)
        hours.append(None if hm is None else {'pv': r1(pvh.get(h, 0.0)), 'imp': r1(hm[0]), 'exp': r1(hm[1]),
                                              'used': r1(max(pvh.get(h, 0.0) - hm[1], 0.0))})
    grid = None
    if times:
        day0 = dt.date.fromisoformat(d)
        tu = [dt.datetime.combine(day0, dt.time(int(s[:2]), int(s[3:5])), MX).astimezone(dt.timezone.utc) for s in times]
        per = [MTR.grid_kw_on(ss, tu) for ss in METER_SS.get(pk, [])]
        grid = [None if any(c[i] is None for c in per) else round(sum(c[i] for c in per), 2) for i in range(len(tu))] if per else None
    pack = lambda b: None if b is None else {k: (r1(v) if isinstance(v, float) else v) for k, v in b.items()}
    month = [b for dd, b, _ in days if dd[:7] == d[:7]]
    return {'grid_kw': grid, 'hours': hours, 'today': pack(days[-1][1]),
            'days': [dict(pack(b) or {}, d=dd, basis=bs) for dd, b, bs in days],
            's7': MTR.period_share([b for _dd, b, _ in days[-7:]]), 'sm': MTR.period_share(month),
            'cons_m': r1(sum(b['cons'] for b in month if b and b['ok']))}


def meter_card(pk, d):
    """v385: consumption and solar coverage (grid meter + inverters); '' for plants without a meter."""
    if CONS is None or pk not in MTR.VALIDATED_PLANTS or not any(k[0] == pk for k in METER_DAY):
        return ''
    days = []
    for k in range(29, -1, -1):
        dd = (dt.date.fromisoformat(d) - dt.timedelta(days=k)).isoformat()
        m = METER_DAY.get((pk, dd))
        b = MTR.balance(pv_day(pk, dd), m['imp'], m['exp']) if m else None
        days.append((dd, b, ', '.join(sorted(m['basis'])) if m else ''))
    pvh = {}
    for by_h in HOURLY.get(d, {}).get(pk, {}).values():
        for h, v in by_h.items():
            pvh[h] = pvh.get(h, 0.0) + (v or 0.0)
    hours = {}
    for h, (imp, exp) in METER_HOUR.get((pk, d), {}).items():
        pv = pvh.get(h, 0.0)
        hours[h] = {'used': max(pv - exp, 0.0), 'imp': imp, 'exp': exp}
    return CONS.card(d, hours, days, live=(d == TODAY))


def epi_inv_cols(pk, d, sn):
    """v384: (kWh/kWp, strings producing, EPI-600 day / MTD) cells of the inverter table (' - ' when the
    plant has no EPI configuration or the card was not computed for this day)."""
    p = EPI_LAST.get((pk, d))
    inv = next((i for i in (p or {}).get('inverters', []) if i.get('sn') == sn), None)
    if inv is None:
        return '<td> - </td><td> - </td><td> - </td>'
    pct = lambda x: ' - ' if x is None else f'{100 * min(x, 1.0):.1f}%'     # v399: EPI above 100 % shown as 100 %
    ek = next((r['etoday'] for r in LATEST.get(d, {}).get(pk, []) if r['sn'] == sn), None)
    yld = ' - ' if (ek is None or not inv.get('kwp')) else f"{ek / inv['kwp']:.2f}"
    strs = f"{inv['producing']} / {inv['n_strings']}"
    if inv['producing'] < inv['n_strings']:
        strs = f'<span class="pill bad">{strs}</span>'
    return f'<td>{yld}</td><td>{strs}</td><td>{pct(inv.get("epi600_day"))} / {pct(inv.get("epi600_mtd"))}</td>'


def day_nav(pk, d):
    """v390: the troubleshooting card's own day picker - the neighbouring days that have a page."""
    days = sorted(set(DATES) | {TODAY})
    i = days.index(d) if d in days else None
    return {'day': d, 'today': TODAY, 'first': FIRST_DATE, 'base': f'{BASE}/{pk.lower()}',
            'prev': days[i - 1] if i else None,
            'next': days[i + 1] if i is not None and i + 1 < len(days) else None}


def epi_views_card(pk, d):
    """The v382 card for one plant-day ('' when the plant has no EPI configuration)."""
    if EPI_B is None or pk not in EPI_CFG:
        return ''
    try:
        by_sn = {sn: label for sn, label, _r in CONFIG_INV.get(pk, [])}
        inv_labels = {inv: by_sn.get(sn, inv) for inv, sn in EPI_CFG[pk].sn_of.items()}
        p = EPI_B.card_payload(pk, dt.date.fromisoformat(d), inv_labels)
        if p is None:
            return EPH.pending_card()
        EPI_LAST[(pk, d)] = p                         # v384: the inverter table reads its EPI columns from here
        mp = meter_payload(pk, d, p.get('t'))         # v386: consumption inside this card (Tomasz: no separate card)
        if mp:
            p['cons'] = mp
        if tickets_on(pk):                            # v383
            cfg = EPI_CFG[pk]
            tokens = {u: TL.input_token(c.kind, c.index) for u, c in cfg.channel_of.items()}
            p['tk'] = TL.epi_tickets(p, pk, display_name(PLANTS[pk].get('customer') or pk), OPEN_TICKETS, tokens)
        return EPH.card(pk, p, live=d == TODAY, nav=day_nav(pk, d))
    except Exception as e:                            # noqa: BLE001  (a card must never cost the page)
        print(f'monitoring_gen: EPI views card {pk} {d} failed: {e}', file=sys.stderr)
        return ''


def sev_pill(sev):
    """v305: CRITICAL red, WARNING amber, INFO a grey 'flag' - a possible
    loss without a measured one; shown here, never mailed."""
    s = (sev or '').upper()
    if s == 'INFO':
        return '<span class="pill off" data-en="FLAG" data-es="AVISO" title="no measured loss - not mailed">FLAG</span>'
    return f'<span class="pill {"bad" if s == "CRITICAL" else "warn"}">{esc(s)}</span>'


def alerts_card(pk):
    """Open ledger alerts for one plant - what the daily PDF lists and
    what the maintenance mails announce, on the page people look at."""
    rows = ALERTS_OPEN.get(pk, [])
    if not rows:
        return ('<div class="card"><h2 data-en="Open alerts" data-es="Alertas abiertas">Open alerts</h2>'
                '<p class="note" data-en="No open alerts for this plant." data-es="Sin alertas abiertas para esta planta.">'
                'No open alerts for this plant.</p></div>')
    def ticket_cell(a):
        tk = TICKET_BY_ALERT.get(a.get('key', ''))
        if tk:
            return (f'<a href="/maintenance/t/{esc(tk[0])}/" class="pill good" title="{esc(tk[1])}">{esc(tk[0])}</a>'
                    f'<div class="note">{esc(tk[1].replace("_", " ").lower())}</div>')
        return (f'<a class="note" href="/maintenance/new/?alert={esc(a.get("key", ""))}&amp;plant={esc(pk)}&amp;sn={esc(a["sn"])}"'
                f' data-en="open ticket" data-es="abrir ticket">open ticket</a>')
    trs = ''.join(
        f'<tr><td>{sev_pill(a["sev"])}</td>'
        f'<td>{inverter_html(pk, a["sn"])}</td><td>{esc(alert_phrase(a["metric"]))}</td><td>{esc(a["since"])}</td>'
        f'<td class="wrap-text">{esc(alert_text(a["msg"], pk, a["sn"]))}</td><td>{ticket_cell(a)}</td></tr>' for a in rows)
    n_crit = sum(1 for a in rows if a['sev'] == 'CRITICAL')
    return (f'<div class="card"><h2 data-en="Open alerts ({len(rows)}, {n_crit} critical)"'
            f' data-es="Alertas abiertas ({len(rows)}, {n_crit} críticas)">Open alerts ({len(rows)}, {n_crit} critical)</h2>'
            '<table><tr><th data-en="Severity" data-es="Severidad">Severity</th><th data-en="Inverter" data-es="Inversor">Inverter</th>'
            '<th data-en="Issue" data-es="Problema">Issue</th><th data-en="Since" data-es="Desde">Since</th>'
            '<th class="wrap-text" data-en="Message" data-es="Mensaje">Message</th><th data-en="Ticket" data-es="Ticket">Ticket</th></tr>' + trs + '</table>'
            '<p class="note" data-en="From the alert ledger (daily + snapshot engines). Resolved by the daily run once the condition clears for a whole day."'
            ' data-es="Del registro de alertas (motores diario y de instantáneas). Se resuelven cuando la condición desaparece un día completo.">'
            'From the alert ledger; resolved by the daily run once the condition clears for a whole day.</p></div>')


# ----------------------------------------------------------- plant page
# v386 (Tomasz): every card on the plant page (and the by-string charts inside the troubleshooting
# card) folds and unfolds from its title; the choice is kept in this browser (localStorage, keyed by
# the card's English title, so it holds for every plant and day). Without storage it still folds.
# v387: the documentation page (docs/portal_docs, installed at /docs/ on the portal); '' = no "?" links (demo)
DOCS_BASE = '/docs/'
FOLD_JS = r"""<script>(function(){
function src(h){var a=h.getAttribute('data-en');if(!a){var s=h.querySelector('[data-en]');a=s?s.getAttribute('data-en'):h.textContent;}return a||'';}
function name(h){return src(h).split(' - ')[0].split(' \u00b7 ')[0].split(':')[0].trim().toLowerCase().slice(0,60);}
function key(h){return 'argia_fold:'+name(h);}
var DOCS='__DOCS__', DOC=[['intraday production','intraday'],['troubleshooting','troubleshooting'],['strings on the plant layout','strings'],
 ['inverters','inverters'],['thermal health','thermal'],['open alerts','alerts'],['last 7 days','losses'],['daily reconciliation','reconciliation'],
 ['consumption and solar coverage','consumption'],['epi-600 by string','epi'],['performance','kpis'],['monthly close','reconciliation']];
function docOf(h){var n=name(h);for(var i=0;i<DOC.length;i++){if(n.indexOf(DOC[i][0])===0)return DOC[i][1];}return '';}
function get(k){try{return localStorage.getItem(k)==='1';}catch(e){return false;}}
function put(k,v){try{if(v)localStorage.setItem(k,'1');else localStorage.removeItem(k);}catch(e){}}
function wire(box,h){if(!h||h.getAttribute('data-fold'))return;h.setAttribute('data-fold','1');var k=key(h);
 /* v387: the controls sit beside the title, not inside it - the page's language switch rewrites every
    [data-en] element, which wiped buttons placed inside a title (v386 showed no fold arrow on most cards) */
 var ctl=document.createElement('div');ctl.className='cardctl';
 ctl.style.cssText='position:absolute;top:10px;right:12px;display:flex;gap:6px;align-items:center;z-index:2';
 if(getComputedStyle(box).position==='static')box.style.position='relative';
 h.style.paddingRight='70px';h.style.cursor='pointer';
 var d=DOCS?docOf(h):'';if(d){var q=document.createElement('a');q.href=DOCS+'#'+d;q.className='docq';q.textContent='?';q.target='_blank';q.rel='noopener';
  q.title='How is this calculated? / ¿Cómo se calcula?';
  q.style.cssText='display:inline-block;width:24px;height:24px;line-height:22px;text-align:center;border:1px solid #d6dbe1;border-radius:50%;font-size:13px;font-weight:700;color:#0f6b63;text-decoration:none;background:#fff';
  ctl.appendChild(q);}
 var b=document.createElement('button');b.type='button';b.className='foldbtn';
 b.style.cssText='border:1px solid #d6dbe1;background:#fff;border-radius:6px;padding:0 9px;font-size:13px;line-height:22px;cursor:pointer;color:#5f6368';
 ctl.appendChild(b);box.insertBefore(ctl,box.firstChild);
 function set(c){Array.prototype.forEach.call(box.children,function(ch){if(ch!==h&&ch!==ctl&&ch.tagName!=='SCRIPT'&&!ch.classList.contains('evtip'))ch.style.display=c?'none':'';});
  b.textContent=c?'▸':'▾';b.title=c?'Show / Mostrar':'Hide / Ocultar';b.setAttribute('aria-expanded',c?'false':'true');box.classList.toggle('folded',c);}
 function flip(){var c=!box.classList.contains('folded');set(c);put(k,c);}
 set(get(k));h.addEventListener('click',function(e){if(e.target.closest&&e.target.closest('a'))return;flip();});b.addEventListener('click',flip);}
function run(){document.querySelectorAll('.card').forEach(function(c){var h=c.querySelector(':scope > h2');if(h)wire(c,h);});
 document.querySelectorAll('.evby').forEach(function(c){var h=c.querySelector(':scope > h3');if(h)wire(c,h);});}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',run);else run();
})();</script>"""


def plant_page(pk, d, skin='old'):
    """One plant, one day. d == TODAY -> live page with live KPIs.
    skin='portal' (v211) returns the parts for portal.argia.com.mx:
    {'picker', 'buttons', 'body', 'sub', 'live'} - same content, the
    portal adds its own header and chrome."""
    meta = PLANTS[pk]
    live = d == TODAY
    epi_html = epi_views_card(pk, d)                  # v384: first, its numbers feed the inverter table
    invs = LATEST.get(d, {}).get(pk, [])
    etodays = [i['etoday'] for i in invs if i['etoday'] is not None]
    day_kwh = sum(etodays) if etodays else None
    vend = VENDOR_DAY.get((pk, d))
    stored = next((e for dd, e, _x in DAILY.get(pk, []) if dd == d), None)

    inv_cells = []
    portal = VENDOR_PORTAL.get(str(meta.get('brand', '')).upper())
    peers = peer_ratios({i['sn']: i['etoday'] for i in invs}, RATED.get(pk, {}))
    # v366: on the live day, a unit at 0 W while a sibling produces is down - never "OK"
    zero_now = set(zero_while_producing({i['sn']: i['power_w'] for i in invs
                                         if i['age_min'] <= STALE_MIN and i['power_w'] is not None})) if live else set()
    for i in sorted(invs, key=lambda v: inverter_sort(pk, v['sn'])):
        stale = live and i['age_min'] > STALE_MIN
        fault = i['status'] == 3
        down = i['sn'] in zero_now
        pill_cls = 'bad' if (stale or down) else ('warn' if fault else 'good')
        pill_txt = ('stale' if stale else ('0 W - others produce' if down else ((i['fault'] or 'fault') if fault else 'OK')))
        # Reason column: the catalog's human explanation; normal
        # operating states stay quiet, unknown codes say so honestly.
        detail = ''
        if i['fault'] and (fault or not is_normal_state(meta['brand'],
                                                        i['fault'])):
            detail = explain_fault(meta['brand'], i['fault']) or ''
        peak = PEAK_T.get(d, {}).get(pk, {}).get(i['sn'])
        tnow = ' - ' if i['temp'] is None else f"{i['temp']:.0f}"
        tpk = ' - ' if peak is None else f"{peak:.0f}"
        tcls = temp_class(peak)
        temp = (f'<span class="pill {tcls}">{tnow} / {tpk}</span>' if tcls
                else f'{tnow} / {tpk}')
        pr_ = peers.get(i['sn'])
        pcls = peer_class(pr_)
        peer_txt = ' - ' if pr_ is None else f"{100 * pr_:.0f}%"
        peer_html = (f'<span class="pill {pcls}">{peer_txt}</span>' if pcls
                     else peer_txt)
        pill_html = f'<span class="pill {pill_cls}">{esc(pill_txt)}</span>'
        if portal:
            pill_html = (f'<a class="statlink" href="{esc(portal)}"'
                         f' target="_blank" rel="noopener"'
                         f' title="Open {esc(meta["brand"])} portal">'
                         f'{pill_html}</a>')
        inv_cells.append(
            f'<tr><td>{inverter_html(pk, i["sn"])}</td>'
            f'<td>{pill_html}'
            f'{(" <span class=note>" + esc(detail) + "</span>") if detail else ""}</td>'
            f'<td>{fmt_kw(i["power_w"])}</td><td>{fmt_kwh(i["etoday"])}</td>'
            f'{epi_inv_cols(pk, d, i["sn"])}'
            f'<td>{peer_html}</td>'
            f'<td>{temp}</td><td>{esc(i["last_mx"])}</td></tr>')
    # configured inverters that never answered this day - the dead ones
    seen_sns = {i['sn'] for i in invs}
    for sn, label, rated in CONFIG_INV.get(pk, []):
        if sn in seen_sns:
            continue
        silent_pill = ('<span class="pill bad"'
                       ' data-en="SILENT - no data this day"'
                       ' data-es="SIN DATOS este día">'
                       'SILENT - no data this day</span>')
        if portal:
            silent_pill = (f'<a class="statlink" href="{esc(portal)}"'
                           f' target="_blank" rel="noopener"'
                           f' title="Open {esc(meta["brand"])} portal">'
                           f'{silent_pill}</a>')
        inv_cells.append(
            f'<tr><td>{esc(label)}</td>'
            f'<td>{silent_pill}'
            ' <span class=note data-en="configured active'
            f' ({(rated or 0):,.0f} kW) but never reported" data-es="configurado'
            ' activo pero sin reportar">configured active'
            f' ({(rated or 0):,.0f} kW) but never reported</span></td>'
            '<td> - </td><td> - </td><td> - </td><td> - </td><td> - </td><td> - </td><td> - </td><td> - </td></tr>')
    recon_rows = ''.join(
        f'<tr><td>{esc(r[0])}</td><td>{fmt_kwh(f(r[1]))}</td>'
        f'<td>{fmt_kwh(f(r[2]))}</td><td>{fmt_kwh(f(r[3]))}</td>'
        f'<td>{" - " if f(r[4]) is None else f"{f(r[4]):.0f}%"}</td>'
        f'<td>{" - " if f(r[5]) is None else f"{f(r[5]):+.2f}%"}</td>'
        f'<td class="st-{esc(r[6])}">{esc(r[6])}</td></tr>'
        for r in RECON_D.get(pk, [])[:7])
    daily_rows = ''
    for dd, e, xx in reversed(DAILY.get(pk, [])[-7:]):
        exp, pct, lc = loss_cells(pk, dd, e, xx)
        act_cell = fmt_kwh(e)
        _L = LOSS.get((pk, dd)) or {}
        if _L.get("catchup_kwh"):                    # v276: the day counter froze in a data gap
            act_cell = _tip(f'{fmt_kwh(_L.get("act"))}*', *(loss_tip(pk, dd) or ("", "")))
        daily_rows += (
            f'<tr><td><a href="{BASE + "/" + pk.lower() + "/" if dd == TODAY else f"{BASE}/{pk.lower()}/d/{dd}.html"}">{esc(dd)}</a></td>'
            f'<td>{act_cell}</td><td>{fmt_kwh(exp)}</td><td>{pct}</td>{lc}</tr>')

    maint = MAINT_TODAY.get(pk, [])
    maint_html = ''.join(
        f'<div class="banner info" data-en="Maintenance logged ({esc(m["category"])}{", ongoing" if m["ongoing"] else ""}): {esc(m["note"] or "no note")} - approved customer events become deemed energy in invoicing."'
        f' data-es="Mantenimiento registrado ({esc(m["category"])}): {esc(m["note"] or "sin nota")} - los eventos de cliente aprobados se facturan como energía compensada.">'
        f'Maintenance logged ({esc(m["category"])}): {esc(m["note"] or "no note")}</div>'
        for m in maint) if live else ''

    if live:
        powers = [i['power_w'] for i in invs if i['power_w'] is not None]
        power = sum(powers) / 1000.0 if powers else None
        fresh = len([i for i in invs if i['age_min'] <= STALE_MIN])
        conf_total = len(CONFIG_INV.get(pk, [])) or len(invs)
        cls, len_, les = semaphore(pk)
        kpis = f'''<div class="kpis">
<div class="kpi"><div class="v">{fmt1(power)} kW</div><div class="l" data-en="Power now" data-es="Potencia ahora">Power now</div></div>
<div class="kpi"><div class="v">{fmt_kwh(day_kwh)} kWh</div><div class="l" data-en="Energy today (interval)" data-es="Energía hoy (intervalos)">Energy today (interval)</div></div>
<div class="kpi"><div class="v">{fmt_kwh(vend)} kWh</div><div class="l" data-en="Vendor counter (last snapshot)" data-es="Contador del fabricante">Vendor counter (last snapshot)</div></div>
<div class="kpi"><div class="v">{fresh}/{conf_total}</div><div class="l" data-en="Inverters live / configured" data-es="Inversores en línea / configurados">Inverters live / configured</div></div>
{perf_avail_tiles([pk])}
<div class="kpi"><div class="v"><span class="pill {cls}" data-en="{esc(len_)}" data-es="{esc(les)}">{esc(len_)}</span></div><div class="l">Status</div></div>
</div>'''
        sub = f'{pk} · {meta["kwp"]:,.1f} kWp · {esc(meta["brand"])} · live monitoring'
    else:
        kpis = f'''<div class="kpis">
<div class="kpi"><div class="v">{fmt_kwh(stored if stored is not None else day_kwh)} kWh</div><div class="l" data-en="Energy this day" data-es="Energía del día">Energy this day</div></div>
<div class="kpi"><div class="v">{fmt_kwh(vend)} kWh</div><div class="l" data-en="Vendor daily counter" data-es="Contador diario del fabricante">Vendor daily counter</div></div>
<div class="kpi"><div class="v">{len(invs)}</div><div class="l" data-en="Inverters with data" data-es="Inversores con datos">Inverters with data</div></div>
</div>'''
        sub = f'{pk} · {meta["kwp"]:,.1f} kWp · {esc(meta["brand"])} · {d} (archived day)'

    ref_btn = ref_button(pk)
    ph = photo_uri(pk)
    photo = (f'<img class="pphoto" src="{ph}" alt="{esc(meta["customer"])}"'
             ' loading="lazy">') if ph and live else ''
    live_btn = (f'<a class="btn" href="{BASE}/{pk.lower()}/" data-en="Live" data-es="En vivo">Live</a>' if not live else '')
    body = controls(
        date_picker(pk, d)
        + live_btn
        + ref_btn
        + f'<a class="btn primary" href="{REPORT_BASE}/{pk.lower()}/" '
          'data-en="Open report ↗" data-es="Abrir reporte ↗">Open report ↗</a>')
    if skin == 'portal':
        body = ''
    body += photo + maint_html + completeness_banner(pk, d) + kpis
    body += f'''
<div class="card"><h2 data-en="Intraday production · 60-min buckets · kWh per inverter" data-es="Producción intradía · bloques de 60 min · kWh por inversor">Intraday production · 60-min buckets · kWh per inverter</h2>{intraday_svg(pk, meta['kwp'], meta['pr'], d)}</div>
{meter_card(pk, d) if 'evcard' not in epi_html else ''}
{epi_html}
{string_layout_card(pk, d)}
<div class="card"><h2 data-en="Inverters - {'latest sample' if live else 'last sample of the day'}" data-es="Inversores - última muestra">Inverters - latest sample</h2>
<table><tr><th data-en="Inverter" data-es="Inversor">Inverter</th><th>Status</th><th data-en="Power kW" data-es="Potencia kW">Power kW</th><th>EDay kWh</th><th data-en="kWh/kWp" data-es="kWh/kWp">kWh/kWp</th><th data-en="Strings" data-es="Cadenas">Strings</th><th data-en="EPI-600 day / MTD" data-es="EPI-600 día / mes">EPI-600 day / MTD</th><th data-en="vs peers" data-es="vs pares">vs peers</th><th data-en="°C now / peak" data-es="°C ahora / pico">°C now / peak</th><th data-en="Time MX" data-es="Hora MX">Time MX</th></tr>{''.join(inv_cells)}</table>
<p class="note" data-en="vs peers = this inverter's kWh per rated kW against the median of the plant's other producing inverters (amber < 85%, red < 70% - the inverter_relative alert rule). °C = internal temperature, latest sample / day peak (amber ≥ 65, red ≥ 75). Status comes from the inverter's own status flag; raw vendor state strings are shown as detail. kWh/kWp = energy today over the inverter's kWp (Annex A). Strings = strings with output today / strings. EPI-600 = the troubleshooting card's index, this day / month to date."
 data-es="vs pares = kWh por kW nominal de este inversor contra la mediana de los demás inversores de la planta (ámbar < 85%, rojo < 70%). °C = temperatura interna, última muestra / pico del día (ámbar ≥ 65, rojo ≥ 75). El estado proviene de la bandera del propio inversor. kWh/kWp = energía de hoy entre los kWp del inversor (Anexo A). Cadenas = cadenas con salida hoy / cadenas. EPI-600 = el índice de la tarjeta de diagnóstico, este día / mes a la fecha.">vs peers = kWh per rated kW against the median of the other inverters (amber &lt; 85%, red &lt; 70%). °C = internal temperature, latest / day peak (amber ≥ 65, red ≥ 75). kWh/kWp = energy today over the inverter's kWp (Annex A). Strings = strings with output today / strings. EPI-600 = the troubleshooting card's index, this day / month to date.</p></div>
{thermal_card(pk, d)}
{alerts_card(pk) if live else ''}
<div class="card"><h2 data-en="Last 7 days - production (click a date)" data-es="Últimos 7 días - producción (clic en la fecha)">Last 7 days - production (click a date)</h2>
<table><tr><th data-en="Date" data-es="Fecha">Date</th><th>kWh</th><th data-en="Expected" data-es="Esperado">Expected</th><th>%</th><th data-en="Lost kWh" data-es="Perdido kWh">Lost kWh</th><th data-en="Lost MXN" data-es="Perdido MXN">Lost MXN</th><th data-en="Main cause" data-es="Causa principal">Main cause</th></tr>{daily_rows}</table>
<p class="note" data-en="Expected = what the plant should have made with 100% availability: its healthy neighbours' production that day where they exist, else the weather model. Lost = expected minus actual, split into unavailability, overheating and underperformance; a shortfall under 10% that is not 0 W or heat is normal day-to-day variation and not counted. * = the vendor day counter froze while the data link was down; the actual includes the energy the next night's lifetime counter proved. Hover any figure for how it was calculated. MXN at the PPA tariff (CAPEX: kWh only)." data-es="Esperado = lo que la planta debió producir con 100% de disponibilidad: la producción de sus vecinas sanas ese día donde existen, si no el modelo de clima. Perdido = esperado menos real, en indisponibilidad, sobrecalentamiento y bajo desempeño; una diferencia menor al 10% que no es 0 W ni calor es variación normal y no se cuenta. * = el contador diario se congeló mientras la conexión estaba caída; el real incluye la energía que el contador total de la noche siguiente probó. Pase el cursor sobre cualquier cifra para ver el cálculo. MXN a la tarifa PPA (CAPEX: solo kWh).">Expected = with 100% availability (neighbours, else weather model). Lost = expected minus actual; under 10% not explained by 0 W or heat = normal variation, not counted. * = data gap, actual proved by the next night's lifetime counter. Hover any figure for the calculation.</p></div>
<div class="card"><h2 data-en="Daily reconciliation - interval vs vendor counter" data-es="Conciliación diaria - intervalos vs contador">Daily reconciliation - interval vs vendor counter</h2>
<table><tr><th data-en="Date" data-es="Fecha">Date</th><th data-en="Interval" data-es="Intervalos">Interval</th><th data-en="Vendor" data-es="Fabricante">Vendor</th><th>KPI</th><th data-en="Compl." data-es="Compl.">Compl.</th><th>Δ%</th><th>Status</th></tr>{recon_rows}</table>
<p class="note" data-en="The vendor cumulative counter is the billing control; interval data is analytics. A gap in our collection can never shrink an invoice."
 data-es="El contador acumulado del fabricante es el control de facturación; los intervalos son analítica.">The vendor cumulative counter is the billing control; interval data is analytics.</p></div>'''
    body += FOLD_JS.replace('__DOCS__', DOCS_BASE)    # v386: every card folds; v387: "?" opens its documentation
    if skin == 'portal':
        return {'picker': date_picker(pk, d), 'buttons': live_btn + ref_btn,
                'body': body, 'sub': sub, 'live': live}
    return page(meta['customer'], body, sub, refresh=live)


# ------------------------------------------------------------- PPA page
def ppa_page():
    ppa = [k for k in sorted(PLANTS) if PLANTS[k]['portfolio'] == 'PPA']
    rows = []
    tot_p = tot_e = tot_kwp = 0.0
    mtd_prod = 0.0
    mtd_exp = 0.0
    mtd_pm = 0.0
    exp_known = True
    for pk in ppa:
        meta = PLANTS[pk]
        power, etoday, fresh, total = plant_now(pk)
        cls, len_, les = semaphore(pk)
        tot_p += power or 0
        tot_e += etoday or 0
        tot_kwp += meta['kwp']
        m = MTD.get(pk, {})
        mtd_prod += m.get('prod', 0.0)
        if m.get('exp') is None:
            exp_known = False
        else:
            mtd_exp += m['exp']
            mtd_pm += m.get('pm', 0.0)
        m_exp = m.get('exp')
        m_pct = ' - ' if not m_exp else f"{100*m.get('pm', 0)/m_exp:,.0f}%"
        exp_str = ' - ' if m_exp is None else f'{m_exp:,.0f}'
        rows.append(
            f'<tr><td><a href="{BASE}/{pk.lower()}/">{esc(meta["customer"])}</a> '
            f'<span class="tkey">{pk}</span></td>'
            f'<td>{meta["kwp"]:,.0f}</td><td>{fmt1(power)}</td>'
            f'<td>{fmt_kwh(etoday)}</td>'
            f'<td>{m.get("prod", 0):,.0f}</td>'
            f'<td>{exp_str}</td>'
            f'<td>{m_pct}</td><td>{fresh}/{total}</td>'
            f'<td><span class="pill {cls}">{esc(len_)}</span></td></tr>')
    pct = (100.0 * mtd_pm / mtd_exp) if mtd_exp else None
    rows.append(
        f'<tr style="font-weight:700;background:#fafbfc"><td>TOTAL</td>'
        f'<td>{tot_kwp:,.0f}</td><td>{tot_p:,.1f}</td><td>{tot_e:,.0f}</td>'
        f'<td>{mtd_prod:,.0f}</td>'
        f'<td>{" - " if not mtd_exp else f"{mtd_exp:,.0f}"}</td>'
        f'<td>{" - " if pct is None else f"{pct:,.0f}%"}</td><td></td><td></td></tr>')
    kpis = f'''<div class="kpis">
<div class="kpi"><div class="v">{tot_p:,.1f} kW</div><div class="l" data-en="PPA power right now" data-es="Potencia PPA ahora">PPA power right now</div></div>
<div class="kpi"><div class="v">{tot_e:,.0f} kWh</div><div class="l" data-en="PPA energy today" data-es="Energía PPA hoy">PPA energy today</div></div>
<div class="kpi"><div class="v">{mtd_prod:,.0f} kWh</div><div class="l" data-en="Production - month to date" data-es="Producción - mes en curso">Production - month to date</div></div>
<div class="kpi"><div class="v">{mtd_exp:,.0f} kWh</div><div class="l" data-en="Expected - month to date{'' if exp_known else ' (partial)'}" data-es="Esperado - mes en curso">Expected - month to date</div></div>
<div class="kpi gauge" title="{GAUGE_TIP}">{gauge_svg(pct) if pct is not None else ''}<div class="l" data-en="Production vs expected (MTD)" data-es="Producción vs esperado (MTD)">Production vs expected (MTD)</div></div>
</div>'''
    note = ('<p class="note" data-en="Month-to-date sums come from vendor-counter-verified daily production. Expected is the sum of daily expected values where the KPI pipeline computed them; days without an expected value are excluded from the ratio."'
            ' data-es="Los acumulados del mes provienen de producción diaria verificada contra el contador del fabricante. El esperado suma los valores diarios disponibles.">'
            'Month-to-date sums come from vendor-counter-verified daily production.</p>')
    body = controls() + kpis + (
        '<div class="card"><h2 data-en="All PPA plants - live + month to date" data-es="Plantas PPA - en vivo + mes en curso">All PPA plants - live + month to date</h2>'
        '<table><tr><th data-en="Plant" data-es="Planta">Plant</th><th>kWp</th>'
        '<th data-en="Power kW" data-es="Potencia kW">Power kW</th>'
        '<th data-en="Today kWh" data-es="Hoy kWh">Today kWh</th>'
        '<th data-en="MTD kWh" data-es="Mes kWh">MTD kWh</th>'
        '<th data-en="MTD expected" data-es="Mes esperado">MTD expected</th>'
        '<th data-en="vs exp." data-es="vs esp.">vs exp.</th>'
        '<th data-en="Inverters" data-es="Inversores">Inverters</th><th>Status</th></tr>'
        + ''.join(rows) + '</table>' + note + '</div>')
    return page('PPA Portfolio - Live', body,
                'All PPA plants · live + cumulative month view')


def capex_page():
    """CAPEX mirror of the PPA page. Deliberately a SEPARATE page:
    CAPEX belongs to the customers and may be shared with them; PPA is
    Argia's own business and stays internal (user rule 2026-08-27)."""
    capex = [k for k in sorted(PLANTS) if PLANTS[k]['portfolio'] == 'CAPEX']
    rows = []
    tot_p = tot_e = tot_kwp = 0.0
    mtd_prod = mtd_exp = mtd_pm = 0.0
    for pk in capex:
        meta = PLANTS[pk]
        power, etoday, fresh, total = plant_now(pk)
        cls, len_, les = semaphore(pk)
        tot_p += power or 0
        tot_e += etoday or 0
        tot_kwp += meta['kwp']
        m = MTD.get(pk, {})
        mtd_prod += m.get('prod', 0.0)
        m_exp = m.get('exp')
        if m_exp is not None:
            mtd_exp += m_exp
            mtd_pm += m.get('pm', 0.0)
        m_pct = ' - ' if not m_exp else f"{100*m.get('pm', 0)/m_exp:,.0f}%"
        rows.append(
            f'<tr><td><a href="{BASE}/{pk.lower()}/">{esc(meta["customer"])}</a> '
            f'<span class="tkey">{pk}</span></td>'
            f'<td>{meta["kwp"]:,.0f}</td><td>{fmt1(power)}</td>'
            f'<td>{fmt_kwh(etoday)}</td>'
            f'<td>{m.get("prod", 0):,.0f}</td>'
            f'<td>{" - " if m_exp is None else f"{m_exp:,.0f}"}</td>'
            f'<td>{m_pct}</td><td>{fresh}/{total}</td>'
            f'<td><span class="pill {cls}">{esc(len_)}</span></td></tr>')
    pct = (100.0 * mtd_pm / mtd_exp) if mtd_exp else None
    rows.append(
        f'<tr style="font-weight:700;background:#fafbfc"><td>TOTAL</td>'
        f'<td>{tot_kwp:,.0f}</td><td>{tot_p:,.1f}</td><td>{tot_e:,.0f}</td>'
        f'<td>{mtd_prod:,.0f}</td>'
        f'<td>{" - " if not mtd_exp else f"{mtd_exp:,.0f}"}</td>'
        f'<td>{" - " if pct is None else f"{pct:,.0f}%"}</td><td></td><td></td></tr>')
    kpis = f'''<div class="kpis">
<div class="kpi"><div class="v">{tot_p:,.1f} kW</div><div class="l" data-en="CAPEX power right now" data-es="Potencia CAPEX ahora">CAPEX power right now</div></div>
<div class="kpi"><div class="v">{tot_e:,.0f} kWh</div><div class="l" data-en="CAPEX energy today" data-es="Energía CAPEX hoy">CAPEX energy today</div></div>
<div class="kpi"><div class="v">{mtd_prod:,.0f} kWh</div><div class="l" data-en="Production - month to date" data-es="Producción - mes en curso">Production - month to date</div></div>
<div class="kpi"><div class="v">{mtd_exp:,.0f} kWh</div><div class="l" data-en="Expected - month to date" data-es="Esperado - mes en curso">Expected - month to date</div></div>
<div class="kpi gauge" title="{GAUGE_TIP}">{gauge_svg(pct) if pct is not None else ''}<div class="l" data-en="Production vs expected (MTD)" data-es="Producción vs esperado (MTD)">Production vs expected (MTD)</div></div>
</div>'''
    note = ('<p class="note" data-en="CAPEX plants belong to their owners; these figures are the owners\' production. Month-to-date sums come from vendor-counter-verified daily production."'
            ' data-es="Las plantas CAPEX pertenecen a sus dueños; estas cifras son su producción. Los acumulados del mes provienen de producción diaria verificada contra el contador del fabricante.">'
            'CAPEX plants belong to their owners; these figures are the owners\' production.</p>')
    body = controls() + kpis + (
        '<div class="card"><h2 data-en="CAPEX plants - live + month to date" data-es="Plantas CAPEX - en vivo + mes en curso">CAPEX plants - live + month to date</h2>'
        '<table><tr><th data-en="Plant" data-es="Planta">Plant</th><th>kWp</th>'
        '<th data-en="Power kW" data-es="Potencia kW">Power kW</th>'
        '<th data-en="Today kWh" data-es="Hoy kWh">Today kWh</th>'
        '<th data-en="MTD kWh" data-es="Mes kWh">MTD kWh</th>'
        '<th data-en="MTD expected" data-es="Mes esperado">MTD expected</th>'
        '<th data-en="vs exp." data-es="vs esp.">vs exp.</th>'
        '<th data-en="Inverters" data-es="Inversores">Inverters</th><th>Status</th></tr>'
        + ''.join(rows) + '</table>' + note + '</div>')
    return page('CAPEX Portfolio - Live', body,
                'All CAPEX plants · live + cumulative month view')


def pr_sparkline(pk, w=140, h=30):
    pts = [v for _d, v in PR_TREND.get(pk, [])][-30:]
    if len(pts) < 2:
        return '<span class="note"> - </span>'
    lo, hi = min(pts), max(pts)
    rng = (hi - lo) or 0.01
    step = w / (len(pts) - 1)
    d = ' '.join(f'{"M" if i == 0 else "L"}{i*step:.1f},'
                 f'{h - 3 - (v - lo) / rng * (h - 6):.1f}'
                 for i, v in enumerate(pts))
    return (f'<svg viewBox="0 0 {w} {h}" style="width:{w}px;height:{h}px;'
            f'vertical-align:middle"><path d="{d}" fill="none" '
            'stroke="#1e8e3e" stroke-width="1.6"/></svg>')


def cov_note(cov):
    """v310: under an availability figure, how much of the time had data -
    shown only when it is below COVERAGE_SHOW (a dark plant must be seen)."""
    if cov is None or cov >= COVERAGE_SHOW:
        return ''
    pct = f'{100 * cov:,.0f}%'
    return (f'<div class="tkey" data-en="data {pct} of the time" data-es="datos {pct} del tiempo"'
            f' title="share of the sunny hours with inverter readings">data {pct} of the time</div>')


# v421 (Tomasz, 23 Dec 2026): PR_STC column removed ("pointless"); PPA and CAPEX each get their own summary
# row above the fleet total; Expected and Contract shown side by side, each header explaining its source.
PERF_TIPS = {
    'exp': ("What the plant should have produced with the sun that was actually measured on the same days. "
            "Plants with a HelioScope design: that design (ARGIA Clean) for that sun, aged 0.55 %/yr - see Design "
            "(EPI). Other plants: kWp x measured sun x the plant's expected factor. Weather-adjusted: a cloudy month lowers "
            "it, so a shortfall points at the plant, not the weather.",
            "Lo que la planta debió producir con el sol realmente medido en los mismos días. Plantas con diseño "
            "HelioScope: ese diseño (ARGIA Clean) para ese sol, con envejecimiento de 0.55 %/año - ver Diseño (EPI). "
            "Otras plantas: kWp x sol medido x el factor esperado de la planta. Ajustado al clima: un mes nublado lo baja, así un "
            "faltante apunta a la planta y no al clima."),
    'vsexp': ("Production / Expected kWh. Below 100 % = the plant made less than the measured sun allowed.",
              "Producción / Esperado kWh. Abajo de 100 % = la planta produjo menos de lo que permitía el sol medido."),
    'con': ("The contract's monthly energy (typical weather) spread evenly over the days of the month, for the same "
            "days. A plant without a contract curve shows -. Not weather-adjusted: a cloudy month reads "
            "below contract even when the plant is healthy.",
            "La energía mensual del contrato (clima típico) repartida por igual entre los días del mes, para los mismos "
            "días. Una planta sin curva de contrato muestra -. Sin ajuste al clima: un mes nublado queda "
            "abajo del contrato aunque la planta esté sana."),
    'vscon': ("Production / Contract kWh: the commercial view of the same 30 days.",
              "Producción / Contrato kWh: la vista comercial de los mismos 30 días."),
}


def contract_window(rows, contract):
    """v421: the contract's energy for the days of the performance window, plant by plant.
    rows: (plant_key, 'YYYY-MM-DD') - the same daily_production days the production column sums;
    contract: (plant, year, month) -> monthly contract kWh, spread evenly over the days of the month.
    A plant with any day outside its contract curve gets None (CAPEX plants have no curve). Pure."""
    import calendar as _cal
    import datetime as _dt
    out, missing = {}, set()
    for r in rows:
        if len(r) < 2:
            continue
        try:
            d = _dt.date.fromisoformat(str(r[1])[:10])
        except ValueError:
            continue
        c = contract.get((r[0], d.year, d.month))
        if c is None:
            missing.add(r[0])
            continue
        out[r[0]] = out.get(r[0], 0.0) + c / _cal.monthrange(d.year, d.month)[1]
    return {k: (None if k in missing else out[k]) for k in set(out) | missing}


def _perf_acc():
    return {'kwp': 0.0, 'prod': 0.0, 'exp': 0.0, 'con': 0.0, 'prod_con': 0.0, 'w_pr': 0.0, 'kwp_pr': 0.0,
            'w_av': 0.0, 'kwp_av': 0.0, 'w_cov': 0.0, 'kwp_cov': 0.0, 'n': 0}


def _perf_add(a, kwp, p, con):
    """Adds one plant to a group: energies are sums, PR and availability kWp-weighted (a 155 kWp plant
    must not pull the number as hard as an 818 kWp one); the contract counts only plants that have one. Pure."""
    a['n'] += 1
    a['kwp'] += kwp
    a['prod'] += p.get('prod') or 0.0
    a['exp'] += p.get('exp') or 0.0
    if con is not None:
        a['con'] += con
        a['prod_con'] += p.get('prod') or 0.0
    if p.get('pr') is not None:
        a['w_pr'] += p['pr'] * kwp
        a['kwp_pr'] += kwp
    if p.get('avail') is not None:
        cov = p.get('coverage') if p.get('coverage') is not None else 1.0
        a['w_av'] += p['avail'] * kwp * cov
        a['kwp_av'] += kwp * cov
        a['w_cov'] += kwp * cov
    a['kwp_cov'] += kwp


def _ratio(num, den):
    return ' - ' if not num or not den else f'{100 * num / den:,.0f}%'


def perf_total_row(a, en, es, strong=True):
    """One summary row (a section or the fleet) from _perf_acc. Pure."""
    bg = '#eef3f2' if strong else '#f6f8f9'
    pr = ' - ' if not a['kwp_pr'] else f"{a['w_pr'] / a['kwp_pr']:.3f}"
    av = ' - ' if not a['kwp_av'] else f"{100 * a['w_av'] / a['kwp_av']:,.1f}%"
    cov = cov_note(a['w_cov'] / a['kwp_cov'] if a['kwp_cov'] else None)
    con = ' - ' if not a['con'] else f"{a['con']:,.0f}"
    return (f'<tr style="font-weight:700;background:{bg}">'
            f'<td data-en="{en}" data-es="{es}">{en}</td>'
            f"<td>{a['kwp']:,.0f}</td><td>{pr}</td><td></td><td>{av}{cov}</td>"
            f"<td>{a['prod']:,.0f}</td><td>{a['exp']:,.0f}</td><td>{_ratio(a['prod'], a['exp'])}</td>"
            f"<td>{con}</td><td>{_ratio(a['prod_con'], a['con'])}</td></tr>")


def _perf_th(en, es, tip=None):
    if not tip:
        return f'<th data-en="{en}" data-es="{es}">{en}</th>'
    return (f'<th title="{esc(tip[0])}" data-title-en="{esc(tip[0])}" data-title-es="{esc(tip[1])}"><span data-en="{en}" data-es="{es}">{en}</span>'
            '<span class="ti" tabindex="0" aria-label="definition">i</span></th>')


def perf_table_rows(plants, perf, contract30, link, spark):
    """The rows of the 30-day performance table: PPA plants then their summary row, CAPEX plants then
    theirs, then the fleet total. Pure given cov_note."""
    rows = []
    fleet = _perf_acc()
    sections = [x for x in ('PPA', 'CAPEX') if any(p.get('portfolio') == x for p in plants.values())]
    for section, label_en, label_es in (('PPA', 'PPA total', 'Total PPA'), ('CAPEX', 'CAPEX total', 'Total CAPEX')):
        keys = [k for k in sorted(plants) if plants[k].get('portfolio') == section]
        if not keys:
            continue
        rows.append(f'<tr><td colspan="10" style="font-weight:700;background:#fafbfc">{section}</td></tr>')
        grp = _perf_acc()
        for pk in keys:
            meta = plants[pk]
            p = perf.get(pk, {})
            pr, av = p.get('pr'), p.get('avail')
            prod, exp = p.get('prod'), p.get('exp')
            con = contract30.get(pk)
            pr_cls = ('' if pr is None else
                      (' class="st-PASS"' if pr >= 0.75 else
                       (' class="st-REVIEW"' if pr >= 0.65 else ' class="st-FAIL"')))
            av_cls = ('' if av is None else
                      (' class="st-PASS"' if av >= 0.98 else
                       (' class="st-REVIEW"' if av >= 0.95 else ' class="st-FAIL"')))
            _perf_add(grp, meta['kwp'], p, con)
            _perf_add(fleet, meta['kwp'], p, con)
            rows.append(
                f'<tr><td><a href="{link(pk)}">{esc(meta["customer"])}'
                f'</a> <span class="tkey">{pk}</span></td>'
                f'<td>{meta["kwp"]:,.0f}</td>'
                f'<td{pr_cls}>{" - " if pr is None else f"{pr:.3f}"}</td>'
                f'<td>{spark(pk)}</td>'
                f'<td{av_cls}>{" - " if av is None else f"{100*av:,.1f}%"}{cov_note(p.get("coverage"))}</td>'
                f'<td>{" - " if prod is None else f"{prod:,.0f}"}</td>'
                f'<td>{" - " if exp is None else f"{exp:,.0f}"}</td>'
                f'<td>{_ratio(prod, exp)}</td>'
                f'<td>{" - " if con is None else f"{con:,.0f}"}</td>'
                f'<td>{" - " if con is None else _ratio(prod, con)}</td></tr>')
        n = grp['n']
        if len(sections) > 1:                  # one kind only: its summary would repeat the fleet total
                rows.append(perf_total_row(grp, f'{label_en} ({n} plant{"s" if n != 1 else ""})',
                                       f'{label_es} ({n} planta{"s" if n != 1 else ""})', strong=False))
    rows.append(perf_total_row(fleet, 'FLEET TOTAL / kWp-weighted avg', 'TOTAL FLOTA / prom. ponderado por kWp'))
    return rows


def performance_page(skin='old'):
    """skin='portal' (v213) returns the body without the controls row."""
    rows = perf_table_rows(PLANTS, PERF, CONTRACT30, lambda pk: f'{BASE}/{pk.lower()}/', pr_sparkline)
    head = ('<tr>' + _perf_th('Plant', 'Planta') + '<th>kWp</th>' + _perf_th('Avg PR', 'PR prom.')
            + _perf_th('PR trend (30d)', 'Tendencia PR (30d)') + _perf_th('Availability', 'Disponibilidad')
            + _perf_th('Production kWh', 'Producción kWh')
            + _perf_th('Expected kWh', 'Esperado kWh', PERF_TIPS['exp'])
            + _perf_th('vs exp.', 'vs esp.', PERF_TIPS['vsexp'])
            + _perf_th('Contract kWh', 'Contrato kWh', PERF_TIPS['con'])
            + _perf_th('vs contract', 'vs contrato', PERF_TIPS['vscon']) + '</tr>')
    body = ('' if skin == 'portal' else controls()) + f'''
<div class="card"><h2 data-en="Performance - last 30 days" data-es="Desempeño - últimos 30 días">Performance - last 30 days</h2>
<table>{head}
{''.join(rows)}</table>
<p class="note" data-en="Expected kWh is weather-adjusted (what the measured sun allowed: the plant's HelioScope design, or kWp x sun x expected factor where there is none); Contract kWh is the contract curve for the same days (typical weather). Hover a column title for its definition. PR and availability come from the daily KPI pipeline (vendor-counter-verified energy). Summary rows add up energy and weight PR and availability by kWp. Bands: PR green ≥0.75, amber 0.65–0.75; availability green ≥98% (IEC 63019), amber 95–98%. A PR needs at least 7 days in the window and a day above 1.05 is an input error, not a value ( - ). Availability (v310): 15-minute steps with the sun above 15°; an inverter producing is available, one at 0 W is not; time without readings is unknown unless the inverter's own day counter proves it produced, or - when the whole plant went silent (internet down) - the plant's energy as the vendor reported it once back online reaches its normal; unknown time is left out and shown as 'data x% of the time', never counted as an outage. Next: degradation vs the ≤0.4%/yr warranty."
 data-es="Esperado kWh está ajustado al clima (lo que permitía el sol medido: el diseño HelioScope de la planta, o kWp x sol x factor esperado donde no lo hay); Contrato kWh es la curva del contrato para los mismos días (clima típico). Pase el cursor sobre el título de una columna para ver su definición. PR y disponibilidad provienen del pipeline diario de KPI. Las filas de resumen suman la energía y ponderan PR y disponibilidad por kWp. Bandas: PR verde ≥0.75, ámbar 0.65–0.75; disponibilidad verde ≥98% (IEC 63019). Un PR necesita al menos 7 días en la ventana y un día arriba de 1.05 es un error de entrada, no un valor ( - ). Disponibilidad (v310): pasos de 15 minutos con el sol arriba de 15°; un inversor produciendo está disponible, uno en 0 W no; el tiempo sin lecturas es desconocido salvo que el contador diario del propio inversor pruebe que produjo, o - si toda la planta quedó sin señal (internet caído) - la energía que el proveedor reportó al volver la conexión alcance su normal; el tiempo desconocido queda fuera y se muestra como 'datos x% del tiempo', nunca como paro.">
Expected kWh is weather-adjusted; Contract kWh is the contract curve for the same days.</p></div>'''
    if skin == 'portal':
        return body
    return page('Performance', body,
                '30-day PR · availability · production vs expected')


# v421: the contract curve over the same daily_production days as the production column
CONTRACT30 = contract_window(q("SELECT plant_key, prod_date::text FROM daily_production"
                              f" WHERE prod_date >= DATE '{TODAY}' - 30;"), CONTRACT_M)


def recon_split(recon_m):
    """v242 (Mirek's QA): the rows that need a decision - an OPEN
    month (no closer yet) - apart from the closed, invoiced archive.
    Pure; order preserved (newest first)."""
    open_rows = [r for r in recon_m if not (r[5] or '').strip()]
    closed = [r for r in recon_m if (r[5] or '').strip()]
    return open_rows, closed


def recon_csv(recon_m, recon_d):
    """The two reconciliation tables as CSV text (UTF-8, comma, quoted)
    - the accountant's export Mirek asked for. Pure."""
    import csv as _csv
    import io as _io
    out = _io.StringIO()
    w = _csv.writer(out)
    w.writerow(['table', 'month_or_date', 'plant', 'billing_or_kpi_kwh', 'basis', 'status',
                'closed_by', 'interval_kwh', 'vendor_kwh', 'completeness_pct', 'variance_pct', 'note'])
    for pk, m, bill, basis, st, closed, note in recon_m:
        w.writerow(['monthly', m, pk, bill, basis, st, closed, '', '', '', '', note])
    for pk in sorted(recon_d):
        for r in recon_d[pk]:
            w.writerow(['daily', r[0], pk, r[3], '', r[6], '', r[1], r[2], r[4], r[5], r[7]])
    return out.getvalue()


RECON_LEGEND_EN = (
    "How the four checks work. The monthly close compares independent energy counters: "
    "CHECK 2 = Σ of the vendor's daily counters vs the vendor's monthly counter; "
    "CHECK 4 = the vendor's monthly counter vs the delta of the inverters' lifetime registers; "
    "CHECK 3 = Σ of the daily inverter-counter references vs that lifetime delta. "
    "These are the HARD checks: agreement within 0.5% is PASS, within 1.5% REVIEW, beyond 1.5% FAIL. "
    "CHECK 1 = our own 5-minute telemetry summed vs the counters - it measures how much of the day WE captured "
    "(completeness), not how much the plant produced; when completeness is under 95% an undercount is expected, "
    "so CHECK 1 informs and never fails a close on its own. That is why '−21% at 69.6% completeness' can sit next to "
    "a PASS: the billing figure comes from the counters, which cover the whole month. "
    "Billing basis, in order of preference: Σ inverter-counter daily references (every day covered) → lifetime delta → "
    "vendor monthly → Σ vendor daily → interval sum (last resort, always REVIEW). A PASS month closes automatically and "
    "unlocks its invoice annex; REVIEW/FAIL wait for a person.")
RECON_LEGEND_ES = (
    "Cómo funcionan las cuatro verificaciones. El cierre mensual compara contadores de energía independientes: "
    "CHECK 2 = Σ de los contadores diarios del fabricante vs su contador mensual; "
    "CHECK 4 = contador mensual del fabricante vs el delta de los registros de vida de los inversores; "
    "CHECK 3 = Σ de las referencias diarias de contadores de inversor vs ese delta de vida. "
    "Estas son las verificaciones DURAS: acuerdo dentro de 0.5% es PASS, dentro de 1.5% REVIEW, más allá FAIL. "
    "CHECK 1 = nuestra telemetría de 5 minutos sumada vs los contadores - mide cuánto del día capturamos NOSOTROS "
    "(completitud), no cuánto produjo la planta; con completitud bajo 95% se espera un subconteo, así que CHECK 1 informa "
    "y nunca reprueba un cierre por sí sola. Por eso '−21% con 69.6% de completitud' puede estar junto a un PASS: la cifra "
    "facturable viene de los contadores, que cubren todo el mes. "
    "Base de facturación, en orden de preferencia: Σ referencias diarias de contadores de inversor (todos los días cubiertos) → "
    "delta de vida → mensual del fabricante → Σ diario del fabricante → suma de intervalos (último recurso, siempre REVIEW). "
    "Un mes PASS cierra automáticamente y desbloquea su anexo de factura; REVIEW/FAIL esperan a una persona.")


def _recon_m_row(pk, m, bill, basis, st, closed, note):
    return (f'<tr data-plant="{esc(pk)}" data-status="{esc(st)}"><td>{esc(m)}</td><td>{esc(pk)}</td><td>{fmt_kwh(f(bill))}</td>'
            f'<td>{esc(basis)}</td><td class="st-{esc(st)}">{esc(st)}</td>'
            f'<td>{esc(closed) or "<span class=note>open</span>"}</td>'
            f'<td>{"<span class=pill>invoice unlocked</span>" if closed else "<span class=pill off>locked until close</span>"}</td>'
            f'<td class="note recnote" title="{esc(note)}">{esc(note)}</td></tr>')


RECON_M_HEAD = ('<tr><th data-en="Month" data-es="Mes">Month</th><th data-en="Plant" data-es="Planta">Plant</th>'
                '<th data-en="Billing kWh" data-es="kWh facturables">Billing kWh</th><th data-en="Basis" data-es="Base">Basis</th>'
                '<th>Status</th><th data-en="Closed by" data-es="Cerrado por">Closed by</th>'
                '<th data-en="Invoice annex" data-es="Anexo de factura">Invoice annex</th><th data-en="Note" data-es="Nota">Note</th></tr>')

RECON_JS = """<script>
(function(){function apply(){var p=document.getElementById('rf_plant').value,s=document.getElementById('rf_status').value;
 document.querySelectorAll('tr[data-plant]').forEach(function(tr){tr.style.display=((!p||tr.dataset.plant===p)&&(!s||tr.dataset.status===s))?'':'none';});}
 ['rf_plant','rf_status'].forEach(function(id){var e=document.getElementById(id);if(e)e.addEventListener('change',apply);});})();
</script>"""

RECON_NOTE_CSS = '<style>.recnote{white-space:normal;max-width:520px;min-width:260px;line-height:1.4;text-align:left}</style>'


def recon_page(skin='old'):
    """skin='portal' (v213) returns the body without the controls row;
    the annex link then points at /report/invoices/.
    v242 (Mirek's QA): open months first, the closed archive collapsed,
    a plant/status filter, full notes (they were cut at 60 characters
    on the server - the FAIL row lost the word 'billing'), the four
    checks explained on the page, CSV export."""
    d_rows = []
    for pk in sorted(RECON_D):
        for r in RECON_D[pk][:5]:
            d_rows.append(
                f'<tr data-plant="{esc(pk)}" data-status="{esc(r[6])}"><td>{esc(r[0])}</td><td>{pk}</td>'
                f'<td>{fmt_kwh(f(r[1]))}</td><td>{fmt_kwh(f(r[2]))}</td>'
                f'<td>{fmt_kwh(f(r[3]))}</td>'
                f'<td>{" - " if f(r[4]) is None else f"{f(r[4]):.0f}%"}</td>'
                f'<td>{" - " if f(r[5]) is None else f"{f(r[5]):+.2f}%"}</td>'
                f'<td class="st-{esc(r[6])}">{esc(r[6])}</td>'
                f'<td class="note recnote" title="{esc(r[7])}">{esc(r[7])}</td></tr>')
    open_rows, closed_rows = recon_split(RECON_M)
    m_open = ''.join(_recon_m_row(*r) for r in open_rows)
    m_closed = ''.join(_recon_m_row(*r) for r in closed_rows)
    plants_opt = ''.join(f'<option value="{esc(k)}">{esc(k)}</option>' for k in sorted(PLANTS))
    status_opt = ''.join(f'<option value="{st}">{st}</option>' for st in ('PASS', 'REVIEW', 'FAIL', 'NO_DATA'))
    inv = '/report/invoices/' if skin == 'portal' else '/invoices/'
    filt = ('<div class="recfilter" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:0 0 10px">'
            f'<label class="note"><span data-en="Plant" data-es="Planta">Plant</span> <select id="rf_plant"><option value=""> - </option>{plants_opt}</select></label>'
            f'<label class="note">Status <select id="rf_status"><option value=""> - </option>{status_opt}</select></label>'
            '<a class="btn" href="reconciliation.csv" download data-en="Download CSV" data-es="Descargar CSV" style="margin-left:auto">Download CSV</a></div>')
    no_open = ('<tr><td colspan="8" class="note" data-en="No open month - every closed month is in the archive below." '
               'data-es="Ningún mes abierto - todos los meses cerrados están en el archivo de abajo.">No open month - every closed month is in the archive below.</td></tr>')
    no_closed = ('<tr><td colspan="8" class="note" data-en="No monthly close yet. The first close (August) runs automatically on Sep 1 at 06:10 MX." '
                 'data-es="Aún no hay cierre mensual. El primero (agosto) corre el 1 de septiembre a las 06:10 MX.">No monthly close yet.</td></tr>')
    body = ('' if skin == 'portal' else controls(
        f'<a class="btn" href="{inv}" data-en="Invoice annexes"'
        ' data-es="Anexos de facturación">Invoice annexes</a>')) + f'''
{RECON_NOTE_CSS}
<div class="card"><h2 data-en="Monthly close - the invoice gate" data-es="Cierre mensual - la puerta de facturación">Monthly close - the invoice gate</h2>
{filt}
<h3 style="margin:6px 0" data-en="Open - waiting for a decision" data-es="Abiertos - esperan decisión">Open - waiting for a decision</h3>
<table>{RECON_M_HEAD}
{m_open or no_open}</table>
<details style="margin-top:12px"><summary style="cursor:pointer;font-weight:600" data-en="Closed and invoiced - {len(closed_rows)} plant-months" data-es="Cerrados y facturados - {len(closed_rows)} planta-meses">Closed and invoiced - {len(closed_rows)} plant-months</summary>
<table>{RECON_M_HEAD}
{m_closed or no_closed}</table></details>
<p class="note" data-en="A PASS month closes automatically; REVIEW/FAIL wait for a manual close. Approved customer-maintenance events add deemed energy to billing."
 data-es="Un mes PASS cierra automáticamente; REVIEW/FAIL esperan cierre manual. Los eventos de mantenimiento de cliente aprobados agregan energía compensada.">
A PASS month closes automatically; REVIEW/FAIL wait for a manual close.</p>
<p class="note" data-en="{esc(RECON_LEGEND_EN)}" data-es="{esc(RECON_LEGEND_ES)}">{esc(RECON_LEGEND_EN)}</p></div>
<div class="card"><h2 data-en="Daily reconciliation - last days, all plants" data-es="Conciliación diaria - últimos días, todas las plantas">Daily reconciliation - last days, all plants</h2>
<table><tr><th data-en="Date" data-es="Fecha">Date</th><th data-en="Plant" data-es="Planta">Plant</th><th data-en="Interval" data-es="Intervalos">Interval</th><th data-en="Vendor" data-es="Fabricante">Vendor</th><th>KPI</th><th>Compl.</th><th>Δ%</th><th>Status</th><th data-en="Note" data-es="Nota">Note</th></tr>
{''.join(d_rows)}</table></div>{RECON_JS}'''
    if skin == 'portal':
        return body
    return page('Reconciliation', body,
                'Four-check energy reconciliation · vendor counters are the billing control')


# ------------------------------------------------------- portfolio map
# /portfolio/ - the whole fleet on one interactive map (v177, Tomasz
# 2026-09-02): zoomable, circle area tracks kWp, lifetime + today's
# money, click-through to each plant's performance report. Gated as
# 'financial' in auth (it shows fleet-wide PPA revenue). Regenerates
# with this script every 5 minutes, so "generating now" is real.

# ARGIA Solar head office, León. Coordinates are the Google Maps place
# record for "ARGIA MÉXICO" (the !3d/!4d pair in its share URL), supplied
# by Tomasz on 2026-09-04 - v186's colonia-level estimate was ~5 km off.
OFFICE = {
    'lat': 21.1731665, 'lon': -101.7041698,
    'name': 'ARGIA',
    'lines': ['Provincias del Campestre 1904-4',
              'Balcones del Campestre',
              'León, Guanajuato · C.P. 37138'],
    'url': 'https://www.argia.com.mx',
}


def display_name(customer):
    """Human name for the map - never the plant code (Tomasz, v177.1:
    'do not use the code names like GTO1'). 'TAIGENE PPA roof (Leon,
    GTO)' -> 'Taigene'; short all-caps acronyms (SAG, SMS) survive.
    Pure."""
    s = str(customer or '').split('(')[0].split(',')[0]
    for cut in (' PPA', ' CAPEX', ' roof', ' land'):
        i = s.find(cut)
        if i > 0:
            s = s[:i]
    parts = s.strip().split()
    if len(parts) == 1 and len(parts[0]) <= 3 and parts[0].isupper():
        return parts[0]                          # SAG, SMS stay acronyms
    return ' '.join('-'.join(p[:1].upper() + p[1:].lower()
                             for p in w.split('-')) for w in parts)


def plant_city(customer):
    """City/state from the customer string: 'TAIGENE PPA roof (Leon,
    GTO)' -> 'Leon, GTO'. Empty when no parenthesis. Pure."""
    import re as _re
    m = _re.search(r'\(([^)]+)\)\s*$', str(customer or ''))
    return m.group(1).strip() if m else ''


def circle_px(kwp):
    """Marker DIAMETER in px. sqrt scale so circle AREA tracks kWp -
    a linear radius would make GTO1 look 5x SLP1 instead of ~2x.
    Clamped so MEX3 (155 kWp) stays clickable and GTO1 (818) does not
    swallow the map. Pure."""
    import math
    d = 16.0 + 48.0 * math.sqrt(max(float(kwp or 0), 0.0) / 850.0)
    return int(round(max(24.0, min(64.0, d))))


def map_status(age_min, kwh_today, in_window, units_down=0):
    """('live'|'partial'|'stale'|'dark'|'night', tile-pill class). Same
    thresholds the alert mailer uses (STALE_MIN, production window):
    the map must never disagree with the alerts. v366: ``units_down`` =
    inverters at 0 W while a sibling produces, or with an open critical
    device alert - such a plant is 'partial' (amber), never 'live'. Pure."""
    if not in_window:
        return 'night', 'off'
    if age_min is None or (kwh_today or 0) <= 0:
        return 'dark', 'bad'
    if age_min > STALE_MIN:
        return 'stale', 'warn'
    if units_down:
        return 'partial', 'warn'
    return 'live', 'good'


def portfolio_rows():
    """One dict per active plant with everything the map needs."""
    geo = {r[0]: (f(r[1]), f(r[2]), f(r[3]), r[4]) for r in q(
        "SELECT plant_key, lat, lon, coalesce(tariff_mxn_per_kwh,0),"
        " coalesce(brand,'') FROM plant WHERE active;") if len(r) >= 5}
    # lifetime energy + revenue: month tariff from contract_monthly
    # when set, else the plant's flat tariff (same fallback order as
    # tariff_for in report_gen - the invoices' rule)
    life = {r[0]: (f(r[1]) or 0, f(r[2]) or 0) for r in q(
        "SELECT d.plant_key, sum(d.energy_kwh),"
        " sum(d.energy_kwh * coalesce(nullif(cm.tariff_mxn,0),"
        "     p.tariff_mxn_per_kwh, 0))"
        " FROM daily_production d"
        " JOIN plant p ON p.plant_key = d.plant_key"
        " LEFT JOIN contract_monthly cm ON cm.plant_key = d.plant_key"
        "  AND cm.year = extract(year FROM d.prod_date)::int"
        "  AND cm.month = extract(month FROM d.prod_date)::int"
        " GROUP BY 1;") if len(r) >= 3}
    rep2 = repeat_cte("now() - interval '2 days'")
    today_e = {r[0]: (f(r[1]) or 0, f(r[2])) for r in q(
        f"WITH {rep2} SELECT s.plant_key, coalesce(sum(s.e),0), min(s.age_min)"
        " FROM (SELECT plant_key, inverter_sn, max(etoday_kwh) AS e,"
        "  extract(epoch FROM now() - max(ts_utc))/60 AS age_min"
        f" FROM telemetry WHERE {MX_D} = '{TODAY}'"
        f"  AND (etoday_kwh IS NOT NULL OR power_w IS NOT NULL) AND {not_repeat()}"
        " GROUP BY 1, 2) s GROUP BY 1;") if len(r) >= 3}
    live_kw = {r[0]: f(r[1]) or 0 for r in q(
        f"WITH {rep2} SELECT plant_key, sum(power_w)/1000.0 FROM ("
        " SELECT DISTINCT ON (plant_key, inverter_sn) plant_key, power_w"
        " FROM telemetry WHERE ts_utc > now() - interval '30 minutes'"
        f"  AND power_w IS NOT NULL AND {not_repeat()}"
        " ORDER BY plant_key, inverter_sn, ts_utc DESC) t GROUP BY 1;")
        if len(r) >= 2}
    # current-month tariff for "today's money"
    cur_tariff = {r[0]: f(r[1]) or 0 for r in q(
        "SELECT p.plant_key, coalesce(nullif(cm.tariff_mxn,0),"
        " p.tariff_mxn_per_kwh, 0) FROM plant p"
        " LEFT JOIN contract_monthly cm ON cm.plant_key = p.plant_key"
        f" AND cm.year = {NOW_MX.year} AND cm.month = {NOW_MX.month};")
        if len(r) >= 2}
    in_window = WINDOW[0] <= NOW_MX.hour < WINDOW[1]
    rows = []
    for pk, meta in sorted(PLANTS.items()):
        lat, lon, _t, brand = geo.get(pk, (None, None, 0, ''))
        if lat is None or lon is None:
            continue            # a plant without coordinates cannot plot
        e_today, age = today_e.get(pk, (0.0, None))
        life_kwh, life_mxn = life.get(pk, (0.0, 0.0))
        is_ppa = meta['portfolio'] == 'PPA'
        tariff = cur_tariff.get(pk, 0.0) if is_ppa else 0.0
        _now = [i for i in LATEST.get(TODAY, {}).get(pk, []) if i['age_min'] <= STALE_MIN and i['power_w'] is not None]
        down = set(zero_while_producing({i['sn']: i['power_w'] for i in _now})) | {a['sn'] or '*' for a in device_alerts(pk)}
        status, pill = map_status(age, e_today, in_window, len(down))
        rows.append({
            'key': pk, 'name': meta['customer'],
            'label': display_name(meta['customer']),
            'city': plant_city(meta['customer']), 'brand': brand,
            'ppa': is_ppa, 'kwp': meta['kwp'], 'lat': lat, 'lon': lon,
            'px': circle_px(meta['kwp']),
            'today_kwh': round(e_today, 1),
            'today_mxn': round(e_today * tariff, 0) if is_ppa else None,
            'live_kw': round(live_kw.get(pk, 0.0), 1),
            'life_mwh': round(life_kwh / 1000.0, 1),
            'life_mxn': round(life_mxn, 0) if is_ppa else None,
            'status': status, 'pill': pill,
            'photo': photo_uri(pk, thumb=True),
            # per-plant CO2 (SAG's contracted factor differs, v186) so
            # the tiles can follow the legend selection (v213)
            'co2_t': round(life_kwh / 1000.0 * co2_factor(None, pk), 1),
        })
    return rows


def portfolio_page(skin='old'):
    """skin='portal' (v210) returns the map body without the old
    controls row, for portal.argia.com.mx/map/."""
    import json
    rows = portfolio_rows()
    # Solargis / Global Solar Atlas PVOUT overlay (v182, Tomasz):
    # a one-time colorized raster + bounds JSON generated from the free
    # Mexico GeoTIFF (CC BY 4.0). The page renders fine without it.
    pv_bounds = None
    try:
        with open(os.path.join(OUTROOT, 'portfolio', 'assets',
                               'pvout_mexico.json'),
                  encoding='utf-8') as fh:
            pv_bounds = json.load(fh).get('bounds')
    except (OSError, ValueError):
        pv_bounds = None
    if pv_bounds and not os.path.exists(os.path.join(
            OUTROOT, 'portfolio', 'assets', 'pvout_mexico.png')):
        pv_bounds = None
    if pv_bounds:
        pv_js = (
            "var pv=L.imageOverlay('/portfolio/assets/pvout_mexico.png',"
            + json.dumps(pv_bounds) + ",{opacity:.55,attribution:"
            "'PVOUT &copy; Global Solar Atlas 2.0 / Solargis "
            "(World Bank), CC BY 4.0'});"
        )
        pv_overlays = "{'Solar potential (PVOUT)': pv}"
        pv_legend = (
            '&nbsp; <span style="white-space:nowrap">'
            '<span data-en="Solar potential" data-es="Potencial solar">'
            'Solar potential</span> 3.0 <span style="display:'
            'inline-block;width:110px;height:9px;border-radius:5px;'
            'vertical-align:middle;background:linear-gradient(90deg,'
            '#fffacd,#ffe082,#ffb43c,#fa821e,#e65014,#c8281e,#a00a28,'
            '#6e003c)"></span> 5.8 kWh/kWp·<span data-en="day" '
            'data-es="día">day</span> · PVOUT © Global Solar Atlas '
            '2.0 / Solargis</span>'
        )
    else:
        pv_js, pv_overlays, pv_legend = '', 'null', ''
    tot_kwp = sum(r['kwp'] for r in rows)
    tot_live = sum(r['live_kw'] for r in rows)
    tot_today = sum(r['today_kwh'] for r in rows)
    tot_today_mxn = sum(r['today_mxn'] or 0 for r in rows)
    # per plant - SAG's contracted factor differs from the national one,
    # so a single fleet scalar would overstate the total (v186)
    co2 = sum(r['life_mwh'] * co2_factor(None, r['key']) for r in rows)
    n_live = sum(1 for r in rows if r['status'] in ('live', 'partial'))
    data_js = json.dumps(rows, ensure_ascii=False)
    office_js = json.dumps(OFFICE, ensure_ascii=False)
    # v177.1 (Tomasz): NO lifetime tiles up top - they crowded the row
    # (lifetime figures stay on each plant's hover card); values must
    # fit their tile, so .tval scales down instead of overflowing.
    # v213 (Tomasz): the tiles total whatever the legend has ticked -
    # the server renders the all-plants figures, map_tiles() in the
    # browser recomputes them from P on every toggle.
    tiles = f'''<div class="tiles" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:10px;margin:8px 0 12px">
<div class="tile"><div class="tlab" data-en="Installed capacity" data-es="Capacidad instalada">Installed capacity</div><div class="tval" id="mt_kwp">{tot_kwp:,.0f} kWp</div><div class="tsub"><span id="mt_n">{len(rows)}</span> <span data-en="plants selected" data-es="plantas seleccionadas">plants selected</span></div></div>
<div class="tile {'good' if n_live else 'off'}" id="mt_live_tile"><div class="tlab" data-en="Generating now" data-es="Generando ahora">Generating now</div><div class="tval" id="mt_live">{tot_live:,.0f} kW</div><div class="tsub"><span id="mt_nlive">{n_live}/{len(rows)}</span> <span data-en="plants live" data-es="plantas en vivo">plants live</span></div></div>
<div class="tile"><div class="tlab" data-en="Energy today" data-es="Energía hoy">Energy today</div><div class="tval" id="mt_today">{tot_today:,.0f} kWh</div><div class="tsub" data-en="live, preliminary" data-es="en vivo, preliminar">live, preliminary</div></div>
<div class="tile"><div class="tlab" data-en="PPA revenue today" data-es="Ingreso PPA hoy">PPA revenue today</div><div class="tval" id="mt_mxn">≈{tot_today_mxn:,.0f} MXN</div><div class="tsub" data-en="accrual est., sin IVA" data-es="estimado, sin IVA">accrual est., sin IVA</div></div>
<div class="tile"><div class="tlab">CO₂ <span data-en="avoided" data-es="evitado">avoided</span></div><div class="tval" id="mt_co2">≈{co2:,.0f} t</div><div class="tsub" data-en="lifetime · SEMARNAT/CRE grid factor" data-es="histórico · factor de red SEMARNAT/CRE">lifetime · SEMARNAT/CRE grid factor</div></div>
</div>'''
    # plant legend under the map (v183, Tomasz): every plant with
    # name, code, city, kWp and an include/exclude checkbox, split
    # PPA / CAPEX, dots in the marker colors + status ring.
    _ST_RING = {'live': '#1e8e3e', 'partial': '#f9ab00', 'stale': '#f9ab00',
                'dark': '#c5221f', 'night': '#9aa0a6'}

    def _leg_rows(subset):
        out = []
        for r in subset:
            fill = '#2563eb' if r['ppa'] else '#0d9488'
            ring = _ST_RING.get(r['status'].split()[0], '#9aa0a6')
            sub = ' · '.join(x for x in (r['key'], r['city'],
                             f"{r['kwp']:,.0f} kWp") if x)
            out.append(
                '<label class="lrow">'
                f'<input type="checkbox" class="ptog" data-k="{r["key"]}"'
                ' checked>'
                f'<span class="ldot" style="background:{fill};'
                f'border-color:{ring}"></span>'
                f'<span><b>{esc(r["label"])}</b>'
                f'<span class="lsub">{esc(sub)}</span></span></label>')
        return ''.join(out)

    ppa_rows = [r for r in rows if r['ppa']]
    cap_rows = [r for r in rows if not r['ppa']]
    # v279: no CAPEX group when there is no CAPEX plant (the demo)
    cap_legend = (f"""<div><h2 style="font-size:13px;margin:0 0 6px;color:#0d9488"><label class="lrow" style="padding:0"><input type="checkbox" class="gtog" data-g="capex" checked> <span data-en="CAPEX plants" data-es="Plantas CAPEX">CAPEX plants</span></label></h2>
{_leg_rows(cap_rows)}</div>""" if cap_rows else '')
    legend_card = f"""<div class="card" style="margin-top:10px;padding:14px 18px">
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:6px 26px">
<div><h2 style="font-size:13px;margin:0 0 6px;color:#2563eb"><label class="lrow" style="padding:0"><input type="checkbox" class="gtog" data-g="ppa" checked> <span data-en="PPA plants" data-es="Plantas PPA">PPA plants</span></label></h2>
{_leg_rows(ppa_rows)}</div>
{cap_legend}
</div>
<p class="note" style="margin:8px 0 0" data-en="The map opens with the PPA plants; tick or untick plants or a whole group - the tiles above total the selection, and the choice is remembered in this browser."
 data-es="El mapa abre con las plantas PPA; marque o desmarque plantas o un grupo completo - los mosaicos de arriba suman la selección y se recuerda en este navegador.">
The map opens with the PPA plants; tick or untick plants or a whole group - the tiles above total the selection, and the choice is remembered in this browser.</p>
</div>"""

    body = f'''__CONTROLS__
{tiles}
<div class="card" style="padding:0;overflow:hidden"><div id="map"></div></div>
<p class="note" style="margin-top:8px">
<span class="pill" data-en="generating" data-es="generando">generating</span>
<span class="pill warn" data-en="telemetry stale" data-es="telemetría atrasada">telemetry stale</span>
<span class="pill bad" data-en="dark today" data-es="sin datos hoy">dark today</span>
<span class="pill off" data-en="night" data-es="noche">night</span>\n{pv_legend}
&nbsp; <span data-en="Circle area tracks installed kWp · blue = PPA, teal = CAPEX · click a plant to open its performance report."
 data-es="El área del círculo refleja los kWp instalados · azul = PPA, verde = CAPEX · clic en una planta abre su reporte de desempeño.">
Circle area tracks installed kWp · blue = PPA, teal = CAPEX · click a plant to open its performance report.</span></p>
{legend_card}
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>
<style>
#map{{height:calc(100vh - 300px);min-height:480px;width:100%}}
.tlab{{font-size:10.5px;letter-spacing:.04em;text-transform:uppercase;color:#5f6368}}
.tval{{font-size:clamp(15px,1.4vw,20px);font-weight:700;color:#1c2733;margin-top:2px;white-space:nowrap}}
.tsub{{font-size:11px;color:#80868b;margin-top:1px}}
.lrow{{display:flex;align-items:center;gap:8px;padding:3px 0;cursor:pointer;font-size:13px}}
.lrow .lsub{{display:block;color:#8a94a1;font-size:11px}}
.ldot{{width:14px;height:14px;border-radius:50%;border:3px solid;flex:none}}
.owrap{{text-align:center;cursor:pointer}}
.omark{{width:17px;height:17px;display:block;margin:0 auto;
 border-radius:5px;background:#fff;padding:1.5px;box-sizing:border-box;
 border:1px solid #16324f;box-shadow:0 1px 4px rgba(0,0,0,.3)}}
.owrap:hover .omark{{border-color:#2b6cb0}}
.olab{{margin-top:1px;font:600 9px/1.2 system-ui,sans-serif;
 color:#16324f;text-shadow:0 0 3px #fff,0 0 3px #fff,0 0 3px #fff;
 white-space:nowrap}}
.pwrap{{position:relative;cursor:pointer}}
.plab{{position:absolute;top:100%;left:50%;transform:translateX(-50%);
 margin-top:2px;white-space:nowrap;font-weight:700;font-size:11.5px;
 color:#fff;text-shadow:0 0 3px rgba(0,0,0,.9),0 1px 2px rgba(0,0,0,.9);
 pointer-events:none}}
.pmark{{border-radius:50%;display:flex;align-items:center;justify-content:center;
 color:#fff;font-weight:700;font-size:11px;border:3px solid #fff;
 box-shadow:0 1px 6px rgba(0,0,0,.35);cursor:pointer;box-sizing:border-box}}
.pmark.ppa{{background:rgba(37,99,235,.88)}}
.pmark.capex{{background:rgba(13,148,136,.88)}}
.pmark.st-live{{border-color:#1e8e3e;animation:ppulse 2.4s ease-out infinite}}
.pmark.st-stale{{border-color:#f9ab00}}
.pmark.st-partial{{border-color:#f9ab00;animation:ppulse 2.4s ease-out infinite}}
.pmark.st-dark{{border-color:#c5221f;background:rgba(197,34,31,.82)}}
.pmark.st-night{{opacity:.75;border-color:#9aa0a6}}
@keyframes ppulse{{0%{{box-shadow:0 0 0 0 rgba(30,142,62,.45)}}
 70%{{box-shadow:0 0 0 16px rgba(30,142,62,0)}}
 100%{{box-shadow:0 0 0 0 rgba(30,142,62,0)}}}}
.ptip{{font:13px "Segoe UI",system-ui,sans-serif;color:#202124;min-width:230px}}
.ptip img{{width:100%;max-height:110px;object-fit:cover;border-radius:8px;margin-bottom:6px}}
.ptip h3{{margin:0 0 2px;font-size:14px}}
.ptip table{{border-collapse:collapse;width:100%}}
.ptip td{{padding:1.5px 4px 1.5px 0;font-variant-numeric:tabular-nums}}
.ptip td:last-child{{text-align:right;font-weight:600}}
.ptip .go{{margin-top:5px;color:#1a73e8;font-weight:600}}
.leaflet-tooltip{{border-radius:10px;border:1px solid #dadce0;
 box-shadow:0 4px 18px rgba(0,0,0,.18);padding:10px 12px}}
</style>
<script>
var P={data_js};
var map=L.map('map',{{scrollWheelZoom:true}});
// Streets by default (Tomasz, v186) - the map opens as a readable
// road map and satellite is one click away in the layer control.
// Both layers are Esri ArcGIS Online (no API key), the same host the
// satellite layer has always used. CARTO went in v177.1 (its anonymous
// tiles started demanding a key) and OpenStreetMap went in v253:
// osm.org blocked us by referer under their Tile Usage Policy, which
// forbids systematic or commercial use of their volunteer-run servers -
// the portal was serving every visitor "Access blocked" tiles instead
// of a map. We are not entitled to free tiles from volunteers.
var sat=L.layerGroup([
 L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}',
  {{attribution:'&copy; Esri, Maxar, Earthstar Geographics',maxZoom:19}}),
 L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{{z}}/{{y}}/{{x}}',
  {{maxZoom:19}})]);
var streets=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{{z}}/{{y}}/{{x}}',
 {{attribution:'&copy; Esri, HERE, Garmin, OpenStreetMap contributors',maxZoom:19}});
streets.addTo(map);
{pv_js}
L.control.layers({{'Streets':streets,'Satellite':sat}},{pv_overlays},
 {{position:'topright'}}).addTo(map);
function nf(v){{return v==null?' - ':Number(v).toLocaleString('en-US',{{maximumFractionDigits:0}})}}
var bounds=[];var MK={{}};
P.forEach(function(p){{
 var icon=L.divIcon({{className:'',
  html:'<div class="pwrap"><div class="pmark '+(p.ppa?'ppa':'capex')
   +' st-'+p.status+'"'
   +' style="width:'+p.px+'px;height:'+p.px+'px">'
   +(p.px>=34?Math.round(p.kwp):'')+'</div>'
   +'<div class="plab">'+p.label+'</div></div>',
  iconSize:[p.px,p.px],iconAnchor:[p.px/2,p.px/2]}});
 var m=L.marker([p.lat,p.lon],{{icon:icon}}).addTo(map);
 var tip='<div class="ptip">'
  +(p.photo?'<img src="'+p.photo+'" alt="">':'')
  +'<h3>'+p.name+'</h3>'
  +'<div style="color:#5f6368;font-size:12px;margin-bottom:4px">'
  +(p.ppa?'PPA':'CAPEX')+' · '+p.brand+' · '+nf(p.kwp)+' kWp · '+p.status+'</div>'
  +'<table>'
  +'<tr><td>Generating now</td><td>'+nf(p.live_kw)+' kW</td></tr>'
  +'<tr><td>Today</td><td>'+nf(p.today_kwh)+' kWh</td></tr>'
  +(p.today_mxn!=null?'<tr><td>Revenue today</td><td>≈ '+nf(p.today_mxn)+' MXN</td></tr>':'')
  +'<tr><td>Lifetime</td><td>'+nf(p.life_mwh)+' MWh</td></tr>'
  +(p.life_mxn!=null?'<tr><td>Lifetime revenue</td><td>≈ '+nf(p.life_mxn)+' MXN</td></tr>':'')
  +'</table><div class="go">Open performance report →</div></div>';
 m.bindTooltip(tip,{{sticky:false,direction:'top',
  offset:[0,-p.px/2-4],opacity:1}});
 m.on('click',function(){{window.location=REPORT_BASE+p.key.toLowerCase()+'/';}});
 MK[p.key]=m;
}});
// ARGIA head office - the company mark, not a plant: it is deliberately
// left out of `bounds` so the fleet framing is unchanged, and clicking
// it leaves the portal for argia.com.mx.
var OF={office_js};
var office=L.marker([OF.lat,OF.lon],{{
 icon:L.divIcon({{className:'',
  html:'<div class="owrap"><img class="omark" src="/favicon.png" alt="">'
   +'<div class="olab">'+OF.name+'</div></div>',
  iconSize:[18,18],iconAnchor:[9,9]}}),
 zIndexOffset:-500,riseOnHover:true}}).addTo(map);
office.bindTooltip('<div class="ptip"><h3>'+OF.name+'</h3>'
 +'<div style="color:#5f6368;font-size:12px;line-height:1.5">'
 +OF.lines.join('<br>')+'</div>'
 +'<div class="go">argia.com.mx &rarr;</div></div>',
 {{direction:'top',offset:[0,-12],opacity:1}});
office.on('click',function(){{window.open(OF.url,'_blank','noopener');}});
// v213: PPA plants by default (Tomasz); a stored choice wins. The
// tiles total the ticked plants; a group box ticks its whole column.
var HID=null;try{{var s=localStorage.getItem('argia_map_hide');HID=s?JSON.parse(s):null;}}catch(e){{HID=null;}}
if(!HID){{HID={{}};P.forEach(function(p){{if(!p.ppa)HID[p.key]=1;}});}}
var BY={{}};P.forEach(function(p){{BY[p.key]=p;}});
function mapTiles(){{
 var sel=P.filter(function(p){{return !HID[p.key];}});
 var sum=function(f){{return sel.reduce(function(a,p){{return a+(f(p)||0);}},0);}};
 var nl=sel.filter(function(p){{return p.status==='live'||p.status==='partial';}}).length;
 var set=function(id,v){{var e=document.getElementById(id);if(e)e.textContent=v;}};
 set('mt_kwp',nf(sum(function(p){{return p.kwp;}}))+' kWp');set('mt_n',sel.length);
 set('mt_live',nf(sum(function(p){{return p.live_kw;}}))+' kW');set('mt_nlive',nl+'/'+sel.length);
 set('mt_today',nf(sum(function(p){{return p.today_kwh;}}))+' kWh');
 set('mt_mxn','≈'+nf(sum(function(p){{return p.today_mxn;}}))+' MXN');
 set('mt_co2','≈'+nf(sum(function(p){{return p.co2_t;}}))+' t');
 var lt=document.getElementById('mt_live_tile');if(lt){{lt.classList.toggle('good',nl>0);lt.classList.toggle('off',nl===0);}}
 var b=sel.map(function(p){{return [p.lat,p.lon];}});
 if(b.length)map.fitBounds(b,{{padding:[60,60]}});
 document.querySelectorAll('.gtog').forEach(function(g){{
  var grp=P.filter(function(p){{return (g.dataset.g==='ppa')===!!p.ppa;}});
  var on=grp.filter(function(p){{return !HID[p.key];}}).length;
  g.checked=on===grp.length&&grp.length>0;g.indeterminate=on>0&&on<grp.length;
 }});
}}
function applyHide(k,hide){{
 var cb=document.querySelector('.ptog[data-k="'+k+'"]');if(cb)cb.checked=!hide;
 if(MK[k]){{if(hide)map.removeLayer(MK[k]);else map.addLayer(MK[k]);}}
 if(hide)HID[k]=1;else delete HID[k];
}}
function saveHide(){{try{{localStorage.setItem('argia_map_hide',JSON.stringify(HID));}}catch(e){{}}mapTiles();}}
P.forEach(function(p){{applyHide(p.key,!!HID[p.key]);}});
document.querySelectorAll('.ptog').forEach(function(cb){{
 cb.addEventListener('change',function(){{applyHide(cb.dataset.k,!cb.checked);saveHide();}});
}});
document.querySelectorAll('.gtog').forEach(function(g){{
 g.addEventListener('change',function(){{
  P.forEach(function(p){{if((g.dataset.g==='ppa')===!!p.ppa)applyHide(p.key,!g.checked);}});saveHide();
 }});
}});
mapTiles();
</script>'''
    # plant clicks open the performance report: /<code>/ on the old
    # host, /report/<code>/ (→ the slug page) on the portal
    body = body.replace('var P=', f"var REPORT_BASE={'/report/' if skin == 'portal' else '/'!r};\nvar P=", 1)
    if skin == 'portal':
        return body.replace('__CONTROLS__', '')
    return page('Portfolio map', body.replace('__CONTROLS__', controls()),
                'Every plant, live · circle area = installed kWp · '
                'money is an accrual estimate, sin IVA')


# ----------------------------------------------------------------- write
def write(rel, content):
    p = os.path.join(OUTROOT, 'monitoring', rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(plain(content))                     # v262
    os.chmod(p, 0o644)


def write_bytes(rel, data):
    """v317: a binary file under /monitoring/, rewritten only when it changed."""
    p = os.path.join(OUTROOT, 'monitoring', rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        with open(p, 'rb') as fh:
            if fh.read() == data:
                return
    except OSError:
        pass
    with open(p, 'wb') as fh:
        fh.write(data)
    os.chmod(p, 0o644)


def write_root(rel, content):
    """Writer for pages OUTSIDE /monitoring/ (the portfolio map lives
    at the webroot so its auth area is its own, not 'monitoring')."""
    p = os.path.join(OUTROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(plain(content))                     # v262
    os.chmod(p, 0o644)


def main():
    n = 0
    write('index.html', fleet_page()); n += 1
    write_root('portfolio/index.html', portfolio_page()); n += 1
    write('ppa/index.html', ppa_page()); n += 1
    write('capex/index.html', capex_page()); n += 1
    write('performance/index.html', performance_page()); n += 1
    write('recon/index.html', recon_page()); n += 1
    for pk in PLANTS:
        for name, data, _did in layout_images(pk):         # v317
            write_bytes(f'{pk.lower()}/{name}', data); n += 1
        write(f'{pk.lower()}/index.html', plant_page(pk, TODAY)); n += 1
        for d in DATES:
            if d != TODAY:
                write(f'{pk.lower()}/d/{d}.html', plant_page(pk, d)); n += 1
    print(f'monitoring_gen: wrote {n} pages under {OUTROOT}/monitoring '
          f'({len(DATES)} day(s) of 5-min data since {FIRST_DATE})')


if __name__ == '__main__':      # v208: portal_gen imports the data + helpers
    main()
