#!/usr/bin/env python3
"""portal.argia.com.mx generator (v208, parity phase).

Runs on pio06 beside the old site, never touching it: the data and the
proven helpers come from report_gen / monitoring_gen (imported - both
load PostgreSQL at import and only WRITE under __main__), the chrome
comes from portal_chrome. Pages that are not rebuilt yet land on the
old site through a redirect page, so the whole portal is navigable
from day one and every feature can be compared side by side.

    python3 /opt/argia/bundle/portal_gen.py [/www/hosting/portal.argia.com.mx/www]
"""
from __future__ import annotations

import datetime as dt
import html
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))          # monitoring_gen lives one up
for _cand in (os.path.join(os.path.dirname(os.path.dirname(HERE)), 'scripts'),
              '/root/argia_v2/v2/scripts'):               # invoice_publish (repo checkout on pio06)
    if os.path.isdir(_cand):
        sys.path.insert(0, _cand)

OUTROOT = sys.argv[1] if len(sys.argv) > 1 else '/www/hosting/portal.argia.com.mx/www'
sys.argv = sys.argv[:1]                            # the imports must not see our argv

import portal_chrome as C                          # noqa: E402
from plain_text import plain                       # noqa: E402
from argia_client_logos import CLIENT_LOGOS        # noqa: E402
import report_gen as RG                            # noqa: E402  (loads PG)
import monitoring_gen as MG                        # noqa: E402  (loads PG)
import losses_view as LV                           # noqa: E402  (v264)
import app_view as AV                              # noqa: E402  (v268)
try:                                               # v370 - a checkout without it must not stop the portal
    import design_view as DV                       # noqa: E402
    from argia.kpi import design_model as DM       # noqa: E402
except ImportError:                                # pragma: no cover
    DV = DM = None

t, ti, ico, tile, pill = C.t, C.ti, C.ico, C.tile, C.pill
PPA, CAPEX = RG.PPA, RG.CAPEX


def name(k):
    return C.display_name(RG.plants.get(k, MG.PLANTS.get(k, {})).get('customer', k))


def pn(k, size=14, block=False):
    return C.pname(k, RG.plants.get(k, MG.PLANTS.get(k, {})).get('customer', k), size, block)


def photo(k, thumb=True):
    fn = f'{k.lower()}_t.jpg' if thumb else f'{k.lower()}.jpg'
    if os.path.exists(os.path.join(OUTROOT, 'assets', 'photos', fn)):
        return f'/assets/photos/{fn}'
    return None


def logo(k, cls='clogo'):
    ent = CLIENT_LOGOS.get(k)
    return f'<img class="{cls}" src="{ent[1]}" alt="{html.escape(name(k))}">' if ent else ''


def fmt(v, d=0, dash=' - '):
    return dash if v is None else f'{v:,.{d}f}'


# ---------------------------------------------------------------- fleet now
def fleet_now(keys):
    power = energy = 0.0
    online = 0
    for k in keys:
        p, e, fresh, total = MG.plant_now(k)
        power += p or 0.0
        energy += e or 0.0
        if fresh:
            online += 1
    return power, energy, online


def open_alerts():
    crit = warn = 0
    for lst in MG.ALERTS_OPEN.values():
        for a in lst:
            sev = str(a.get('sev', '')).upper()
            if sev == 'CRITICAL':
                crit += 1
            elif sev == 'WARNING':      # v305: an INFO flag is not a warning
                warn += 1
    return crit, warn


# ------------------------------------------------------------------ landing
def landing():
    """The portal front door (v209): who you are, where to go - and NO
    fleet data. Designers, sales and office staff land here too."""
    now = MG.NOW_MX
    h = now.hour
    g_en, g_es = (('Good morning', 'Buenos días') if h < 12 else
                  ('Good afternoon', 'Buenas tardes') if h < 19 else ('Good evening', 'Buenas noches'))
    dests = [
        ('report', 'Report', 'Reporte', '/report/', 'Fleet overview, PPA, CAPEX, plant performance, financial.',
         'Resumen de flota, PPA, CAPEX, desempeño por planta, financiero.', ''),
        ('monitor', 'Monitoring', 'Monitoreo', '/monitoring/', 'Live inverters, alerts, temperatures, peers.',
         'Inversores en vivo, alertas, temperaturas, pares.', ''),
        # v374: the PPA monthly performance report (staff + invited stakeholders; nginx/auth gate the pages)
        ('pperf', 'PPA monthly report', 'Reporte mensual PPA', '/ppa-report/',
         'Every month of the PPA portfolio: promise, weather, engineering, money. PDF and Excel.',
         'Cada mes del portafolio PPA: promesa, clima, ingeniería, dinero. PDF y Excel.', ''),
        ('map', 'Map', 'Mapa', '/map/', 'The fleet on one map, status and today\'s numbers.',
         'La flota en un mapa, estado y cifras de hoy.', ''),
        ('engine', 'Engine', 'Engine', '/engine/', 'Sizing and proposals.', 'Dimensionamiento y propuestas.', 'engine.argia.com.mx'),
        ('ags', 'ARGIA Golden Standard', 'ARGIA Golden Standard', '/ags/', 'The ARGIA design, build and O&M standard.',
         'El estándar ARGIA de diseño, construcción y O&M.', 'engine.argia.com.mx'),
        ('maint', 'Maintenance', 'Mantenimiento', '/maintenance/', 'Tickets: what ARGIA is doing about each issue.',
         'Tickets: qué hace ARGIA con cada problema.', ''),
        ('setup', 'Setup', 'Configuración', '/setup/', 'People, plants, finance, CFE & tariffs, system.',
         'Personas, plantas, finanzas, CFE y tarifas, sistema.', ''),
        # v244: hidden (.finonly) unless /finance/me says allowed
        ('finance', 'Finance', 'Finanzas', '/finance/', 'Cash, receivables, payables, exceptions, project cost.',
         'Efectivo, cobrar, pagar, excepciones, costo por proyecto.', ''),
        ('projects', 'Projects', 'Proyectos', '/projects/', 'Portfolio, milestones, budget, POs, margin, health.',
         'Portafolio, hitos, presupuesto, OC, margen, salud.', ''),
        # v325: hidden (#tile-board until .boardok) unless /board/me says allowed
        ('board', 'Team board', 'Tablero del equipo', '/board/', 'Daily stand-up: tasks, owners, blockers, comments.',
         'Daily: tareas, responsables, bloqueos, comentarios.', ''),
    ]
    cards = ''.join(f'''
   <a href="{path}" id="tile-{key}" class="card dest{f' finonly area-{key}' if key in ('finance', 'projects') else ''}" style="padding:22px 24px 18px;display:flex;flex-direction:column;gap:10px;color:var(--ink);min-height:160px">
    <div style="display:flex;align-items:center;justify-content:space-between"><span style="width:44px;height:44px;border-radius:11px;background:#e6f7f5;display:flex;align-items:center;justify-content:center">{ico(key, 24, "#05847d", 1.9)}</span><span style="color:#b6bec8">{ico("arrow", 18)}</span></div>
    <div style="display:flex;align-items:baseline;gap:8px;flex-wrap:wrap"><span style="font-weight:800;font-size:19px;color:var(--deep)">{t(en, es)}</span><span class="mono muted">{html.escape(ext) if ext else path.rstrip("/")}</span></div>
    <div class="tblurb" style="font-size:13.5px;color:var(--ink2)" data-en="{html.escape(ben, quote=True)}" data-es="{html.escape(bes, quote=True)}">{html.escape(ben)}</div>
   </a>''' for key, en, es, path, ben, bes, ext in dests)
    body = f'''
<div style="display:flex;flex-direction:column;gap:6px;margin-top:8px">
 <div class="kicker">{now.strftime("%A, %d %B %Y")} · {now.strftime("%H:%M")} MX</div>
 <h1 class="pt" style="font-size:34px">{t(g_en, g_es)}<span id="gname"></span>.</h1>
 <div class="muted" style="font-size:15px">{t("Where would you like to go?", "¿A dónde quieres ir?")}</div>
</div>
<div class="grid g3" style="margin-top:28px;gap:16px">{cards}</div>
<a class="askbar askonly" href="/ask/" style="margin-top:28px;color:#e6f7f5">
 <span style="width:36px;height:36px;border-radius:9px;background:var(--teal);display:flex;align-items:center;justify-content:center;flex:0 0 36px">{ico("ask", 20, "#053b38", 2.2)}</span>
 <span style="flex:1;font-size:14px">{t("Ask ARGIA anything about the fleet", "Pregunta a ARGIA lo que quieras sobre la flota")} - <b style="color:#fff">"{t("Why did Taigene produce less yesterday?", "¿Por qué Taigene produjo menos ayer?")}"</b></span>
 <span class="askin">{t("Ask a question…", "Haz una pregunta…")}<span style="flex:1"></span><span class="mono">Ctrl K</span></span>
</a>
<footer class="pf mono muted" style="padding:32px 0 0"><span>ARGIA · Zapopan, MX</span></footer>'''
    return C.page('Portal', body, None)


# ------------------------------------------------------------- report pages
def plant_rows(keys, day):
    out = []
    for k in keys:
        rows = {d: (e, x) for d, e, x in MG.DAILY.get(k, [])}
        e, x = rows.get(day, (None, None))
        pr = MG.PERF.get(k, {}).get('pr')
        cls, en, es = MG.semaphore(k)
        pct = (100 * e / x) if (e is not None and x) else None
        out.append((k, e, x, pct, pr, cls, en, es))
    return out


def plant_table(keys, day):
    trs = ''
    te = tx = 0.0
    w_pr = kwp_pr = 0.0
    for k, e, x, pct, pr, cls, en, es in plant_rows(keys, day):
        te += e or 0.0
        tx += x or 0.0
        if pr is not None:
            w_pr += pr * RG.plants[k]['kwp']; kwp_pr += RG.plants[k]['kwp']
        pf = RG.plants[k]['portfolio']
        trs += (f'<tr><td><a href="/report/{C.slug(k)}/" class="lcell"><span class="lbox">{logo(k)}</span>{pn(k, 13.5, True)}</a></td>'
                f'<td><span class="pill {"ok" if pf == "PPA" else "off"}">{pf}</span></td><td class="muted">{html.escape(C.location_of(RG.plants[k]["customer"]))}</td>'
                f'<td class="r">{fmt(e)}</td><td class="r muted">{fmt(x)}</td><td class="r">{fmt(pct) + "%" if pct is not None else " - "}</td>'
                f'<td class="r">{fmt(pr, 2)}</td><td><span class="pill {"ok" if cls == "good" else "crit" if cls == "bad" else cls}">{t(en, es)}</span></td></tr>')
    tpct = (100 * te / tx) if tx else None
    trs += (f'<tr class="total"><td><b>{t("TOTAL", "TOTAL")}</b></td><td></td><td class="muted">{len(keys)} {t("plants", "plantas")}</td>'
            f'<td class="r"><b>{fmt(te)}</b></td><td class="r muted">{fmt(tx)}</td><td class="r"><b>{fmt(tpct) + "%" if tpct is not None else " - "}</b></td>'
            f'<td class="r"><b>{fmt(w_pr / kwp_pr, 2) if kwp_pr else " - "}</b></td><td class="muted" style="font-size:12px">{t("PR kWp-weighted", "PR ponderado por kWp")}</td></tr>')
    return f'''<div class="card" style="overflow:hidden">
 <div class="chead"><h2 class="ct">{t("Plant performance", "Desempeño por planta")} · {day}</h2><span class="muted" style="font-size:12.5px">{t("energy from inverter counters; vendor daily only where higher", "energía de contadores de inversor; diario del proveedor sólo si es mayor")}</span></div>
 <div style="overflow-x:auto"><table><thead><tr><th>{t("Plant", "Planta")}</th><th>{t("Portfolio", "Portafolio")}</th><th>{t("Location", "Ubicación")}</th><th class="r">kWh</th><th class="r">{t("Expected", "Esperado")}</th><th class="r">% plan</th><th class="r">PR 30 d</th><th>{t("Status", "Estado")}</th></tr></thead><tbody>{trs}</tbody></table></div>
</div>'''


def revenue_tile(on, rev, rev_ppa, rev_laas):
    """The overview tile carries the split (PPA x + LaaS y = total); the
    PPA page its own share; the CAPEX page says why there is none."""
    tip = ("Energy × the plant tariff, plus LaaS fees, accrued by day. Overview = PPA + LaaS; the PPA page shows the PPA share alone; CAPEX plants are client-owned and earn ARGIA no revenue.",
           "Energía × tarifa de la planta, más cuotas LaaS, devengado por día. Resumen = PPA + LaaS; la página PPA muestra sólo la parte PPA; las plantas CAPEX son del cliente y no generan ingreso a ARGIA.")
    if on == 'capex':
        return tile("Revenue generated", "Ingreso generado", " - ",
                    "CAPEX · client-owned, no ARGIA revenue", "CAPEX · del cliente, sin ingreso ARGIA", tip=tip)
    if on == '':
        sub = (f"PPA {rev_ppa / 1e6:,.1f} M + LaaS {rev_laas / 1e6:,.1f} M · accrued",
               f"PPA {rev_ppa / 1e6:,.1f} M + LaaS {rev_laas / 1e6:,.1f} M · devengado")
    else:
        sub = ("PPA · accrued", "PPA · devengado")
    return tile("Revenue generated", "Ingreso generado", f"$ {rev / 1e6:,.1f} <span class=unit>M MXN</span>", sub[0], sub[1], tip=tip)


def report_overview(keys=None, on='', title_en='Fleet overview', title_es='Resumen de la flota'):
    keys = keys or (PPA + CAPEX)
    life = sum(v for (k2, m2), v in RG.monthly_kwh.items() if k2 in keys)
    co2 = sum(v / 1000.0 * RG.co2_factor(m2[:4], k2) for (k2, m2), v in RG.monthly_kwh.items() if k2 in keys)
    # v242 (Mirek's QA): the overview's revenue is PPA + LaaS while the PPA
    # and CAPEX pages show their own share - say the split, so the three
    # pages add up in front of the reader; CAPEX has no ARGIA revenue at all
    rev_ppa = sum(a[2] for a in RG.atoms if a[1] in keys and a[1] in PPA)
    rev_laas = sum(a[2] for a in RG.atoms if a[1] in RG.LAAS) if on == '' else 0.0
    rev = rev_ppa + rev_laas
    kwp = sum(RG.plants[k]['kwp'] for k in keys)
    this_m = RG.asof[:7]
    mtd = sum(v for (k2, m2), v in RG.monthly_kwh.items() if m2 == this_m and k2 in keys)
    y12, yfl, cur_exp = RG.year_months_with_flags(list(keys))
    # v406 (Tomasz, 1 Dec 2026): on the 1st the last closed day ends a month - it is "Last month", complete
    done = RG.FM.month_complete(RG.asof)
    m_tile = (tile("Last month", "Mes anterior", f"{mtd / 1000:,.0f} <span class=unit>MWh</span>",
                   f"{this_m} · complete", f"{this_m} · completo") if done else
              tile("This month", "Este mes", f"{mtd / 1000:,.0f} <span class=unit>MWh</span>",
                   f"{this_m} → {RG.asof[8:]}", f"{this_m} → {RG.asof[8:]}"))
    silent = RG.no_data_keys(list(keys))
    names = ", ".join(RG.asset_name(k) for k in silent)          # t() escapes
    no_data = (f'<div class="muted" style="font-size:12px">{t(f"Not in the expected figures (no data in {this_m}): {names}", f"Fuera de lo esperado (sin datos en {this_m}): {names}")}</div>'
               if silent else '')
    n_ppa = sum(1 for k in keys if RG.plants[k]['portfolio'] == 'PPA')
    body = f'''
<div style="display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap">
 <div style="display:flex;flex-direction:column;gap:4px"><div class="kicker">{len(keys)} {t("plants", "plantas")} · {t("data", "datos")} {RG.first} → {RG.asof} · {RG.gen_at}</div><h1 class="pt">{t(title_en, title_es)}</h1></div>
 <button class="btn2 noprint" onclick="window.print()">{ico("print", 15)} {t("PDF", "PDF")}</button>
</div>
<div class="grid g5" style="margin-top:20px">
 {tile("Clean energy generated", "Energía limpia generada", f"{life / 1e6:,.2f} <span class=unit>GWh</span>", f"{RG.first} → {RG.asof}", f"{RG.first} → {RG.asof}", tip=("Sum of daily production, inverter counters first (vendor daily only where higher).", "Suma de la producción diaria, contadores de inversor primero (diario del proveedor sólo si es mayor)."))}
 {tile("CO₂ avoided", "CO₂ evitado", f"{co2:,.0f} <span class=unit>t</span>", f"grid factor by year · {RG.CO2_T_PER_MWH} t/MWh current", f"factor de red por año · {RG.CO2_T_PER_MWH} t/MWh actual", tip=("kWh × the national grid factor of that year (a contracted plant factor wins).", "kWh × el factor de red nacional de ese año (gana el factor contratado de la planta)."))}
 {revenue_tile(on, rev, rev_ppa, rev_laas)}
 {tile("Fleet capacity", "Capacidad instalada", f"{kwp / 1000:,.2f} <span class=unit>MWp</span>", f"{n_ppa} PPA · {len(keys) - n_ppa} CAPEX", f"{n_ppa} PPA · {len(keys) - n_ppa} CAPEX")}
 {m_tile}
</div>
<div class="card" style="margin-top:16px;padding:18px 20px;display:flex;flex-direction:column;gap:10px">
 <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap"><h2 class="ct">{t("Monthly production", "Producción mensual")} · {RG.asof[:4]}</h2><span class="muted" style="font-size:12px">MWh · {t("grey = expected (contract / prior year); current month: actual over expected · hover a bar", "gris = esperado (contrato / año anterior); mes en curso: real sobre esperado · pasa el cursor por una barra")}</span></div>
 <div style="overflow-x:auto">{RG.columns_svg(y12, "MWh", scale=1000.0, show_values=True, month_names=True, flags=yfl, cur_expected=cur_exp)}</div>
 {no_data}
</div>
<div style="margin-top:16px">{plant_table(keys, RG.asof)}</div>'''
    return C.page('Report', body, 'report', on)


def plant_cards():
    cards = ''
    for k in PPA + CAPEX:
        p = RG.plants[k]
        cls, en, es = MG.semaphore(k)
        pr = MG.PERF.get(k, {}).get('pr')
        cards += f'''
 <a href="/report/{C.slug(k)}/" class="card pcard" style="padding:18px 20px;display:flex;flex-direction:column;gap:8px;color:var(--ink)">
  <div style="display:flex;align-items:center;justify-content:space-between">{logo(k)}<span class="pill {"ok" if cls == "good" else "crit" if cls == "bad" else cls}">{t(en, es)}</span></div>
  <div>{pn(k, 17, True)}</div>
  <div class="muted" style="font-size:12.5px">{p["kwp"]:,.0f} kWp · {html.escape(C.location_of(p["customer"]))} · {p["portfolio"]}</div>
  <div style="display:flex;gap:14px;font-size:12.5px"><span><b>PR 30 d</b> {fmt(pr, 2)}</span><span><b>{t("today", "hoy")}</b> {fmt(MG.plant_now(k)[1])} kWh</span></div>
 </a>'''
    body = f'''<div style="display:flex;flex-direction:column;gap:4px"><div class="kicker">{RG.asof} · {t("each card opens the plant report", "cada tarjeta abre el reporte de la planta")}</div><h1 class="pt">{t("Plant performance", "Desempeño por planta")}</h1></div>
<div class="grid g3" style="margin-top:20px;gap:16px">{cards}</div>
<div style="margin-top:16px" class="muted">{t("Plant pages are still served by the old site in this phase - the link opens them there.", "Las páginas por planta todavía las sirve el sitio anterior en esta fase - el enlace las abre ahí.")}</div>'''
    return C.page('Plant performance', body, 'report', 'plants')



# ------------------------------------------------------------ plant report
def plant_report(k):
    """The plant page on the new chrome - same data, same tiles, same
    range engine as report_gen.plant_page (one implementation: plant_parts)."""
    p = RG.plants[k]
    parts = RG.plant_parts(k)
    pf = p['portfolio']
    head = f'''
<div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap">
 <div class="card logocard">{logo(k, "clogo color")}</div>
 <div style="display:flex;flex-direction:column;gap:2px">
  <div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap"><h1 class="pt">{html.escape(name(k))}</h1><span class="pill {"ok" if pf == "PPA" else "off"}">{pf}</span></div>
  <div class="muted">{html.escape(C.location_of(p["customer"]))} · {p["kwp"]:,.1f} kWp DC · {html.escape(str(p.get("brand") or ""))} · {t("data", "datos")} → {parts["last_seen"]} · <span class="mono">{k}</span></div>
 </div>
 <div style="flex:1"></div>
 <a class="btn2" href="/monitoring/{C.slug(k)}/">{ico("monitor", 15)} {t("Live monitoring", "Monitoreo en vivo")}</a>
 <button class="btn2 noprint" onclick="window.print()">{ico("print", 15)} {t("PDF · current selection", "PDF · selección actual")}</button>
</div>'''
    # the range bar's own "Live monitoring" button would duplicate the header's
    controls = parts['controls'].replace(f'<a class="btn live" href="/monitoring/{k.lower()}/">', '<a class="btn live" style="display:none" href="#">')
    # v241: the dark-plant warning goes ABOVE the tiles - it explains them
    body = head + controls + parts['warn'] + parts['tiles'] + ''.join(parts['body']) + parts['footer']
    return C.page(name(k), body, 'report', 'plants')

# ------------------------------------------------------------- financial
def financial_report():
    """report_gen.financial_body under the portal chrome - same tiles,
    tables, range engine and one-A4 print rule."""
    head = f'''
<div style="display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap">
 <div style="display:flex;flex-direction:column;gap:4px">
  <div class="kicker">PPA + LaaS · {t("generated", "generado")} {RG.gen_at} · {t("actuals through", "reales hasta")} {RG.asof} · {t("all amounts MXN, sin IVA (LaaS USD fees at the loan FX)", "todos los montos en MXN, sin IVA (cuotas LaaS en USD al tipo de cambio del crédito)")}</div>
  <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap"><h1 class="pt">{t("Financial report", "Reporte financiero")}</h1><span class="rng mono muted" id="hdr_range"></span></div>
 </div>
 <button class="btn2 noprint" onclick="window.print()">{ico("print", 15)} {t("PDF · current selection", "PDF · selección actual")}</button>
</div>'''
    body = RG.financial_body().replace('href="/invoices/"', 'href="/report/invoices/"')
    return C.page('Financial report', head + body, 'report', 'financial')


# -------------------------------------------------------------- invoices
OLD_INVOICES_DIR = '/www/hosting/portal.argia.com.mx/www/invoices'    # v214: a real directory in the portal root


def invoice_records():
    """{ym: {factura_name: (kwh, mxn, status)}} from the invoicing register
    (same SQL as scripts/invoice_publish.all_records, through RG.q so it
    does not depend on the job env)."""
    from invoice_publish import FACTURA_CLIENT
    by_pk = {v[0]: k for k, v in FACTURA_CLIENT.items()}
    out = {}
    for r in RG.q("SELECT plant_key, to_char(ref_month, 'YYYY-MM'), billable_kwh, amount_mxn,"
                  " check_status FROM invoicing WHERE billable_kwh IS NOT NULL;"):
        if len(r) < 5 or r[0] not in by_pk:
            continue
        out.setdefault(r[1], {})[by_pk[r[0]]] = (
            float(r[2]) if r[2] else None, float(r[3]) if r[3] else None, r[4])
    return out


def invoices_page():
    """The invoice annexes index on the portal chrome. The files stay
    where the monthly job writes them; /invoices/ on the portal host is
    a symlink to that folder (deploy step), so the links are absolute."""
    import invoice_publish as IP
    months = IP.scan_months(OLD_INVOICES_DIR)
    try:                                              # v278: blocked plants are listed, not hidden
        closes = {(r[0], r[1]): (r[2], r[3] == 't') for r in RG.q(
            "SELECT plant_key, to_char(ref_month, 'YYYY-MM'), status, closed_at IS NOT NULL"
            " FROM reconciliation_monthly;") if len(r) >= 4}
        blocked = IP.blocked_reasons(months, closes, IP.all_held(OLD_INVOICES_DIR, months))
    except Exception:                                 # noqa: BLE001
        blocked = {}
    body = IP.index_body(months, blocked_now=blocked, records=invoice_records(),
                         zips=IP.month_zips(OLD_INVOICES_DIR), base='/invoices/')
    head = f'''
<div style="display:flex;flex-direction:column;gap:4px">
 <div class="kicker">{t("One annex per plant and closed month · the PDF is always in Spanish · new months appear on the 1st after the reconciliation close", "Un anexo por planta y mes cerrado · el PDF siempre en español · cada mes nuevo aparece el día 1 tras el cierre de conciliación")}</div>
 <h1 class="pt">{t("Invoice annexes", "Anexos de facturación")}</h1>
</div>'''
    return C.page('Invoice annexes', head + f'<div class="invbody">{body}</div>', 'report', 'invoices')


# ------------------------------------------------------------------- map
def map_page():
    """monitoring_gen.portfolio_page(skin='portal'): tiles, Leaflet map,
    PVOUT overlay, hover cards, per-plant checkboxes - under the portal
    chrome at /map/. Assets (/portfolio/assets, /monitoring/assets) are
    symlinked into the portal root by the deploy step."""
    head = (f'<div style="display:flex;flex-direction:column;gap:4px;margin-bottom:10px"><div class="kicker">'
            f'{t("Every plant, live · circle area = installed kWp · money is an accrual estimate, sin IVA", "Cada planta, en vivo · área del círculo = kWp instalados · el dinero es una estimación devengada, sin IVA")}'
            f'</div><h1 class="pt">{t("Map", "Mapa")}</h1></div>')
    return C.page('Map', head + MG.portfolio_page(skin='portal'), 'map', refresh=300)


# ------------------------------------------------------ live plant page
def monitoring_plant(k, d):
    """monitoring_gen.plant_page(skin='portal') under the portal chrome:
    photo, banners, KPIs, intraday chart, inverter table (vendor-portal
    links), open alerts, last 7 days, daily reconciliation. Links inside
    the body use the plant code; the portal speaks slugs."""
    parts = MG.plant_page(k, d, skin='portal')
    p = MG.PLANTS[k]
    live = parts['live']
    code_path, slug_path = f'/monitoring/{k.lower()}/', f'/monitoring/{C.slug(k)}/'
    body = parts['body'].replace(code_path, slug_path)
    if live:                            # v264: the money, at the top of the live page
        # CAPEX owners open their own live page; the loss page is financial-grade, so no link for them
        more = f'/monitoring/losses/#loss-{k.lower()}' if p.get('portfolio') == 'PPA' else ''
        body = LV.plant_card(k, LOSS_ROWS, dt.date.fromisoformat(MG.TODAY), more) + body
    picker = parts['picker'].replace(code_path, slug_path)
    buttons = parts['buttons'].replace(code_path, slug_path)
    head = f'''
<div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin-bottom:12px">
 <div style="display:flex;flex-direction:column;gap:2px">
  <div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap"><h1 class="pt">{html.escape(name(k))}</h1><span class="pill {"ok" if p.get("portfolio") == "PPA" else "off"}">{html.escape(str(p.get("portfolio") or ""))}</span><span class="pill {"ok" if live else "off"}">{t("live", "en vivo") if live else t("archived day", "día archivado")}</span></div>
  <div class="muted">{html.escape(C.location_of(p["customer"]))} · {p["kwp"]:,.1f} kWp · {html.escape(str(p.get("brand") or ""))} · {d} · <span class="mono">{k}</span></div>
 </div>
 <div style="flex:1"></div>
 <div class="monctl" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">{picker}{buttons}<a class="btn" href="/report/{C.slug(k)}/">{ico("report", 15, "#053b38", 2)} {t("Open report", "Abrir reporte")}</a></div>
</div>'''
    extra = ('<style>' + C.scoped_css(MG.STYLE, '.monbody') + C.skin_reset('.monbody') + MON_OVERRIDES
             + PLANT_WIDE + '</style>')
    return C.page(name(k), head + f'<div class="monbody">{body}</div>', 'monitoring', '',
                  refresh=(300 if live else 0), extra_head=extra)


# v384 (Tomasz): the live plant page uses up to 1600 px - header, tabs and every card - instead of
# the portal's 1280 px; on a smaller screen it is the window, as before
PLANT_WIDE = '.wrap,.phrow,.tabs{max-width:1600px}'


# ------------------------------------------------------------ v264 losses
LOSS_ROWS = []
for _sql in (LV.SELECT_SQL, LV.SELECT_SQL_V264):     # v276 columns first; the v264 shape until loss_daily has run
    try:
        LOSS_ROWS = LV.normalise(MG.q(_sql))
        break
    except Exception:                 # table not created yet (first deploy) - the page says so
        LOSS_ROWS = []


def monitoring_losses():
    """/monitoring/losses/ - expected vs actual, the loss in MXN, by cause (v264)."""
    plants = {k: {"portfolio": v.get("portfolio")} for k, v in MG.PLANTS.items()}
    today = dt.date.fromisoformat(MG.TODAY)
    body = LV.render(LOSS_ROWS, plants, today, name, lambda k: f'/monitoring/{C.slug(k)}/')
    return mon_wrap('Losses in MXN', 'Pérdidas en MXN',
                    'Expected vs actual · the money lost to unavailability, overheating and underperformance',
                    'Esperado vs real · el dinero perdido por indisponibilidad, sobrecalentamiento y bajo desempeño',
                    body, 'losses')


# ------------------------------------------------------------ v370 design
# The HelioScope as-connected designs (server-only file) - never on the demo instance, which shows
# invented plants to prospects: there the page says no design is loaded.
DESIGNS = {} if (DM is None or os.environ.get('ARGIA_INSTANCE') == 'demo') else DM.load()
try:
    DESIGN_DATA = DV.normalise(MG.q(DV.SELECT_SQL)) if DESIGNS else {}
    DESIGN_CONTRACT = DV.contracts(MG.q(DV.CONTRACT_SQL)) if DESIGNS else {}
except Exception:                     # the page must never stop the portal
    DESIGN_DATA, DESIGN_CONTRACT = {}, {}


def monitoring_design():
    """/monitoring/design/ - each PPA plant against its HelioScope design, EPI (v370, internal)."""
    plants = {k: {"portfolio": v.get("portfolio"), "kwp": v.get("kwp")} for k, v in MG.PLANTS.items()}
    if DV is None:
        body = '<div class="card"><p>' + t('The design module is not installed on this server.', 'El módulo de diseño no está instalado en este servidor.') + '</p></div>'
    else:
        body = DV.render(DESIGNS, DESIGN_DATA, DESIGN_CONTRACT, plants, dt.date.fromisoformat(MG.TODAY), name,
                         lambda k: f'/monitoring/{C.slug(k)}/')
    return mon_wrap('Design baseline', 'Línea base de diseño',
                    'HelioScope as connected · energy performance index (EPI) · internal',
                    'HelioScope tal como está conectado · índice de desempeño energético (EPI) · interno',
                    body, 'design')


LEGACY_ROOT = (('financial', '/report/financial/', 'Financial', 'Financiero'),
               ('capex', '/report/capex/', 'CAPEX', 'CAPEX'),
               ('portfolio', '/map/', 'Map', 'Mapa'))
"""v408: pre-v214 root sections -> where they live now (the same targets as the retired report host)."""


def mon_wrap(title_en, title_es, kicker_en, kicker_es, body, on, buttons=''):
    """A monitoring_gen page body (skin='portal') under the portal chrome."""
    head = (f'<div style="display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:12px">'
            f'<div style="display:flex;flex-direction:column;gap:4px"><div class="kicker">{t(kicker_en, kicker_es)}</div>'
            f'<h1 class="pt">{t(title_en, title_es)}</h1></div>{buttons}</div>')
    extra = '<style>' + C.scoped_css(MG.STYLE, '.monbody') + C.skin_reset('.monbody') + MON_OVERRIDES + '</style>'
    return C.page(title_en, head + f'<div class="monbody">{body}</div>', 'monitoring', on,
                  refresh=300, extra_head=extra)


def monitoring_performance():
    """/monitoring/performance/ - 30-day PR, availability (v421: PR_STC column removed),
    production vs expected, fleet totals (v213: was only on the old site)."""
    return mon_wrap('Performance', 'Desempeño',
                    '30-day PR · availability · production vs expected',
                    'PR 30 días · disponibilidad · producción vs esperado',
                    MG.performance_page(skin='portal'), 'performance')


def monitoring_recon():
    """/monitoring/recon/ - monthly close (the invoice gate) and the
    daily reconciliation of every plant (v213: was only on the old site)."""
    return mon_wrap('Reconciliation', 'Conciliación',
                    'Four-check energy reconciliation · vendor counters are the billing control',
                    'Conciliación de energía en cuatro pasos · los contadores del fabricante son el control de facturación',
                    MG.recon_page(skin='portal'), 'recon',
                    buttons=f'<a class="btn" href="/report/invoices/">{ico("report", 15, "#053b38", 2)} {t("Invoice annexes", "Anexos de facturación")}</a>')


def signed_out_page():
    body = (f'<div style="max-width:520px;margin:60px auto;text-align:center"><h1 class="pt">{t("You are signed out", "Sesión cerrada")}</h1>'
            f'<p class="muted" style="margin:10px 0 22px">{t("Your session has ended on the server. Nobody can continue as you from this browser.", "Su sesión ha terminado en el servidor. Nadie puede continuar con su cuenta desde este navegador.")}</p>'
            f'<a class="btn" href="/login">{t("Sign in again", "Volver a entrar")}</a></div>')
    return C.page('Signed out', body)


def no_access_page():
    body = (f'<div style="max-width:520px;margin:60px auto;text-align:center"><h1 class="pt">{t("No access", "Sin acceso")}</h1>'
            f'<p class="muted" style="margin:10px 0 22px">{t("This part of the portal is not open to your account. Taking you back to the front door…", "Esta sección no está disponible para su cuenta. Volviendo a la portada…")}</p>'
            f'<a class="btn" href="/">{t("Back to the portal", "Volver al portal")}</a></div>')
    return C.page('No access', body, extra_head='<meta http-equiv="refresh" content="6;url=/">')


MON_OVERRIDES = '''
.monbody .pill.good{background:#e6f7f5;color:#05847d}.monbody .pill.warn{background:#fff4e0;color:#b26a00}.monbody .pill.bad{background:#fdeaea;color:#c2554e}
.monbody .card{border-radius:12px;border-color:#e3e6ea}.monbody .kpi .v{color:#1a1d23}.monbody a{color:#05847d}
.monctl input[type=date]{border:1px solid #d2d7dd;border-radius:8px;padding:8px 10px;font:600 13px inherit;font-family:inherit;background:#fff}
.monctl .btn{background:#fff;color:#41474f;border:1px solid #d2d7dd;font-weight:600;padding:9px 14px}.monctl a.btn:last-child{background:#05b1a9;color:#053b38;border-color:#05b1a9;font-weight:800}
'''


# --------------------------------------------------------- monitoring pages
def mon_tile(k):
    cls, en, es = MG.semaphore(k)
    power, etoday, fresh, total = MG.plant_now(k)
    p = MG.PLANTS[k]
    ph = photo(k)
    media = (f'<img class="tphoto" src="{ph}" alt="" loading="lazy">' if ph else
             f'<div style="height:96px;border-radius:8px;background:#f7f9fb;border:1px dashed var(--line2);display:flex;align-items:center;justify-content:center">{logo(k)}</div>')
    bars = ''.join(f'<span style="height:6px;flex:1;border-radius:3px;background:{"#05b1a9" if i < fresh else "#d2d7dd"}"></span>' for i in range(total or 1))
    dot = {'good': '#05b1a9', 'warn': '#f0a83b', 'bad': '#c2554e'}.get(cls, '#b6bec8')
    glow = f'box-shadow:0 0 0 2px {dot}33;' if cls in ('warn', 'bad') else ''
    maint = f'<span class="pill off">{t("maintenance logged", "mantenimiento registrado")}</span>' if MG.MAINT_TODAY.get(k) else ''
    return f'''
 <a href="/monitoring/{C.slug(k)}/" class="card pcard" style="padding:14px 16px;display:flex;flex-direction:column;gap:10px;color:var(--ink);{glow}">
  {media}
  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px"><span style="display:flex;align-items:center;gap:8px"><span style="width:9px;height:9px;border-radius:50%;background:{dot}"></span>{pn(k, 15)}</span><span class="pill {"ok" if cls == "good" else "crit" if cls == "bad" else cls}">{t(en, es)}</span></div>
  <div class="muted" style="font-size:12.5px">{html.escape(C.location_of(p["customer"]))} · {p["kwp"]:,.0f} kWp {maint}</div>
  <div style="display:flex;align-items:flex-end;justify-content:space-between"><span><span class="tlabel">{t("Power now", "Potencia")}</span><span class="tval" style="font-size:22px">{MG.fmt1(power)} kW</span></span><span style="text-align:right"><span class="tlabel">{t("Today", "Hoy")}</span><b style="font-size:16px">{MG.fmt_kwh(etoday)} kWh</b></span><span class="tlabel" style="gap:4px">{fresh}/{total} {t("live", "en vivo")}</span></div>
  <div style="display:flex;gap:4px">{bars}</div>
 </a>'''


def kpi_row(keys, label_en, label_es):
    power, energy, online = fleet_now(keys)
    w_pr = kwp_pr = w_av = kwp_av = 0.0
    for k in keys:
        pf = MG.PERF.get(k, {})
        kwp = MG.PLANTS[k]['kwp']
        if pf.get('pr') is not None:
            w_pr += pf['pr'] * kwp; kwp_pr += kwp
        if pf.get('avail') is not None:
            cw = kwp * (pf['coverage'] if pf.get('coverage') is not None else 1.0)   # v310: known time only
            w_av += pf['avail'] * cw; kwp_av += cw
    pr = w_pr / kwp_pr if kwp_pr else None
    av = w_av / kwp_av if kwp_av else None
    prt = '' if pr is None else ('good' if pr >= 0.75 else 'warn' if pr >= 0.65 else 'bad')
    avt = '' if av is None else ('good' if av >= 0.98 else 'warn' if av >= 0.95 else 'bad')
    mtd_p = sum(MG.MTD.get(k, {}).get('prod') or 0 for k in keys)
    mtd_e = sum(MG.MTD.get(k, {}).get('exp') or 0 for k in keys)
    pct = 100 * mtd_p / mtd_e if mtd_e else None
    return f'''<div class="grid g5" style="gap:12px">
 {tile("Power now", "Potencia ahora", f"{fmt(power)} <span class=unit>kW</span>", f"{online}/{len(keys)} {label_en} plants online", f"{online}/{len(keys)} plantas {label_es} en línea")}
 {tile("Energy today", "Energía hoy", f"{fmt(energy / 1000, 1)} <span class=unit>MWh</span>", "interval telemetry", "telemetría")}
 {tile("Performance · PR 30 d", "Desempeño · PR 30 d", fmt(pr, 3), "kWp-weighted · ≥0.75 green · ≥0.65 amber", "ponderado por kWp · ≥0.75 verde · ≥0.65 ámbar", tone=prt)}
 {tile("Availability · 30 d", "Disponibilidad · 30 d", (fmt(100 * av, 1) + "%") if av is not None else " - ", "≥98% green · ≥95% amber (IEC 63019)", "≥98% verde · ≥95% ámbar (IEC 63019)", tone=avt)}
 {tile(MG.MTD_TITLE[0], MG.MTD_TITLE[1], (fmt(pct) + "%") if pct is not None else " - ", f"{fmt(mtd_p / 1000, 1)} of {fmt(mtd_e / 1000, 1)} MWh expected", f"{fmt(mtd_p / 1000, 1)} de {fmt(mtd_e / 1000, 1)} MWh esperados", tone=("" if pct is None else "good" if pct >= 90 else "warn" if pct >= 70 else "bad"))}
</div>'''


def monitoring_overview(which=''):
    groups = [('PPA', PPA), ('CAPEX', CAPEX)] if not which else [(which.upper(), PPA if which == 'ppa' else CAPEX)]
    groups = [(g, ks) for g, ks in groups if ks]      # v279: no empty section (the demo has no CAPEX plant)
    power, energy, online = fleet_now(PPA + CAPEX)
    crit, warn = open_alerts()
    secs = ''.join(f'''
<div style="margin-top:22px;display:flex;flex-direction:column;gap:12px">
 <div class="kicker">{g} {t("plants", "plantas")}</div>
 {kpi_row(ks, g, g)}
 <div class="grid g3">{"".join(mon_tile(k) for k in ks)}</div>
</div>''' for g, ks in groups)
    body = f'''
<div style="display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap">
 <div style="display:flex;flex-direction:column;gap:4px"><div class="kicker">{t("Live", "En vivo")} · {MG.NOW_MX.strftime("%H:%M")} MX · {t("refreshes every 5 min", "se actualiza cada 5 min")}</div><h1 class="pt">{t("Fleet now", "Flota ahora")} - {fmt(power)} kW</h1></div>
 <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><span class="pill crit">{ico("bell", 14, "currentColor", 2.2)} {crit} {t("critical", "críticas")}</span><span class="pill warn">{warn} {t("warnings", "avisos")}</span></div>
</div>
{secs}'''
    return C.page('Monitoring', body, 'monitoring', which, refresh=300)


# ------------------------------------------------------------ v268 phone app
def app_plants():
    """Every active PPA plant as app_view wants it - the same live figures as
    the monitoring pages (MG), the loss figures from loss_daily (MG.LOSS).
    PPA only (Tomasz, 2026-09-29): CAPEX plants are not in the app."""
    today = dt.date.fromisoformat(MG.TODAY)
    d30 = (today - dt.timedelta(days=30)).isoformat()
    out = []
    for k in PPA:
        meta = MG.PLANTS.get(k)
        if not meta:
            continue
        state, s_en, s_es = MG.semaphore(k)
        _power_all, etoday, live, total = MG.plant_now(k)
        invs = app_inverters(k)
        # v273: 'power now' counts only inverters heard from in the last STALE_MIN;
        # with none fresh it is unknown (' - '), never an old reading shown as now
        fresh_kw = [i['power_kw'] for i in invs if i['state'] in ('ok', 'fault') and i['power_kw'] is not None]
        power = sum(fresh_kw) if fresh_kw else None
        alerts = [{'sev': a.get('sev'), 'since': a.get('since'),
                   'text': MG.alert_text(a.get('msg'), k, a.get('sn')) or MG.alert_phrase(a.get('metric')),
                   'inverter': MG.inverter_name(k, a['sn']) if a.get('sn') else ''}
                  for a in MG.ALERTS_OPEN.get(k, [])]
        days = []
        for dd, e, x in reversed(MG.DAILY.get(k, [])):
            if dd >= MG.TODAY:
                continue
            L = MG.LOSS.get((k, dd)) or {}
            # v276: the reconciled actual (day counter + what the next night's lifetime counter proved)
            days.append({'date': dd, 'actual': L.get('act') if L.get('act') is not None else e,
                         'expected': L.get('exp') or x, 'lost_kwh': L.get('lost'), 'lost_mxn': L.get('mxn'),
                         'catchup': bool(L.get('catchup_kwh')), 'tip': MG.loss_tip(k, dd)})
            if len(days) == 7:
                break
        loss = {'days': 0, 'kwh': 0.0, 'mxn': None, 'catchup': 0.0, 'tolerance': 0.0}
        for (pk, dd), L in MG.LOSS.items():
            if pk != k or not (d30 <= dd < MG.TODAY) or L.get('lost') is None:
                continue
            lost = max(0.0, L['lost'] or 0.0)
            loss['days'] += 1
            loss['kwh'] += lost
            loss['catchup'] += L.get('catchup_kwh') or 0.0
            loss['tolerance'] += L.get('tolerance_kwh') or 0.0
            for c, _en, _es in AV.CAUSES:
                loss[c] = loss.get(c, 0.0) + (L.get(c) or 0.0)
            if L.get('mxn') is not None:
                loss['mxn'] = (loss['mxn'] or 0.0) + L['mxn']
                if lost > 0:                         # the day's MXN split in the same shares as its kWh
                    for c, _en, _es in AV.CAUSES:
                        loss[c + '_mxn'] = loss.get(c + '_mxn', 0.0) + L['mxn'] * (L.get(c) or 0.0) / lost
        out.append({'slug': C.slug(k), 'name': name(k), 'where': C.location_of(meta['customer']),
                    'portfolio': meta.get('portfolio') or '', 'kwp': meta.get('kwp'),
                    'state': state, 'state_en': s_en, 'state_es': s_es,
                    'power_kw': power, 'today_kwh': etoday, 'inv_live': live, 'inv_total': total,
                    'alerts': alerts, 'days': days, 'loss30': loss, 'inverters': invs,
                    **app_perf(k, meta)})
    return out


def app_perf(k, meta):
    """v274: PR and availability over 30 days (MG.PERF, the numbers of the
    portal tiles) and today so far vs expected (app_view.today_vs_expected on
    the intraday chart's hourly data)."""
    pf = MG.PERF.get(k, {})
    ratio, act, exp, hours = AV.today_vs_expected(MG.HOURLY.get(MG.TODAY, {}).get(k, {}),
                                                  MG.IRR_H.get(MG.TODAY, {}).get(k, {}),
                                                  meta.get('kwp'), meta.get('pr'), MG.NOW_MX.hour)
    return {'pr30': pf.get('pr'), 'avail30': pf.get('avail'),
            'today_pct': ratio, 'today_act': act, 'today_exp': exp, 'today_hours': hours}


def app_inverters(k):
    """v273: the inverter table of the live plant page, for the phone. Same
    rules as monitoring_gen.plant_page: stale after STALE_MIN, fault = status
    flag 3, day-peak temperature amber/red, kWh per rated kW vs the median of
    the peers; configured inverters that never reported today are 'silent'."""
    invs = MG.LATEST.get(MG.TODAY, {}).get(k, [])
    peers = MG.peer_ratios({i['sn']: i['etoday'] for i in invs}, MG.RATED.get(k, {}))
    out = []
    for i in sorted(invs, key=lambda v: MG.inverter_sort(k, v['sn'])):
        stale = i['age_min'] > MG.STALE_MIN
        peak = MG.PEAK_T.get(MG.TODAY, {}).get(k, {}).get(i['sn'])
        pr_ = peers.get(i['sn'])
        out.append({'label': MG.NAMES.inverter_short(k, i['sn']) if MG.NAMES else (i.get('label') or i['sn']),
                    'sn': i['sn'], 'state': 'stale' if stale else ('fault' if i['status'] == 3 else 'ok'),
                    'power_kw': None if (stale or i['power_w'] is None) else i['power_w'] / 1000.0,
                    'today_kwh': i['etoday'], 'temp': i['temp'], 'peak': peak, 'temp_cls': MG.temp_class(peak),
                    'peer': pr_, 'peer_cls': MG.peer_class(pr_), 'last': i.get('last_mx') or '',
                    'age_min': None if i['age_min'] >= 9e8 else i['age_min']})
    seen = {i['sn'] for i in invs}
    for sn, label, _rated in MG.CONFIG_INV.get(k, []):
        if sn not in seen:
            out.append({'label': label or sn, 'sn': sn, 'state': 'silent', 'power_kw': None, 'today_kwh': None,
                        'temp': None, 'peak': None, 'temp_cls': '', 'peer': None, 'peer_cls': '', 'last': '', 'age_min': None})
    return out


def app_tickets():
    """v271: open tickets of PPA plants for the app's Tickets screen, each with
    its cost so far - the same query and arithmetic as the tickets page
    (argia.maintenance.ticket_cost_pg), so both show the same figure.
    Returns (tickets, (total_mxn, total_kwh)); the total counts each
    plant-day once, like the tickets dashboard."""
    from argia.maintenance import ticket_cost as TC
    from argia.maintenance import ticket_cost_pg as TCQ
    from argia.maintenance import tickets as TK
    from argia.store import pgq
    ppa = [k for k in PPA if k in MG.PLANTS]
    if not ppa:
        return [], (None, None)
    try:
        tks = [TK.ticket_from_row(r) for r in TK.rows_from_csv(pgq.psql_csv(
            TK.SELECT_TICKETS + " WHERE status IN (" + ",".join(TK._txt(x) for x in TK.OPEN_STATUSES) + ")"
            f" AND plant_key IN ({TCQ.in_list(ppa)})"
            " ORDER BY CASE priority WHEN 'P1' THEN 0 WHEN 'P2' THEN 1 WHEN 'P3' THEN 2 ELSE 3 END, created_at;"))]
    except Exception as exc:                          # noqa: BLE001 - no ticket table yet: the screen says 'no open tickets'
        print(f'portal_gen: app tickets unavailable: {type(exc).__name__}: {exc}', file=sys.stderr)
        return [], (None, None)
    costs = TCQ.costs_for(tks, pgq.psql_csv)
    now = dt.datetime.now(dt.timezone.utc)
    out, tariffs = [], {}
    for tk in tks:
        days = costs.get(tk.number, [])
        kwh, mxn = TC.total(days) if days else (None, None)
        for d in days:
            if d.mxn is not None and d.lost_kwh:
                tariffs[(tk.plant_key, d.day)] = d.mxn / d.lost_kwh
        opened = TC.mx_day(tk.created_at)
        out.append({'number': tk.number, 'plant': name(tk.plant_key), 'title': tk.title,
                    'priority': tk.priority, 'status_en': TK.STATUS_LABEL.get(tk.status, tk.status),
                    'status_es': TK.STATUS_LABEL_ES.get(tk.status, tk.status),
                    'assignee': tk.assigned_to, 'opened': opened.isoformat() if opened else '',
                    'inverter': MG.inverter_name(tk.plant_key, tk.inverter_sn) if tk.inverter_sn else '',
                    'lost_mxn': mxn, 'lost_kwh': kwh,
                    'over_sla': TK.sla_state(tk, now)[0] == 'breached'})
    tot_kwh, tot_mxn = TC.combined([(tk.plant_key, costs.get(tk.number, [])) for tk in tks], tariffs)
    return out, (tot_mxn, tot_kwh)


def write_bytes(rel, data):
    p = os.path.join(OUTROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'wb') as fh:
        fh.write(data)
    os.chmod(p, 0o644)


def write_bytes_if_changed(rel, data):
    """v317: the drawings are the same file run after run - leave them be."""
    p = os.path.join(OUTROOT, rel)
    try:
        with open(p, 'rb') as fh:
            if fh.read() == data:
                return
    except OSError:
        pass
    write_bytes(rel, data)


def write_app():
    """/app/ + the Home Screen icon. Returns the number of files written."""
    tickets, totals = app_tickets()
    write('app/index.html', AV.render(app_plants(), MG.NOW_MX.strftime('%Y-%m-%d %H:%M'), int(MG.NOW_MX.timestamp()),
                                      tickets, totals))
    write('app/manifest.webmanifest', AV.manifest())
    write('app/sw.js', AV.SW_JS)
    write_bytes('apple-touch-icon.png', AV.icon_png(180))
    for s in (192, 512):
        write_bytes(f'app/icon-{s}.png', AV.icon_png(s))
    return 6


# --------------------------------------------------------------------- io
def write(rel, content):
    p = os.path.join(OUTROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(plain(content))                     # v262: nothing from PG smuggles an em dash in
    os.chmod(p, 0o644)


def main():
    n = 0
    write('index.html', landing()); n += 1
    write('logged-out.html', signed_out_page()); n += 1
    write('no-access.html', no_access_page()); n += 1
    write('report/index.html', report_overview()); n += 1
    write('report/ppa/index.html', report_overview(PPA, 'ppa', 'PPA plants', 'Plantas PPA')); n += 1
    write('report/capex/index.html', report_overview(CAPEX, 'capex', 'CAPEX plants', 'Plantas CAPEX')); n += 1
    write('report/plants/index.html', plant_cards()); n += 1
    write('monitoring/index.html', monitoring_overview()); n += 1
    write('monitoring/ppa/index.html', monitoring_overview('ppa')); n += 1
    write('monitoring/capex/index.html', monitoring_overview('capex')); n += 1
    write('monitoring/performance/index.html', monitoring_performance()); n += 1
    write('monitoring/recon/index.html', monitoring_recon()); n += 1
    write('monitoring/losses/index.html', monitoring_losses()); n += 1
    write('monitoring/design/index.html', monitoring_design()); n += 1
    write('monitoring/recon/reconciliation.csv', MG.recon_csv(MG.RECON_M, MG.RECON_D)); n += 1   # v242: the accountant's export
    # parity phase: not-yet-rebuilt destinations land on the old site
    write('report/financial/index.html', financial_report()); n += 1
    write('report/invoices/index.html', invoices_page()); n += 1
    write('map/index.html', map_page()); n += 1
    # /setup/ (people, plants, finance, cfe, system, account) and /ask/ are
    # the live apps, proxied by nginx on this host too, with the portal skin
    for k in PPA + CAPEX:
        write(f'report/{C.slug(k)}/index.html', plant_report(k)); n += 1
        # the code is an internal alias: /report/gto1/ -> /report/taigene/
        write(f'report/{k.lower()}/index.html', C.redirect_page(f'/report/{C.slug(k)}/', name(k), name(k))); n += 1
        for fname, data, _did in MG.layout_images(k):       # v317: the string layout drawings
            write_bytes_if_changed(f'monitoring/{C.slug(k)}/{fname}', data); n += 1
        write(f'monitoring/{C.slug(k)}/index.html', monitoring_plant(k, MG.TODAY)); n += 1
        write(f'monitoring/{k.lower()}/index.html', C.redirect_page(f'/monitoring/{C.slug(k)}/', name(k), name(k))); n += 1
        for d in MG.DATES:
            if d != MG.TODAY:
                write(f'monitoring/{C.slug(k)}/d/{d}.html', monitoring_plant(k, d)); n += 1
    # v408: the pre-v214 root addresses (/gto1/, /capex/, /financial/, /portfolio/) still held frozen copies of
    # 6 Nov / 6 Sep behind the login - an old bookmark showed stale numbers. They are redirects now, rewritten
    # every run like the code aliases above (the retired report host already redirects the same paths).
    for k in PPA + CAPEX:
        write(f'{k.lower()}/index.html', C.redirect_page(f'/report/{C.slug(k)}/', name(k), name(k))); n += 1
    for old, to, en, es in LEGACY_ROOT:
        write(f'{old}/index.html', C.redirect_page(to, en, es)); n += 1
    write('engine/index.html', C.redirect_page(C.ENGINE_URL, 'Engine', 'Engine')); n += 1
    write('ags/index.html', C.redirect_page(C.AGS_URL, 'ARGIA Golden Standard', 'ARGIA Golden Standard')); n += 1
    # v268: the phone app - a failure here must never cost the rest of the portal
    try:
        n += write_app()
    except Exception as exc:                      # noqa: BLE001
        print(f'portal_gen: app FAILED: {type(exc).__name__}: {exc}', file=sys.stderr)
    print(f'portal_gen: wrote {n} pages under {OUTROOT}')


if __name__ == '__main__':
    main()
