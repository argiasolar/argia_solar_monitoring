"""v408 - the portal and month-end watch (Tomasz, 1 Dec 2026: "please run some tests to see what pages are also
not correctly updated, make sure we are consistent through the whole portal ... and that we have some
verification checks running on server to make sure we are not missing anything! we need to have bulletproof
infrastructure in order to be able to handle companies like prologis and others consistently"). PURE.

What 1 Dec showed: every job ran and the health file said "ok", yet a person found, one by one, the invoices
held, a month not closed, the overview calling the finished month "This month", 0.0 of 0.0 MWh on the
monitoring page, and copies of 6 Nov / 6 Sep still served behind the login. Nothing checked the RESULT. This
module judges the result, from facts scripts/portal_check.py reads (every 30 min, before the health job):

* the data closes: every day up to yesterday is in daily_production (fleet: CRITICAL; per plant: WARNING);
* the portal rebuilds: its main pages are minutes old (CRITICAL), and no page outside the archives is older
  than a day - a page nobody rewrites any more is a frozen copy (WARNING);
* the pages say what the data says: the overview's "data ... -> <last closed day>", no "This month" for a
  finished month, no "0.0 of 0.0 MWh" (WARNING);
* the month end happens: from 06:40 MX on the 1st every PPA plant's previous month is closed, from 07:45 every
  PPA invoice is issued and none is held, and each invoice equals the daily table (CRITICAL);
* the pages agree with each other: the invoice page total, the PPA report's month and the register (WARNING);
* v410, the mails too: the 19:00 daily performance mail went out (WARNING), its month figure covers the month
  of the last closed day and is named, and no plant's month is below its own yesterday (CRITICAL). On 1 Dec the
  pages were watched and the mail said "Month to date 0 kWh" for every plant - nobody checked what it said.

CRITICAL findings are in the health file's monitoring scope (the office Pi pushes them to the phone);
WARNINGs ride the alert record and the 19:00 mail.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from argia.alerts.monitor import SEV_CRIT, SEV_WARN, Alert
from argia.report import fleet_months as FM

DATA_READY_MX = dt.time(7, 0)          # the KPI job closes yesterday at 06:00 MX
CLOSE_DUE_MX = dt.time(6, 40)          # argia-recon-close runs 06:10 MX on the 1st
INVOICE_DUE_MX = dt.time(7, 45)        # argia-invoice runs 07:30 MX on the 1st
MAIN_PAGE_MAX_MIN = 30.0               # argia-portal-gen rewrites them every 5 min
PAGE_MAX_H = 26.0                      # every non-archive page is rewritten at least daily
KWH_TOL = 0.05                         # the register keeps the annex's one-decimal kWh
PERF_MAIL_DUE_MX = dt.time(19, 30)     # argia-dailyperf sends at 19:00 MX (v410)

MAIN_PAGES = ("/index.html", "/report/index.html", "/report/ppa/index.html", "/report/capex/index.html",
              "/report/financial/index.html", "/report/invoices/index.html", "/monitoring/index.html",
              "/monitoring/ppa/index.html", "/monitoring/losses/index.html", "/app/index.html")
ARCHIVE = re.compile(r"^/(invoices/|ppa-report/\d{4}-\d{2}/|docs/|setup/|ask/)|/d/\d{4}-\d{2}-\d{2}\.html$")
"""Written once and kept: invoice months, a published PPA report month, the docs (built at deploy), the
live apps' redirect stubs, the monitoring day pages."""
NO_RUNNING_MONTH = ("/report/index.html", "/report/ppa/index.html", "/report/capex/index.html",
                    "/monitoring/design/index.html", "/monitoring/losses/index.html")
"""Pages that must not say "This month" once the last closed day ended its month."""


def expected_last_closed(now_mx: dt.datetime) -> dt.date:
    """The last day that should be closed in daily_production at ``now_mx``."""
    back = 1 if now_mx.time() >= DATA_READY_MX else 2
    return now_mx.date() - dt.timedelta(days=back)


def previous_month(today: dt.date) -> str:
    return (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")


# ------------------------------------------------------------------ data
def data_findings(fleet_last: Optional[str], plant_last: Dict[str, Optional[str]], now_mx: dt.datetime,
                  names: Optional[Dict[str, str]] = None) -> List[Alert]:
    names = names or {}
    exp = expected_last_closed(now_mx).isoformat()
    out: List[Alert] = []
    if fleet_last is None or fleet_last < exp:
        out.append(Alert("daily-close-late", SEV_CRIT, "daily production not closed",
                         f"The newest closed day is {fleet_last or 'none'}, {exp} was due by "
                         f"{DATA_READY_MX:%H:%M} MX - the KPI job did not close the day; every report, "
                         "loss figure and month total is behind."))
    late = sorted((pk, d) for pk, d in plant_last.items() if d is None or d < exp)
    for pk, d in late:
        out.append(Alert(f"plant-days-missing:{pk}", SEV_WARN,
                         f"{names.get(pk, pk)}: no closed day since {d or 'ever'}",
                         f"{names.get(pk, pk)} ({pk}) has no daily production after {d or '-'} ({exp} was due). "
                         "Its month totals, losses and expected figures are short until it reports."))
    return out


# ------------------------------------------------------------------ pages
def page_findings(ages_min: Dict[str, float], texts: Dict[str, str], last_closed: Optional[str]) -> List[Alert]:
    """``ages_min``: {path under the portal root: minutes since written} for every .html;
    ``texts``: {path: visible text} of the pages judged by content."""
    out: List[Alert] = []
    stale = [(p, ages_min[p]) for p in MAIN_PAGES if p in ages_min and ages_min[p] > MAIN_PAGE_MAX_MIN]
    missing = [p for p in MAIN_PAGES if p not in ages_min]
    if stale or missing:
        out.append(Alert("portal-stale", SEV_CRIT, "portal not rebuilding",
                         "; ".join([f"{p} {a:,.0f} min old" for p, a in stale] + [f"{p} missing" for p in missing])
                         + f" - argia-portal-gen rewrites these every 5 min (limit {MAIN_PAGE_MAX_MIN:.0f} min)."))
    frozen = sorted(p for p, a in ages_min.items() if a > PAGE_MAX_H * 60 and not ARCHIVE.search(p))
    if frozen:
        out.append(Alert("portal-frozen", SEV_WARN, f"{len(frozen)} portal page(s) nobody rewrites",
                         "Served behind the login but not rewritten for over "
                         f"{PAGE_MAX_H:.0f} h - a frozen copy shows old numbers: " + ", ".join(frozen[:12])
                         + (" ..." if len(frozen) > 12 else "")))
    if last_closed:
        rep = texts.get("/report/index.html")
        if rep is not None and f"→ {last_closed}" not in rep:
            m = re.search(r"data \d{4}-\d{2}-\d{2} → (\d{4}-\d{2}-\d{2})", rep)
            out.append(Alert("portal-asof", SEV_WARN, "report overview behind the data",
                             f"/report/ says data through {m.group(1) if m else '?'}, the database has {last_closed}."))
        if FM.month_complete(last_closed):
            bad = [p for p in NO_RUNNING_MONTH if "This month" in texts.get(p, "")]
            if bad:
                out.append(Alert("portal-month-label", SEV_WARN, "finished month called \"This month\"",
                                 f"{FM.month_name(last_closed[:7])} is complete but " + ", ".join(bad)
                                 + " still call it \"This month\"."))
    empty = [p for p in ("/monitoring/index.html", "/monitoring/ppa/index.html")
             if "0.0 of 0.0 MWh" in texts.get(p, "")]
    if empty:
        out.append(Alert("portal-empty-month", SEV_WARN, "month figure with no days in it",
                         ", ".join(empty) + " show \"0.0 of 0.0 MWh expected\"."))
    return out


# ------------------------------------------------------------------ month end
def month_end_findings(now_mx: dt.datetime, ppa: Sequence[str], closed: Dict[str, bool],
                       register: Dict[str, Optional[float]], table: Dict[str, Optional[float]],
                       invariants: Optional[dict], names: Optional[Dict[str, str]] = None) -> List[Alert]:
    """The previous month of ``now_mx``: closed (from 06:40 MX on the 1st), invoiced and not held (from 07:45),
    each invoice = its daily table. ``register``: produced_kwh of the invoicing row (None = not issued);
    ``invariants``: the month's invariants_YYYYMM.json (None = the invoice run never wrote it)."""
    names = names or {}
    nm = lambda pk: names.get(pk, pk)               # noqa: E731
    ym = previous_month(now_mx.date())
    first_day = now_mx.day == 1
    out: List[Alert] = []
    if not (first_day and now_mx.time() < CLOSE_DUE_MX):
        open_ = [pk for pk in ppa if not closed.get(pk)]
        if open_:
            out.append(Alert(f"month-close-missing:{ym}", SEV_CRIT, f"{ym} not closed for {len(open_)} PPA plant(s)",
                             ", ".join(nm(pk) for pk in open_) + f": the {ym} reconciliation is not closed, so "
                             "the invoice run holds them. Close the month (portal /monitoring/recon/) or fix the data."))
    if first_day and now_mx.time() < INVOICE_DUE_MX:
        return out
    if invariants is None:
        out.append(Alert(f"invoices-missing:{ym}", SEV_CRIT, f"{ym} invoices not issued",
                         f"No invariants_{ym.replace('-', '')}.json: the invoice run for {ym} did not run or failed."))
        return out
    held = sorted(n for n, v in (invariants.get("plants") or {}).items() if v)
    not_issued = [pk for pk in ppa if register.get(pk) is None]
    if held or not_issued:
        out.append(Alert(f"invoices-held:{ym}", SEV_CRIT, f"{ym}: {len(held) + len(not_issued)} invoice(s) held or missing",
                         ("held by the invariants: " + ", ".join(f"{n} ({invariants['plants'][n][0]})" for n in held)
                          if held else "")
                         + ("; " if held and not_issued else "")
                         + ("not in the register: " + ", ".join(nm(pk) for pk in not_issued) if not_issued else "")))
    off = [(pk, register[pk], table.get(pk)) for pk in ppa
           if register.get(pk) is not None and (table.get(pk) is None or abs(register[pk] - table[pk]) > KWH_TOL)]
    if off:
        out.append(Alert(f"invoice-vs-table:{ym}", SEV_CRIT, f"{ym}: invoice differs from the daily table",
                         "; ".join(f"{nm(pk)} invoiced {r:,.2f} kWh, daily table "
                                   f"{'-' if t_ is None else f'{t_:,.2f}'}" for pk, r, t_ in off)
                         + " - the annex's day table must add up to the invoice."))
    return out


def cross_page_findings(ym: str, register_total: Optional[float], table_total: Optional[float],
                        texts: Dict[str, str]) -> List[Alert]:
    """The previous month as three pages show it: the invoice page, the PPA report index - against the
    register and the daily table."""
    out: List[Alert] = []
    inv = texts.get("/report/invoices/index.html")
    if inv is not None and register_total is not None:
        want = f"{register_total:,.0f} kWh"
        if f"{FM.month_name(ym)}" in inv and want not in inv:
            out.append(Alert(f"page-invoices-total:{ym}", SEV_WARN, f"invoice page total differs ({ym})",
                             f"/report/invoices/ does not show the register's {want} for {FM.month_name(ym)}."))
    ppa = texts.get("/ppa-report/index.html")
    if ppa is not None and table_total is not None:
        m = re.search(re.escape(FM.month_name(ym)) + r"\s+\S+\s+([\d,]+\.\d)", ppa)
        if m is None:
            out.append(Alert(f"page-ppa-report-month:{ym}", SEV_WARN, f"PPA report has no {ym} row",
                             f"/ppa-report/ does not list {FM.month_name(ym)}."))
        elif abs(float(m.group(1).replace(",", "")) - table_total / 1000.0) > 0.051:
            out.append(Alert(f"page-ppa-report-month:{ym}", SEV_WARN, f"PPA report total differs ({ym})",
                             f"/ppa-report/ shows {m.group(1)} MWh for {FM.month_name(ym)}, the daily table "
                             f"{table_total / 1000.0:,.1f} MWh."))
    return out


# ------------------------------------------------------------------ v410: the mails say what the data says
def mail_findings(now_mx: dt.datetime, perf: Optional[dict]) -> List[Alert]:
    """``perf``: the 19:00 mail's own record (scripts/daily_perf_mail.py mail_record), or None. Pure."""
    out: List[Alert] = []
    today = now_mx.date()
    if now_mx.time() >= PERF_MAIL_DUE_MX and (not perf or perf.get("date") != today.isoformat()):
        out.append(Alert("mail-perf-missing", SEV_WARN, "19:00 performance mail not sent today",
                         f"No record of today's daily PPA performance mail (last: {(perf or {}).get('date', 'none')})."))
    elif perf and perf.get("date") == today.isoformat() and perf.get("status") not in ("sent", "no-recipients"):
        out.append(Alert("mail-perf-missing", SEV_WARN, "19:00 performance mail not sent today",
                         f"The mail ran but did not go out: {perf.get('status')}."))
    if not perf or perf.get("date") not in (today.isoformat(), (today - dt.timedelta(days=1)).isoformat()):
        return out
    sent = dt.date.fromisoformat(perf["date"])
    last = (sent - dt.timedelta(days=1)).isoformat()
    w = perf.get("mtd") or {}
    bad = []
    if (w.get("from"), w.get("to")) != (last[:8] + "01", last):
        bad.append(f"month figure covered {w.get('from')} to {w.get('to')}, the last closed day was {last}")
    bad += list(perf.get("self_check") or [])
    if bad:
        out.append(Alert("mail-wrong:daily-perf", SEV_CRIT, "performance mail sent wrong month figures",
                         f"The {perf['date']} {perf.get('time', '')} mail: " + "; ".join(bad[:6])))
    elif FM.month_complete(last) and "Month to date" in str(w.get("title")):
        out.append(Alert("mail-month-label", SEV_WARN, "finished month called \"Month to date\" in the mail",
                         f"{FM.month_name(last[:7])} is complete but the {perf['date']} mail calls it \"Month to date\"."))
    return out


def run_all(now_mx: dt.datetime, facts: dict) -> List[Alert]:
    """Every check over one facts dict (scripts/portal_check.py builds it). Pure."""
    names = facts.get("names") or {}
    ym = previous_month(now_mx.date())
    out = data_findings(facts.get("fleet_last"), facts.get("plant_last") or {}, now_mx, names)
    out += page_findings(facts.get("ages_min") or {}, facts.get("texts") or {}, facts.get("fleet_last"))
    out += month_end_findings(now_mx, facts.get("ppa") or [], facts.get("closed") or {}, facts.get("register") or {},
                              facts.get("table") or {}, facts.get("invariants"), names)
    reg = facts.get("register") or {}
    tab = facts.get("table") or {}
    ppa = facts.get("ppa") or []
    reg_total = sum(reg[pk] for pk in ppa if reg.get(pk) is not None) if any(reg.get(pk) is not None for pk in ppa) else None
    tab_total = sum(tab[pk] for pk in ppa if tab.get(pk) is not None) if tab else None
    out += cross_page_findings(ym, reg_total, tab_total, facts.get("texts") or {})
    out += mail_findings(now_mx, facts.get("perf_mail"))
    return out


def visible_text(html_: str) -> str:
    """The text a reader sees (scripts, styles and tags dropped, whitespace collapsed). Pure."""
    h = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html_, flags=re.S)
    h = re.sub(r"<[^>]+>", " ", h)
    h = h.replace("&amp;", "&").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", h)


TEXT_PAGES: Tuple[str, ...] = tuple(sorted(set(MAIN_PAGES + NO_RUNNING_MONTH + ("/ppa-report/index.html",))))
"""The pages whose words are judged (the others only by age)."""


def keys_in_scope() -> Iterable[str]:
    """The CRITICAL keys of this module (monitor.in_scope pushes them)."""
    return ("daily-close-late", "portal-stale", "portal-check-stale")
