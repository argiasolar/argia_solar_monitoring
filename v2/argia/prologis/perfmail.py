"""v428 - the daily performance e-mail of the Prologis platform.

Tomasz, 28 Dec 2026: Prologis is "mainly interested in daily performance emails, and reports once a month", at a very
high level: weather, generation, performance. One e-mail each morning about the day before: the portfolio, the cities
and every operating plant. No fault details: a plant that needs attention reads "ARGIA is checking"; the details are in
the alarm digest, which is for ARGIA.

Only from measured data (argia.prologis.measured). While the setting ``mail_only_to`` is set, every message of the
platform goes to that address alone (argia.prologis.alarms.queue and deliver).

Pure apart from the metering source: ``build`` collects, ``subject`` / ``text`` / ``page`` write.
"""
from __future__ import annotations

import datetime as dt
import html as _html
from typing import Dict, List, Optional

from argia.prologis import metering as M
from argia.prologis import places as PL

DEEP, TEAL, INK, MUTED, LINE = "#1B4D4A", "#23B2A9", "#14211f", "#6b7a78", "#e2e7e6"
STATUS = {"ok": ("Producing", "#e8f5e0", "#3f7a1c"), "checking": ("ARGIA is checking", "#fdf0dc", "#8a5a10"),
          "partial": ("Partial data", "#eceff1", "#55615f"), "no_data": ("No data", "#eceff1", "#55615f"), "not_connected": ("Not connected yet", "#eceff1", "#55615f")}
AVAIL_OK = 0.90                      # below this share of the sunny readings the day needs a look
STALE_H = 2.0


def day_status(r: M.DayResult, connected: bool, kwp: float = 0.0, scheme: str = "") -> str:
    """What a reader at Prologis is told about one plant's day."""
    from argia.prologis.alarms import STOPPED_YIELD
    if not connected:
        return "not_connected"
    if not r.has_data or r.data_share < 0.10:
        return "no_data"
    if r.mode == "building" and r.data_share >= M.PR_COMPLETE and str(scheme or "").upper() == M.ZERO_EXPORT:
        return "ok" if r.availability is None or r.availability >= AVAIL_OK else "checking"      # v430: it made what the building used
    if r.kwh < 1.0 and r.data_share >= 0.5:
        return "checking"
    if r.data_share < M.PR_COMPLETE:                                  # v429: 3 kWh before a plant fell silent is not "Producing"
        return "partial"
    if kwp and r.kwh / kwp < STOPPED_YIELD and str(scheme or "").upper() != M.ZERO_EXPORT:      # as the alarm rule
        return "checking"
    if r.kwh < 1.0 or (r.availability is not None and r.availability < AVAIL_OK):
        return "checking"
    return "ok"


def build(rg, day: dt.date, now_local: dt.datetime) -> Dict:
    op = rg.operating
    pl = PL.Places(rg.sites)
    rows: List[Dict] = []
    totals: Dict[dt.date, float] = {}
    same_now = same_ref = 0.0
    same_n = 0
    for i, s in enumerate(op):
        h = M.history(s, day, 30, i, len(op))
        r = next((d for d in h if d.day == day), None) or M.day_result(s.code, s.lat, s.lon, s.kwp, day)
        for d in h:
            if d.has_data:
                totals[d.day] = totals.get(d.day, 0.0) + d.kwh
        whole = r.has_data and r.data_share >= M.PR_COMPLETE
        ref = [d.kwh for d in h if d.has_data and d.data_share >= M.PR_COMPLETE and day - dt.timedelta(days=7) <= d.day < day]
        if whole and len(ref) >= 3:                                   # like with like: only plants measured then and now
            same_now, same_ref, same_n = same_now + r.kwh, same_ref + sum(ref) / len(ref), same_n + 1
        limited = M.day_limited(s, r) if r.has_data else M.output_limited(s, h)
        pr = r.pr if r.has_data and r.irr_ok and not limited and r.data_share >= M.PR_COMPLETE else None
        rows.append({"code": s.code, "name": s.name, "city": pl.city(s), "park": s.park or pl.city(s), "kwp": s.kwp, "kwh": r.kwh if r.has_data else None,
                     "irr": r.irr_kwh_m2 if r.has_data and r.irr_ok and r.irr_kwh_m2 > 0 else None, "pr": pr, "limited": limited,
                     "temp": r.temp_max, "whole": whole, "status": day_status(r, M.live(s, now_local, i, len(op)).now is not None, s.kwp, s.scheme)})
    rank = pl.rank()
    rows.sort(key=lambda x: rank[x["code"]])
    avg = lambda v: sum(v) / len(v) if v else None                                    # noqa: E731
    cities = []
    for c in sorted({x["city"] for x in rows}):
        rs = [x for x in rows if x["city"] == c]
        cities.append({"city": c, "plants": len(rs), "with_data": sum(x["whole"] for x in rs), "kwh": sum(x["kwh"] or 0.0 for x in rs),
                       "irr": avg([x["irr"] for x in rs if x["irr"] is not None]), "temp": avg([x["temp"] for x in rs if x["temp"] is not None])})
    p = [x for x in rows if x["pr"] is not None]
    tot = sum(x["kwh"] or 0.0 for x in rows)
    last = int(M.provider().status().get("refresh_ts") or 0)
    age_h = ((now_local - M.MX_OFFSET).replace(tzinfo=dt.timezone.utc).timestamp() - last) / 3600.0
    return {"day": day, "rows": rows, "cities": cities, "kwh": tot, "vs7": same_now / same_ref - 1.0 if same_ref else None, "n7": same_n,
            "irr": avg([x["irr"] for x in rows if x["irr"] is not None]),
            "pr": sum(x["kwh"] for x in p) / sum(x["kwp"] * x["irr"] for x in p) if p else None, "pr_plants": len(p),
            "plants": len(rows), "with_data": sum(x["whole"] for x in rows), "co2_t": tot * M.CO2_KG_PER_KWH / 1000.0,
            "tree": [(c.name, group([x for x in rows if x["code"] in {s.code for s in c.sites}]),
                      [(p.name, group(xs), xs) for p in c.children for xs in [[x for x in rows if x["code"] in {s.code for s in p.sites}]] if xs])
                     for c in pl.root.children if any(s.code == x["code"] for s in c.sites for x in rows)],
            "days": [(d, totals.get(d)) for d in (day - dt.timedelta(days=k) for k in range(13, -1, -1))],
            "warning": "" if age_h <= STALE_H else f"The last reading from the plants is {age_h:.0f} hours old. The figures may be incomplete."}


def group(xs: List[Dict]) -> Dict:
    """The summary of a park or a city: energy, kWh per kWp of the plants with data, PR of the plants that have one."""
    p, w = [x for x in xs if x["pr"] is not None], [x for x in xs if x["kwh"] is not None]
    kwp = sum(x["kwp"] for x in w)
    return {"plants": len(xs), "with_data": sum(x["whole"] for x in xs), "kwp": sum(x["kwp"] for x in xs), "kwh": sum(x["kwh"] for x in w) if w else None,
            "yield": sum(x["kwh"] for x in w) / kwp if kwp else None, "pr": sum(x["kwh"] for x in p) / sum(x["kwp"] * x["irr"] for x in p) if p else None}


def _n(v: Optional[float], d: int = 0, unit: str = "") -> str:
    return "-" if v is None else f"{v:,.{d}f}{unit}"


def _pr(x: Dict) -> str:
    return "limited output" if x["limited"] and x["status"] in ("ok", "checking") else ("-" if x["pr"] is None else f"{x['pr'] * 100:.0f} %")


def subject(d: Dict) -> str:
    return f"[ARGIA for Prologis] Daily performance {d['day']:%d %b %Y}: {d['kwh'] / 1000:.1f} MWh, {d['with_data']} of {d['plants']} plants with a full day of data"


def _vs(d: Dict) -> str:
    return "" if d["vs7"] is None else f"{d['vs7'] * 100:+.0f} % against the week before ({d['n7']} plants measured in both)"


def text(d: Dict, base_url: str, only: str = "") -> str:
    out = [f"ARGIA for Prologis - daily performance {d['day']:%A %d %B %Y}", ""]
    out += [d["warning"], ""] if d["warning"] else []
    out += [f"Energy: {d['kwh'] / 1000:.1f} MWh ({_vs(d) or 'first day'})", f"Sun: {_n(d['irr'], 1)} kWh/m2",
            f"Performance ratio: {'-' if d['pr'] is None else format(d['pr'] * 100, '.0f') + ' %'} ({d['pr_plants']} plants)",
            f"Plants with a full day of data: {d['with_data']} of {d['plants']}", ""]
    for c in d["cities"]:
        out.append(f"{c['city']}: {c['kwh'] / 1000:.1f} MWh, sun {_n(c['irr'], 1)} kWh/m2, {_n(c['temp'])} C, {c['with_data']} of {c['plants']} plants with a full day of data")
    out.append("")
    for city, cg, parks in d["tree"]:
        out += [f"{city.upper()} - {_sum_txt(cg)}"]
        for park, pg, xs in parks:
            out += [f"  {park} - {_sum_txt(pg)}"] + [f"    - {x['name']}: " + ("" if x["kwh"] is None else f"{_n(x['kwh'])} kWh, PR {_pr(x)}, ") + f"{STATUS[x['status']][0]}" for x in xs]
    out += ["", f"{base_url}/", ""] + ([PREVIEW % only] if only else [])
    return "\n".join(out)


def _sum_txt(z: Dict) -> str:
    return ("no data, " if z["kwh"] is None else f"{_n(z['kwh'])} kWh, ") + f"{z['with_data']} of {z['plants']} plants with a full day of data" + ("" if z["pr"] is None else f", PR {z['pr'] * 100:.0f} %")


PREVIEW = "Test phase: this e-mail goes only to %s. It is the version Prologis would receive; faults and alarms are in ARGIA's own alarm digest."


def page(d: Dict, base_url: str, only: str = "") -> str:
    """E-mail HTML: tables and inline styles only."""
    e = _html.escape
    td = f"padding:7px 8px;border-bottom:1px solid {LINE};font-size:13px"
    th = f"padding:6px 8px;border-bottom:1px solid {LINE};font-size:11px;color:{MUTED};text-align:left"
    n = ";text-align:right;white-space:nowrap"
    tile = lambda lab, val, sub: (f'<td width="25%" valign="top" style="background:#f3f8f7;border-radius:8px;padding:12px 12px"><div style="font-size:11px;color:{MUTED}">{lab}</div>'     # noqa: E731
                                  f'<div style="font-size:22px;font-weight:700;color:{DEEP};padding:3px 0">{val}</div><div style="font-size:11px;color:{MUTED}">{sub}</div></td>')
    gap = '<td width="8"></td>'
    tiles = gap.join([tile("Energy", f"{d['kwh'] / 1000:.1f} MWh", e(_vs(d) or "first measured day")), tile("Sun", _n(d["irr"], 1) + ' <span style="font-size:13px">kWh/m²</span>', "average of the plants' own sensors"),
                      tile("Performance ratio", "-" if d["pr"] is None else f"{d['pr'] * 100:.0f} %", f"{d['pr_plants']} plants with a sun sensor and no output limit"),
                      tile("Full day of data", f"{d['with_data']} of {d['plants']}", f"{d['co2_t']:.1f} t CO₂ avoided")])
    top = max([v or 0.0 for _, v in d["days"]] + [1.0])
    bars = "".join(f'<td valign="bottom" align="center" style="padding:0 2px"><div style="font-size:9px;color:{MUTED}">{"" if v is None else f"{v / 1000:.0f}"}</div>'
                   f'<div style="height:{max(1, round(80 * (v or 0) / top))}px;background:{DEEP if x == d["day"] else TEAL if v else LINE};border-radius:2px 2px 0 0;font-size:1px;line-height:1px">&nbsp;</div>'
                   f'<div style="font-size:9px;color:{MUTED};padding-top:3px">{x:%d}</div></td>' for x, v in d["days"])
    cities = "".join(f'<tr><td style="{td}"><b>{e(c["city"])}</b></td><td style="{td}{n}">{c["kwh"] / 1000:.1f}</td><td style="{td}{n}">{_n(c["irr"], 1)}</td>'
                     f'<td style="{td}{n}">{_n(c["temp"], 0, " °C")}</td><td style="{td}{n}">{c["with_data"]} of {c["plants"]}</td></tr>' for c in d["cities"])
    rows = ""
    sums = lambda name, z, bg, pad, size: (f'<tr style="background:{bg}"><td style="{td};padding-left:{pad}px;font-size:{size}px"><b style="color:{DEEP}">{e(name)}</b></td><td style="{td}{n}"><b>{_n(z["kwh"])}</b></td>'      # noqa: E731
                                           f'<td style="{td}{n}"><b>{_n(z["yield"], 1)}</b></td><td style="{td}{n}"><b>{"-" if z["pr"] is None else format(z["pr"] * 100, ".0f") + " %"}</b></td>'
                                           f'<td style="{td}{n};font-size:11px;color:{MUTED}">{z["with_data"]} of {z["plants"]}</td></tr>')
    for city, cg, parks in d["tree"]:
        rows += sums(city, cg, "#e3efed", 8, 14)
        for park, pg, xs in parks:
            rows += sums(park, pg, "#f4f8f7", 18, 13)
            for x in xs:
                lab, bg, fg = STATUS[x["status"]]
                rows += (f'<tr><td style="{td};padding-left:30px"><a href="{e(base_url)}/sites/{e(x["code"])}/" style="color:{DEEP};text-decoration:none">{e(x["name"])}</a>'
                         f'<div style="font-size:11px;color:{MUTED}">{_n(x["kwp"])} kWp</div></td><td style="{td}{n}">{_n(x["kwh"])}</td>'
                         f'<td style="{td}{n}">{_n(x["kwh"] / x["kwp"] if x["kwh"] is not None and x["kwp"] else None, 1)}</td><td style="{td}{n}">{_pr(x)}</td>'
                         f'<td style="{td}{n}"><span style="background:{bg};color:{fg};border-radius:10px;padding:2px 9px;font-size:11px;font-weight:700">{lab}</span></td></tr>')
    rows += sums(f"Total, {d['plants']} plants", group(d["rows"]), "#d3e6e3", 8, 14)
    h2 = f'style="font-size:15px;color:{DEEP};margin:22px 0 6px"'
    warn = f'<p style="background:#fdf0dc;color:#8a5a10;border-radius:8px;padding:9px 12px;font-size:13px">{e(d["warning"])}</p>' if d["warning"] else ""
    return (f'<!doctype html><html><body style="margin:0;background:#f3f5f4;font-family:Arial,Helvetica,sans-serif;color:{INK}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:18px 8px"><table role="presentation" width="680" cellpadding="0" cellspacing="0" style="max-width:680px;width:100%;background:#fff;border:1px solid {LINE};border-radius:12px">'
            f'<tr><td style="padding:18px 22px;border-bottom:3px solid {TEAL}"><table role="presentation" width="100%"><tr><td><div style="font-size:19px;font-weight:700;color:{DEEP}">Prologis Mexico rooftop solar</div>'
            f'<div style="font-size:13px;color:{MUTED};padding-top:3px">Daily performance · {d["day"]:%A %d %B %Y}</div></td><td align="right"><img src="cid:argialogo" alt="ARGIA" height="20" style="height:20px"></td></tr></table></td></tr>'
            f'<tr><td style="padding:18px 22px">{warn}<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{tiles}</tr></table>'
            f'<h2 {h2}>Energy per day, MWh</h2><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{bars}</tr></table>'
            f'<h2 {h2}>Cities</h2><table width="100%" cellpadding="0" cellspacing="0"><tr><th style="{th}"></th><th style="{th}{n}">MWh</th><th style="{th}{n}">Sun kWh/m²</th><th style="{th}{n}">Highest temp.</th><th style="{th}{n}">Full day of data</th></tr>{cities}</table>'
            f'<h2 {h2}>Plants</h2><table width="100%" cellpadding="0" cellspacing="0"><tr><th style="{th}"></th><th style="{th}{n}">kWh</th><th style="{th}{n}">kWh/kWp</th><th style="{th}{n}">PR</th><th style="{th}{n}">Status</th></tr>{rows}</table>'
            f'<p style="font-size:11px;color:{MUTED};margin-top:16px">PR = performance ratio: energy made against the sun measured on the roof. Limited output: the plant makes what the building uses, so no PR is shown. '
            f'<a href="{e(base_url)}/" style="color:#05847d">Open the platform</a></p>' + (f'<p style="font-size:11px;color:{MUTED}">{e(PREVIEW % only)}</p>' if only else "")
            + "</td></tr></table></td></tr></table></body></html>")
