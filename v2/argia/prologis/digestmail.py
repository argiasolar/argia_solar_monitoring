"""v429 - the 07:30 alarm digest of a measured platform, for ARGIA's O&M.

Tomasz, 30 Dec 2026, on the first digests: 23 lines, every one "TRIAGE OVERDUE", old and new mixed. This one answers
three questions in this order: what is new since yesterday's digest, what came back, what is still open - grouped by
what somebody has to do about it. The triage clock (a contract matter) is mentioned only once the daily review log runs.
"""
from __future__ import annotations

import datetime as dt
import html as _html
from typing import Dict, List

from argia.prologis import metering as M
from argia.prologis import places as PL

GROUPS = [("zero", "Inverters at zero", "Check on site or in Hark: the inverter gives nothing while the sun shines."),
          ("no_data", "No data", "Check the communication (router, gateway, power). Whether the plant produces is not known."),
          ("held", "Held at 0 % by the output limit", "The inverters are ordered to stand still. Check the export control and the meter, not the inverters."),
          ("setting", "Limit or contract to check", "The meters show something else than the registry says. Ask who set the limit, or correct the registry."),
          ("low", "Makes less than it normally does", "Compared with the plant's own best days of the last 30 days, at the same sun."),
          ("other", "Other", "")]


AL_SETTING = ("Export locked", "Fixed limit", "Exports, not registered")          # how argia.prologis.alarms starts these


def group_of(a) -> str:
    if a["kind"] == "comm_loss":
        return "no_data"
    if a["kind"] == "production_loss":
        return "held" if a["detail"].startswith("held") else "zero"
    if a["kind"] == "underperformance" and a["detail"].startswith(AL_SETTING):
        return "setting"
    return "low" if a["kind"] == "underperformance" else "other"


def _day(d: dt.date) -> str:
    return f"{d.day} {d:%b %Y}"


def line(a, site, now_local: dt.datetime, first_day: str) -> str:
    """What is wrong with one plant, in one short sentence."""
    g = group_of(a)
    n = (M.live(site, now_local).now or {}) if site else {}
    if g == "no_data":
        if not n.get("last_ts"):
            return "no data in the last 8 months"
        t = (dt.datetime.fromtimestamp(n["last_ts"], dt.timezone.utc) + M.MX_OFFSET).replace(tzinfo=None)
        days = (now_local.date() - t.date()).days
        return f"no data since {_day(t.date())}, {t:%H:%M}" + (f" ({days} days)" if days > 1 else "")
    if g in ("zero", "held") and n.get("down"):
        since = min(d["since"] for d in n["down"])
        k, tot = len(n["down"]), n["n_inv"]
        quiet = f", {len(n['silent'])} without data" if n.get("silent") else ""
        many = ("both" if tot == 2 else f"all {tot}") if k == tot else f"{k} of {tot}"
        return (f"{many} inverters at zero{quiet}, since {_day(dt.date.fromisoformat(since))}"
                + (" or earlier" if since == first_day else ""))
    return a["detail"]


def build(c, rg, now_local: dt.datetime) -> Dict:
    from argia.prologis import alarms as AL
    today = now_local.date().isoformat()
    prev = c.execute("SELECT created_utc FROM outbox WHERE kind='digest' AND ref<>? ORDER BY id DESC LIMIT 1", (today,)).fetchone()
    since = prev[0] if prev else (now_local - dt.timedelta(days=1) - M.MX_OFFSET).strftime("%Y-%m-%d %H:%M:%S")
    first = M.provider().status().get("first_day", "")
    name = lambda code: (rg.site(code).name if rg.site(code) else code)                          # noqa: E731
    rows: List[Dict] = [{"site": name(a["site_code"]), "code": a["site_code"], "group": group_of(a), "new": a["detected_utc"] > since,
                         "text": line(a, rg.site(a["site_code"]), now_local, first)} for a in AL.open_alarms(c)]
    pl = PL.Places(rg.sites)
    rank = pl.rank()
    for r in rows:
        s = rg.site(r["code"])
        r["city"], r["park"] = (pl.city(s), s.park or pl.city(s)) if s else ("Other", "Other")
    rows.sort(key=lambda r: (rank.get(r["code"], 999), r["group"]))
    back = [{"site": name(a["site_code"]), "code": a["site_code"], "group": group_of(a), "text": f"solved {AL.to_local(a['cleared_utc']):%d %b, %H:%M}"}
            for a in c.execute("SELECT * FROM alarms WHERE cleared_utc>? AND sample=0 ORDER BY cleared_utc", (since,))]
    work = ""
    if AL.setting(c, "review_start"):
        nowu = now_local - M.MX_OFFSET
        late = sum(1 for a in AL.open_alarms(c) if not a["triaged_utc"] and AL.triage_state(a, nowu) == "breached")
        miss = [d for d, st in AL.review_status(c, now_local.date(), days=7) if st == "missing"]
        work = (f"{late} alarms wait for triage longer than 4 business hours. " if late else "") + (f"Days without a review: {', '.join(miss)}." if miss else "")
    last_month_measured = bool(first) and first[:7] <= f"{now_local.date().replace(day=1) - dt.timedelta(days=1):%Y-%m}"
    extra = (AL._report_line(c, now_local.date()).strip() if last_month_measured else "") + " " + AL._scan_line(c, now_local - M.MX_OFFSET).strip()
    return {"day": now_local.date(), "rows": rows, "new": [r for r in rows if r["new"]], "known": [r for r in rows if not r["new"]], "back": back,
            "work": work.strip(), "extra": extra.strip()}


LABEL = {k: t for k, t, _ in GROUPS}


def tree(rows: List[Dict]) -> List:
    """[(city, [(park, [rows])])] in the order of the rows (v430: plants of one place stand together)."""
    out: List = []
    for r in rows:
        if not out or out[-1][0] != r["city"]:
            out.append((r["city"], []))
        if not out[-1][1] or out[-1][1][-1][0] != r["park"]:
            out[-1][1].append((r["park"], []))
        out[-1][1][-1][1].append(r)
    return out


def counts(rows: List[Dict]) -> List:
    """[(group, title, hint, how many)] of the groups that occur: the summary line."""
    return [(k, t, h, n) for k, t, h in GROUPS for n in [sum(r["group"] == k for r in rows)] if n]


def subject(d: Dict) -> str:
    n, b = len(d["new"]), len(d["back"])
    return (f"[ARGIA for Prologis] Alarms {d['day']:%d %b %Y}: " + (f"{n} new" if n else "nothing new") + (f", {b} solved" if b else "")
            + f", {len(d['known'])} still open")


def _tree_text(rows: List[Dict]) -> List[str]:
    out = []
    for city, parks in tree(rows):
        out += ["", f"{city.upper()} ({sum(len(rs) for _, rs in parks)})"]
        for park, rs in parks:
            out += [f"  {park}"] + [f"    - {r['site']}: {r['text']} [{LABEL[r['group']]}]" for r in rs]
    return out


def text(d: Dict, base_url: str) -> str:
    out = [f"ARGIA for Prologis - alarms {d['day']:%A %d %B %Y}", "", f"NEW SINCE YESTERDAY: {len(d['new']) or 'nothing'}"]
    out += _tree_text(d["new"])
    if d["back"]:
        out += ["", f"SOLVED: {len(d['back'])}"] + [f"- {r['site']}: {LABEL[r['group']].lower()}, {r['text']}" for r in d["back"]]
    out += ["", f"STILL OPEN: {len(d['known'])}"]
    out += [f"  {n} x {title.lower()}. {hint}".rstrip() for _, title, hint, n in counts(d["known"])]
    out += _tree_text(d["known"])
    out += [""] + [x for x in (d["work"], d["extra"]) if x] + [f"{base_url}/alarms/"]
    return "\n".join(out)


def page(d: Dict, base_url: str) -> str:
    from argia.prologis.perfmail import DEEP, INK, LINE, MUTED, TEAL
    e = _html.escape
    td = f"padding:6px 8px;border-bottom:1px solid {LINE};font-size:13px;vertical-align:top"
    link = lambda r: f'<a href="{e(base_url)}/sites/{e(r["code"])}/" style="color:{DEEP};text-decoration:none"><b>{e(r["site"])}</b></a>'      # noqa: E731

    def of_group(r):                                              # its own function: Python 3.11 allows no nested quotes in an f-string
        return f'<div style=font-size:11px;color:{MUTED}>{e(LABEL[r["group"]])}</div>'

    def table(rs, tag=False):
        return '<table width="100%" cellpadding="0" cellspacing="0">' + "".join(
            f'<tr><td width="38%" style="{td}">{link(r)}</td><td style="{td}">{e(r["text"])}{of_group(r) if tag else ""}</td></tr>' for r in rs) + "</table>"

    def branches(rows):
        out = ""
        for city, parks in tree(rows):
            out += f'<div style="background:#e3efed;color:{DEEP};font-size:14px;font-weight:700;padding:6px 8px;margin-top:14px">{e(city)} ({sum(len(rs) for _, rs in parks)})</div>'
            for park, rs in parks:
                out += f'<div style="background:#f4f8f7;color:{DEEP};font-size:12px;font-weight:700;padding:5px 8px 5px 16px">{e(park)}</div>' + table(rs, True)
        return out
    h2 = lambda t, col=DEEP: f'<h2 style="font-size:15px;color:{col};margin:22px 0 4px">{t}</h2>'                                                 # noqa: E731
    body = h2(f"New since yesterday: {len(d['new']) or 'nothing'}", "#b2443c" if d["new"] else "#3f7a1c") + branches(d["new"])
    if d["back"]:
        body += h2(f"Solved: {len(d['back'])}", "#3f7a1c") + table(d["back"], True)
    body += h2(f"Still open: {len(d['known'])}")
    body += "".join(f'<div style="font-size:12px;padding:2px 0"><b>{n} · {e(title)}</b> <span style="color:{MUTED}">{e(hint)}</span></div>' for _, title, hint, n in counts(d["known"]))
    body += branches(d["known"])
    foot = "".join(f'<p style="font-size:12px;color:#8a5a10">{e(x)}</p>' for x in (d["work"], d["extra"]) if x)
    return (f'<!doctype html><html><body style="margin:0;background:#f3f5f4;font-family:Arial,Helvetica,sans-serif;color:{INK}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:18px 8px"><table role="presentation" width="680" cellpadding="0" cellspacing="0" style="max-width:680px;width:100%;background:#fff;border:1px solid {LINE};border-radius:12px">'
            f'<tr><td style="padding:18px 22px;border-bottom:3px solid {TEAL}"><table role="presentation" width="100%"><tr><td><div style="font-size:19px;font-weight:700;color:{DEEP}">Prologis Mexico - alarms for ARGIA O&amp;M</div>'
            f'<div style="font-size:13px;color:{MUTED};padding-top:3px">{d["day"]:%A %d %B %Y}</div></td><td align="right"><img src="cid:argialogo" alt="ARGIA" height="20" style="height:20px"></td></tr></table></td></tr>'
            f'<tr><td style="padding:4px 22px 18px">{body}{foot}<p style="font-size:12px;margin-top:18px"><a href="{e(base_url)}/alarms/" style="color:#05847d">Open the alarms page</a></p></td></tr></table></td></tr></table></body></html>')
