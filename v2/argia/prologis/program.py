"""v412 - the Prologis maintenance and completion program 2026-27, one file per site (Tomasz, 4 Dec 2026).

"please modify our Prologis portal according to these rules, make sure we have system that will support these
projects, let me know if there is anything missing, I would like to keep all details for these plant under one
click, where they can see status, documentation, reports etc, prepare something that could be a best market
standard"

The rules come from three documents (ARGIA's proposal to Prologis Rev1, the visit and survey plan for Q1 2027 and
the FM ticket sheet for the Priority 1 sites in Mexico City). They are data, kept server-only in the program file
(ARGIA_PL_PROGRAM, default /opt/argia/prologis/program.json): prices, FM tickets and the plan never go into the
public repository. This module holds the rules only:

* a site is in the maintenance program (cleaning, thermography, preventive maintenance), in the completion program
  (survey, quotation, Prologis approval, corrective work, close-out) or in both;
* the sequence per site: cleaning, thermography the next working day (with the completion survey the same day),
  then preventive maintenance;
* every visit has its report, due 10 working days after the last day of the visit; a survey has its quotation,
  due 3 working days (72 hours) after the survey;
* working days: Monday to Friday, without the Ley Federal del Trabajo holidays and without 24 and 31 December
  (the plan's "no work on 24, 25, 31 Dec, 1 Jan and 1 Feb");
* billing: one FM ticket per site, invoiced 100 % upfront for Priority 1, mid-December for Priority 2 (the date is
  in the program file per site);
* Prologis accepts each report and approves or declines each quotation in the portal; every change is audited.

Pure functions (``steps_for``, ``evaluate``, ``site_phase``, ``kpis``, working days) plus small SQL functions.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from argia.prologis.alarms import mx_holidays
from argia.prologis.lightops import Invalid, _audit, now_utc

DEFAULT_PATH = "/opt/argia/prologis/program.json"
REPORT_WORKDAYS = 10            # proposal Rev1: "within 10 working days"
QUOTE_WORKDAYS = 3              # plan: "quotation per site sent from the field within 48 to 72 hours"
NO_WORK_DAYS = ((12, 24), (12, 31))   # besides the LFT holidays (25 Dec, 1 Jan, first Monday of February)

SERVICES = ("cleaning", "thermography", "pm", "survey")
SERVICE_LBL = {"cleaning": ("Cleaning", "Limpieza"), "thermography": ("Thermography", "Termografía"),
               "pm": ("Preventive maintenance", "Mantenimiento preventivo"), "survey": ("Completion survey", "Levantamiento de terminación")}
SERVICE_CODE = {"cleaning": "L", "thermography": "T", "pm": "PM", "survey": "S"}

# key, English, Spanish, phase, kind
STEPS: List[Tuple[str, str, str, str, str]] = [
    ("ticket", "FM ticket", "Ticket FM", "billing", "admin"),
    ("invoice", "Invoice", "Factura", "billing", "admin"),
    ("cleaning", "Cleaning", "Limpieza", "field", "visit"),
    ("thermography", "Thermography", "Termografía", "field", "visit"),
    ("survey", "Completion survey", "Levantamiento", "field", "visit"),
    ("pm", "Preventive maintenance", "Mantenimiento preventivo", "field", "visit"),
    ("rep_cleaning", "Cleaning report", "Reporte de limpieza", "reports", "report"),
    ("rep_thermography", "Thermography report", "Reporte de termografía", "reports", "report"),
    ("rep_pm", "PM report", "Reporte de mantenimiento", "reports", "report"),
    ("quote", "Quotation", "Cotización", "completion", "quote"),
    ("approval", "Prologis approval", "Aprobación Prologis", "completion", "approval"),
    ("work", "Corrective work", "Trabajos correctivos", "completion", "work"),
    ("closeout", "Close-out", "Cierre", "completion", "admin"),
]
STEP = {k: (en, es, ph, kind) for k, en, es, ph, kind in STEPS}
REPORT_OF = {"rep_cleaning": "cleaning", "rep_thermography": "thermography", "rep_pm": "pm"}
REPORT_FOR = {v: k for k, v in REPORT_OF.items()}
DOC_FOLDER = {"rep_cleaning": "om_reports", "rep_thermography": "thermal", "rep_pm": "om_reports", "quote": "contract",
              "invoice": "contract", "ticket": "contract", "work": "om_reports", "closeout": "commissioning",
              "survey": "om_reports", "cleaning": "om_reports", "thermography": "thermal", "pm": "om_reports"}

PHASES = [("not_scheduled", "To schedule", "Por programar"), ("scheduled", "Scheduled", "Programado"),
          ("in_field", "In the field", "En campo"), ("reporting", "Reports due", "Reportes pendientes"),
          ("quote", "Quotation due", "Cotización pendiente"), ("approval", "Waiting for Prologis approval", "Espera aprobación de Prologis"),
          ("declined", "Quotation declined", "Cotización rechazada"), ("work", "Corrective work", "Trabajos correctivos"),
          ("closeout", "Close-out", "Cierre"), ("billing", "Billing", "Facturación"), ("complete", "Complete", "Completo")]
PHASE_LBL = {k: (en, es) for k, en, es in PHASES}
SEVERITIES = [("high", "High", "Alta"), ("medium", "Medium", "Media"), ("low", "Low", "Baja")]
FINDING_STATUSES = [("open", "Open", "Abierto"), ("scheduled", "Scheduled", "Programado"),
                    ("fixed", "Corrected", "Corregido"), ("closed", "Closed", "Cerrado")]
OWNERS = [("argia", "ARGIA", "ARGIA"), ("prologis", "Prologis", "Prologis"), ("tenant", "Tenant", "Inquilino")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS prog_sites (
  program TEXT NOT NULL, code TEXT NOT NULL, market TEXT NOT NULL DEFAULT '', team TEXT NOT NULL DEFAULT '',
  priority TEXT NOT NULL DEFAULT '', pl_stage TEXT NOT NULL DEFAULT '', energy_id TEXT NOT NULL DEFAULT '',
  in_pm INTEGER NOT NULL DEFAULT 0, in_completion INTEGER NOT NULL DEFAULT 0, services TEXT NOT NULL DEFAULT '',
  fm_ticket TEXT NOT NULL DEFAULT '', fm_status TEXT NOT NULL DEFAULT '', fm_name TEXT NOT NULL DEFAULT '',
  price_pm REAL, price_thermography REAL, price_cleaning REAL, invoice_due TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '', PRIMARY KEY (program, code));
CREATE TABLE IF NOT EXISTS prog_steps (
  program TEXT NOT NULL, code TEXT NOT NULL, step TEXT NOT NULL,
  planned_from TEXT NOT NULL DEFAULT '', planned_to TEXT NOT NULL DEFAULT '', done_date TEXT NOT NULL DEFAULT '',
  ref TEXT NOT NULL DEFAULT '', amount REAL, doc_id INTEGER, note TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL DEFAULT '', accepted_by TEXT NOT NULL DEFAULT '', accepted_utc TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '', updated_utc TEXT NOT NULL DEFAULT '', PRIMARY KEY (program, code, step));
CREATE TABLE IF NOT EXISTS prog_findings (
  id INTEGER PRIMARY KEY AUTOINCREMENT, program TEXT NOT NULL, code TEXT NOT NULL, source TEXT NOT NULL,
  area TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, severity TEXT NOT NULL, owner TEXT NOT NULL DEFAULT 'argia',
  due TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open', doc_id INTEGER,
  created_by TEXT NOT NULL, created_utc TEXT NOT NULL, closed_utc TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS prog_findings_site ON prog_findings (program, code);
CREATE TABLE IF NOT EXISTS prog_list_choice (
  program TEXT NOT NULL, code TEXT NOT NULL, choice TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  decided_by TEXT NOT NULL, decided_utc TEXT NOT NULL, PRIMARY KEY (program, code));
"""


def ensure(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)
    c.commit()


# ------------------------------------------------------------------ working days (pure)
def is_workday(d: dt.date) -> bool:
    return d.weekday() < 5 and d not in mx_holidays(d.year) and (d.month, d.day) not in NO_WORK_DAYS


def add_workdays(d: dt.date, n: int) -> dt.date:
    """The n-th working day after ``d`` (``d`` itself not counted)."""
    while n > 0:
        d += dt.timedelta(days=1)
        if is_workday(d):
            n -= 1
    return d


def workdays_between(a: dt.date, b: dt.date) -> int:
    """Working days after ``a`` up to and including ``b`` (0 when b <= a)."""
    n, d = 0, a
    while d < b:
        d += dt.timedelta(days=1)
        if is_workday(d):
            n += 1
    return n


def _d(s: str) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat((s or "").strip()[:10])
    except ValueError:
        return None


def parse_date(s: str, what: str = "date") -> str:
    """'' or a valid YYYY-MM-DD (else Invalid)."""
    s = (s or "").strip()
    if not s:
        return ""
    d = _d(s)
    if d is None or len(s) != 10:
        raise Invalid(f"{what} must be YYYY-MM-DD")
    return d.isoformat()


# ------------------------------------------------------------------ the rules (pure)
@dataclass
class SiteRow:
    code: str
    market: str = ""
    team: str = ""
    priority: str = ""
    pl_stage: str = ""
    energy_id: str = ""
    in_pm: bool = False
    in_completion: bool = False
    services: Tuple[str, ...] = ()
    fm_ticket: str = ""
    fm_status: str = ""
    fm_name: str = ""
    prices: Dict[str, float] = field(default_factory=dict)
    invoice_due: str = ""
    note: str = ""

    @property
    def price_total(self) -> float:
        return sum(v for v in self.prices.values() if v)


def steps_for(s: SiteRow) -> List[str]:
    """The steps that apply to a site, in order."""
    out = []
    for k, _en, _es, _ph, _kind in STEPS:
        if k in ("ticket", "invoice"):
            ok = s.in_pm
        elif k in ("cleaning", "thermography", "pm"):
            ok = k in s.services
        elif k in REPORT_OF:
            ok = REPORT_OF[k] in s.services
        elif k == "survey":
            ok = s.in_completion
        else:                                  # quote, approval, work, closeout
            ok = s.in_completion
        if ok:
            out.append(k)
    return out


@dataclass
class StepView:
    key: str
    planned_from: str = ""
    planned_to: str = ""
    done: str = ""
    due: Optional[dt.date] = None
    state: str = "open"                    # done | late | planned | open | waiting | declined
    ref: str = ""
    amount: Optional[float] = None
    doc_id: Optional[int] = None
    note: str = ""
    outcome: str = ""
    accepted_by: str = ""
    accepted_utc: str = ""
    late_days: int = 0                     # working days past due (late) or past due when done late


def _first_visit(rows: Dict[str, dict], keys: Sequence[str]) -> Optional[dt.date]:
    ds = [_d(rows.get(k, {}).get("planned_from", "")) for k in keys if k in ("cleaning", "thermography", "survey", "pm")]
    ds = [d for d in ds if d]
    return min(ds) if ds else None


def evaluate(s: SiteRow, rows: Dict[str, dict], today: dt.date, end: Optional[dt.date] = None) -> List[StepView]:
    """Each applicable step with its due date and state. ``rows``: prog_steps rows of the site by step key."""
    keys = steps_for(s)
    first = _first_visit(rows, keys)
    out: List[StepView] = []
    for k in keys:
        r = rows.get(k, {})
        v = StepView(k, r.get("planned_from", ""), r.get("planned_to", "") or r.get("planned_from", ""), r.get("done_date", ""),
                     ref=r.get("ref", ""), amount=r.get("amount"), doc_id=r.get("doc_id"), note=r.get("note", ""),
                     outcome=r.get("outcome", ""), accepted_by=r.get("accepted_by", ""), accepted_utc=r.get("accepted_utc", ""))
        kind = STEP[k][3]
        if kind == "visit":
            v.due = _d(v.planned_to)
        elif kind == "report":
            visit = rows.get(REPORT_OF[k], {})
            base = _d(visit.get("done_date", "")) or _d(visit.get("planned_to", "") or visit.get("planned_from", ""))
            v.due = add_workdays(base, REPORT_WORKDAYS) if base else None
        elif k == "quote":
            sv = rows.get("survey", {})
            base = _d(sv.get("done_date", "")) or _d(sv.get("planned_from", ""))
            v.due = add_workdays(base, QUOTE_WORKDAYS) if base else None
        elif k == "ticket":                      # no invoice without the FM ticket
            v.due = min(d for d in (first, _d(s.invoice_due)) if d) if (first or _d(s.invoice_due)) else None
        elif k == "invoice":
            v.due = _d(s.invoice_due) or first
        elif k == "work":
            v.due = _d(v.planned_to) or end
        elif k == "closeout":
            v.due = end
        # state
        if k == "approval":
            q = rows.get("quote", {})
            if v.outcome == "approved":
                v.state, v.done = "done", v.done or v.accepted_utc[:10]
            elif v.outcome == "declined":
                v.state = "declined"
            elif q.get("done_date"):
                v.state = "waiting"
                v.late_days = workdays_between(_d(q["done_date"]), today)
            else:
                v.state = "open"
        elif k == "ticket" and v.ref and not v.done:
            v.state = "done"                     # the FM ticket exists (its number is the evidence)
        elif v.done:
            v.state = "done"
            dd = _d(v.done)
            if v.due and dd and dd > v.due:
                v.late_days = workdays_between(v.due, dd)
        elif v.due and today > v.due:
            v.state, v.late_days = "late", workdays_between(v.due, today)
        elif v.planned_from or v.due:
            v.state = "planned"
        if k in ("work", "closeout") and v.state != "done" and rows.get("approval", {}).get("outcome") != "approved":
            v.state, v.late_days = "open", 0        # nothing to do before Prologis approves the quotation
        out.append(v)
    return out


def site_phase(s: SiteRow, views: Sequence[StepView], today: dt.date) -> str:
    """Where the site stands, one word (PHASES)."""
    by = {v.key: v for v in views}
    visits = [v for v in views if STEP[v.key][3] == "visit"]
    if any(v.state != "done" for v in visits):
        if all(not v.planned_from for v in visits if v.state != "done"):
            return "not_scheduled"
        started = any(v.state == "done" for v in visits) or any(_d(v.planned_from) and _d(v.planned_from) <= today for v in visits)
        return "in_field" if started else "scheduled"
    if any(v.state != "done" for v in views if STEP[v.key][3] == "report"):
        return "reporting"
    if s.in_completion:
        if by["quote"].state != "done":
            return "quote"
        if by["approval"].state == "declined":
            return "declined"
        if by["approval"].state != "done":
            return "approval"
        if by["work"].state != "done":
            return "work"
        if by["closeout"].state != "done":
            return "closeout"
    if any(v.state != "done" for v in views if STEP[v.key][2] == "billing"):
        return "billing"
    return "complete"


def next_action(views: Sequence[StepView]) -> Optional[StepView]:
    """What comes next: the most overdue step, else Prologis's pending decision, else the step not done with the
    earliest date (planned start or due date), else the first step not done."""
    todo = [v for v in views if v.state not in ("done",)]
    if not todo:
        return None
    late = [v for v in todo if v.state == "late"]
    if late:
        return max(late, key=lambda v: v.late_days)
    wait = [v for v in todo if v.state == "waiting"]
    if wait:
        return wait[0]
    dated = [(_d(v.planned_from) or v.due, i, v) for i, v in enumerate(todo) if (_d(v.planned_from) or v.due)]
    return min(dated)[2] if dated else todo[0]


def progress(views: Sequence[StepView]) -> float:
    return sum(1 for v in views if v.state == "done") / len(views) if views else 1.0


# ------------------------------------------------------------------ reading
def load_sites(c: sqlite3.Connection, program: str) -> List[SiteRow]:
    out = []
    for r in c.execute("SELECT * FROM prog_sites WHERE program=? ORDER BY market, code", (program,)):
        out.append(SiteRow(r["code"], r["market"], r["team"], r["priority"], r["pl_stage"], r["energy_id"],
                           bool(r["in_pm"]), bool(r["in_completion"]),
                           tuple(x for x in (r["services"] or "").split(",") if x), r["fm_ticket"], r["fm_status"],
                           r["fm_name"], {k: r["price_" + k] for k in ("pm", "thermography", "cleaning") if r["price_" + k]},
                           r["invoice_due"], r["note"]))
    return out


def site_row(c: sqlite3.Connection, program: str, code: str) -> Optional[SiteRow]:
    return next((s for s in load_sites(c, program) if s.code == code), None)


def step_rows(c: sqlite3.Connection, program: str, code: Optional[str] = None) -> Dict[str, Dict[str, dict]]:
    q = "SELECT * FROM prog_steps WHERE program=?" + (" AND code=?" if code else "")
    out: Dict[str, Dict[str, dict]] = {}
    for r in c.execute(q, (program, code) if code else (program,)):
        out.setdefault(r["code"], {})[r["step"]] = dict(r)
    return out


def findings(c: sqlite3.Connection, program: str, code: Optional[str] = None) -> List[sqlite3.Row]:
    q = "SELECT * FROM prog_findings WHERE program=?" + (" AND code=?" if code else "") + \
        " ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'scheduled' THEN 1 ELSE 2 END, " \
        "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, id"
    return c.execute(q, (program, code) if code else (program,)).fetchall()


def active(c: sqlite3.Connection, program: str) -> bool:
    try:
        return c.execute("SELECT 1 FROM prog_sites WHERE program=? LIMIT 1", (program,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


# ------------------------------------------------------------------ portfolio figures (pure)
@dataclass
class SiteView:
    site: SiteRow
    views: List[StepView]
    phase: str
    late: int
    progress: float
    open_findings: Dict[str, int]
    next: Optional[StepView]


def build(sites: Iterable[SiteRow], steps: Dict[str, Dict[str, dict]], fnd: Iterable, today: dt.date,
          end: Optional[dt.date] = None) -> List[SiteView]:
    by_site: Dict[str, Dict[str, int]] = {}
    for f in fnd:
        if f["status"] in ("open", "scheduled"):
            d = by_site.setdefault(f["code"], {})
            d[f["severity"]] = d.get(f["severity"], 0) + 1
    out = []
    for s in sites:
        vs = evaluate(s, steps.get(s.code, {}), today, end)
        out.append(SiteView(s, vs, site_phase(s, vs, today), sum(1 for v in vs if v.state == "late"), progress(vs),
                            by_site.get(s.code, {}), next_action(vs)))
    return out


def kpis(views: Sequence[SiteView]) -> dict:
    """The program's counters: visits done / planned per service, reports on time, late items, quotations and
    money (the money only for those allowed to see it - the caller decides)."""
    k: dict = {"sites": len(views), "pm_sites": sum(1 for v in views if v.site.in_pm),
               "completion_sites": sum(1 for v in views if v.site.in_completion), "complete": 0, "late": 0,
               "by_phase": {}, "service": {}, "reports_done": 0, "reports_on_time": 0, "reports_due": 0,
               "quotes_waiting": 0, "quotes_waiting_mxn": 0.0, "quotes_approved_mxn": 0.0,
               "findings_open": {"high": 0, "medium": 0, "low": 0},
               "contract_mxn": 0.0, "invoiced_mxn": 0.0, "by_market": {}}
    for sv in views:
        k["by_phase"][sv.phase] = k["by_phase"].get(sv.phase, 0) + 1
        k["complete"] += sv.phase == "complete"
        k["late"] += sv.late
        m = k["by_market"].setdefault(sv.site.market or "-", {"sites": 0, "complete": 0, "late": 0, "steps": 0, "done": 0})
        m["sites"] += 1
        m["complete"] += sv.phase == "complete"
        m["late"] += sv.late
        m["steps"] += len(sv.views)
        m["done"] += sum(1 for v in sv.views if v.state == "done")
        for sev, n in sv.open_findings.items():
            k["findings_open"][sev] = k["findings_open"].get(sev, 0) + n
        k["contract_mxn"] += sv.site.price_total
        for v in sv.views:
            kind = STEP[v.key][3]
            if kind == "visit":
                d = k["service"].setdefault(v.key, {"planned": 0, "done": 0})
                d["planned"] += 1
                d["done"] += v.state == "done"
            elif kind == "report":
                if v.state == "done":
                    k["reports_done"] += 1
                    k["reports_on_time"] += v.late_days == 0
                else:
                    k["reports_due"] += 1
            elif v.key == "approval" and v.state == "waiting":
                k["quotes_waiting"] += 1
                q = next((x for x in sv.views if x.key == "quote"), None)
                k["quotes_waiting_mxn"] += (q.amount or 0.0) if q else 0.0
            elif v.key == "approval" and v.state == "done":
                q = next((x for x in sv.views if x.key == "quote"), None)
                k["quotes_approved_mxn"] += (q.amount or 0.0) if q else 0.0
            elif v.key == "invoice" and v.state == "done":
                k["invoiced_mxn"] += v.amount or sv.site.price_total
    k["on_time_pct"] = (100.0 * k["reports_on_time"] / k["reports_done"]) if k["reports_done"] else None
    return k


# ------------------------------------------------------------------ changes (all audited)
def _get(c, program: str, code: str, step: str) -> dict:
    r = c.execute("SELECT * FROM prog_steps WHERE program=? AND code=? AND step=?", (program, code, step)).fetchone()
    return dict(r) if r else {}


def _put(c, program: str, code: str, step: str, by: str, **vals) -> None:
    cur = _get(c, program, code, step)
    if not cur:
        c.execute("INSERT INTO prog_steps (program, code, step) VALUES (?,?,?)", (program, code, step))
    sets = ", ".join(f"{k}=?" for k in vals) + ", updated_by=?, updated_utc=?"
    c.execute(f"UPDATE prog_steps SET {sets} WHERE program=? AND code=? AND step=?",
              (*vals.values(), by, now_utc(), program, code, step))


def _check(s: Optional[SiteRow], step: str) -> SiteRow:
    if s is None:
        raise Invalid("this site is not in the program")
    if step not in steps_for(s):
        raise Invalid("this step does not apply to the site")
    return s


def plan_step(c, program: str, s: Optional[SiteRow], step: str, d_from: str, d_to: str, by: str, ip: str = "") -> None:
    s = _check(s, step)
    if step not in ("cleaning", "thermography", "survey", "pm", "work"):
        raise Invalid("only visits and corrective work are planned")
    a, b = parse_date(d_from, "start"), parse_date(d_to, "end") or parse_date(d_from, "start")
    if a and b and b < a:
        raise Invalid("the end is before the start")
    old = _get(c, program, s.code, step)
    _put(c, program, s.code, step, by, planned_from=a, planned_to=b)
    _audit(c, by, ip, "program_plan", f"{s.code}/{step}", f"{a}..{b} was {old.get('planned_from', '')}..{old.get('planned_to', '')}")
    c.commit()


def record_step(c, program: str, s: Optional[SiteRow], step: str, done: str, by: str, ip: str = "", ref: str = "",
                amount=None, note: str = "", doc_id: Optional[int] = None, today: Optional[dt.date] = None) -> None:
    """Mark a step done (a visit made, a report or quotation delivered, an invoice issued...)."""
    s = _check(s, step)
    if step == "approval":
        raise Invalid("Prologis decides the approval")
    d = parse_date(done, "date")
    if not d:
        raise Invalid("the date is required")
    today = today or dt.date.today()
    if _d(d) > today + dt.timedelta(days=1):
        raise Invalid("the date is in the future")
    kind = STEP[step][3]
    if kind == "report" and not doc_id and not _get(c, program, s.code, step).get("doc_id"):
        raise Invalid("attach the report (PDF)")
    if step == "quote":
        if not doc_id and not _get(c, program, s.code, step).get("doc_id"):
            raise Invalid("attach the quotation (PDF)")
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            raise Invalid("the quotation amount is required") from None
        if amount <= 0:
            raise Invalid("the quotation amount is required")
    elif amount not in (None, ""):
        try:
            amount = float(amount)
        except ValueError:
            raise Invalid("the amount must be a number") from None
    else:
        amount = None
    if step in ("work", "closeout") and _get(c, program, s.code, "approval").get("outcome") != "approved":
        raise Invalid("Prologis has not approved the quotation")
    vals = dict(done_date=d, ref=(ref or "").strip()[:80], note=(note or "").strip()[:500])
    if amount is not None:
        vals["amount"] = round(amount, 2)
    if doc_id:
        vals["doc_id"] = doc_id
    if kind == "report" or step == "quote":
        vals["accepted_by"], vals["accepted_utc"] = "", ""          # a new revision is accepted again
    _put(c, program, s.code, step, by, **vals)
    if step == "quote":                                             # a new quotation waits for a new decision
        if _get(c, program, s.code, "approval"):
            _put(c, program, s.code, "approval", by, outcome="", accepted_by="", accepted_utc="", done_date="", note="")
    _audit(c, by, ip, "program_done", f"{s.code}/{step}", " ".join(x for x in (d, vals["ref"], f"{amount:.2f} MXN" if amount else "",
                                                                         f"doc={doc_id}" if doc_id else "") if x))
    c.commit()


def undo_step(c, program: str, s: Optional[SiteRow], step: str, by: str, ip: str = "") -> None:
    s = _check(s, step)
    old = _get(c, program, s.code, step)
    if not old.get("done_date"):
        raise Invalid("nothing to undo")
    if step == "quote" and _get(c, program, s.code, "approval").get("outcome"):
        raise Invalid("Prologis already decided on this quotation")
    _put(c, program, s.code, step, by, done_date="", accepted_by="", accepted_utc="")
    _audit(c, by, ip, "program_undo", f"{s.code}/{step}", f"was done {old['done_date']} {old.get('ref', '')}")
    c.commit()


def accept(c, program: str, s: Optional[SiteRow], step: str, by: str, ip: str = "") -> None:
    """Prologis accepts a delivered report (the cleaning report's 'firma de aceptación', in the portal)."""
    s = _check(s, step)
    if STEP[step][3] != "report":
        raise Invalid("only reports are accepted")
    r = _get(c, program, s.code, step)
    if not r.get("done_date"):
        raise Invalid("the report has not been delivered")
    if r.get("accepted_by"):
        raise Invalid("already accepted")
    _put(c, program, s.code, step, r.get("updated_by", by), accepted_by=by, accepted_utc=now_utc())
    _audit(c, by, ip, "program_accept", f"{s.code}/{step}", r.get("ref", ""))
    c.commit()


def decide(c, program: str, s: Optional[SiteRow], approve: bool, by: str, ip: str = "", note: str = "") -> None:
    """Prologis approves or declines the site's quotation."""
    s = _check(s, "approval")
    q = _get(c, program, s.code, "quote")
    if not q.get("done_date"):
        raise Invalid("there is no quotation to decide on")
    a = _get(c, program, s.code, "approval")
    if a.get("outcome"):
        raise Invalid("already decided")
    if not approve and not (note or "").strip():
        raise Invalid("say why the quotation is declined")
    today = now_utc()
    _put(c, program, s.code, "approval", by, outcome="approved" if approve else "declined", accepted_by=by,
         accepted_utc=today, done_date=today[:10] if approve else "", note=(note or "").strip()[:500])
    _audit(c, by, ip, "program_quote_" + ("approved" if approve else "declined"), s.code,
           f"{q.get('ref', '')} {q.get('amount') or 0:.2f} MXN {note or ''}".strip())
    c.commit()


def add_finding(c, program: str, s: Optional[SiteRow], source: str, area: str, text: str, severity: str, owner: str,
                due: str, by: str, ip: str = "", doc_id: Optional[int] = None) -> int:
    if s is None:
        raise Invalid("this site is not in the program")
    if source not in SERVICES:
        raise Invalid("unknown source")
    if severity not in [k for k, _, _ in SEVERITIES]:
        raise Invalid("unknown severity")
    if owner not in [k for k, _, _ in OWNERS]:
        raise Invalid("unknown owner")
    text = (text or "").strip()
    if len(text) < 3:
        raise Invalid("describe the finding")
    cur = c.execute("INSERT INTO prog_findings (program, code, source, area, text, severity, owner, due, doc_id, created_by, "
                    "created_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (program, s.code, source, (area or "").strip()[:120], text[:1000], severity, owner,
                     parse_date(due, "due date"), doc_id, by, now_utc()))
    _audit(c, by, ip, "finding_new", s.code, f"#{cur.lastrowid} {severity} {source}: {text[:200]}")
    c.commit()
    return int(cur.lastrowid)


def set_finding(c, program: str, fid: int, status: str, by: str, ip: str = "") -> str:
    if status not in [k for k, _, _ in FINDING_STATUSES]:
        raise Invalid("unknown status")
    f = c.execute("SELECT * FROM prog_findings WHERE id=? AND program=?", (fid, program)).fetchone()
    if not f:
        raise Invalid("no such finding")
    closed = now_utc() if status in ("fixed", "closed") else ""
    c.execute("UPDATE prog_findings SET status=?, closed_utc=? WHERE id=?", (status, closed, fid))
    _audit(c, by, ip, "finding_status", f["code"], f"#{fid} {f['status']} -> {status}")
    c.commit()
    return f["code"]


# ------------------------------------------------------------------ the program file (server-only) and its seed
def load_file(path: Optional[str] = None) -> Optional[dict]:
    p = path or os.environ.get("ARGIA_PL_PROGRAM", DEFAULT_PATH)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def validate(data: dict) -> List[str]:
    errs = []
    if not str(data.get("program", "")).strip():
        errs.append("program id missing")
    seen = set()
    for i, r in enumerate(data.get("sites", []), 1):
        code = str(r.get("code", "")).upper()
        where = code or f"site #{i}"
        if not code:
            errs.append(f"site #{i}: code missing")
        if code in seen:
            errs.append(f"{where}: twice")
        seen.add(code)
        sv = r.get("services", [])
        if any(x not in SERVICES for x in sv):
            errs.append(f"{where}: unknown service in {sv}")
        if not (r.get("in_pm") or r.get("in_completion")):
            errs.append(f"{where}: in neither program")
        if r.get("in_completion") and "survey" not in sv:
            errs.append(f"{where}: completion without a survey")
        for k, rng in (r.get("plan") or {}).items():
            if k not in ("cleaning", "thermography", "survey", "pm"):
                errs.append(f"{where}: plan for {k}")
                continue
            try:
                a, b = (rng + [rng[0]])[:2] if isinstance(rng, list) else (rng, rng)
                if parse_date(b) < parse_date(a):
                    errs.append(f"{where}: {k} ends before it starts")
            except (Invalid, IndexError, TypeError):
                errs.append(f"{where}: {k} dates must be YYYY-MM-DD")
        try:
            parse_date(r.get("invoice_due", ""))
        except Invalid:
            errs.append(f"{where}: invoice_due must be YYYY-MM-DD")
    return errs


def seed(c: sqlite3.Connection, data: dict, by: str = "seed") -> Dict[str, int]:
    """Load the program file: new sites are added; site facts (market, priority, FM ticket, prices) are refreshed;
    planned dates are refreshed only for steps not done yet; nothing recorded in the portal is ever overwritten."""
    errs = validate(data)
    if errs:
        raise ValueError("program file: " + "; ".join(errs))
    prog = data["program"]
    n = {"sites_new": 0, "sites_updated": 0, "plans": 0}
    for r in data["sites"]:
        code = r["code"].upper()
        pr = r.get("price") or {}
        vals = (r.get("market", ""), r.get("team", ""), r.get("priority", "") or "", r.get("pl_stage", "") or "",
                r.get("energy_id", "") or "", int(bool(r.get("in_pm"))), int(bool(r.get("in_completion"))),
                ",".join(x for x in SERVICES if x in r.get("services", [])), r.get("fm_ticket", "") or "",
                r.get("fm_status", "") or "", r.get("fm_name", "") or "", pr.get("pm"), pr.get("thermography"),
                pr.get("cleaning"), r.get("invoice_due", "") or "", r.get("note", "") or "")
        had = c.execute("SELECT 1 FROM prog_sites WHERE program=? AND code=?", (prog, code)).fetchone()
        if had:
            c.execute("UPDATE prog_sites SET market=?, team=?, priority=?, pl_stage=?, energy_id=?, in_pm=?, in_completion=?, "
                      "services=?, fm_ticket=?, fm_status=?, fm_name=?, price_pm=?, price_thermography=?, price_cleaning=?, "
                      "invoice_due=?, note=? WHERE program=? AND code=?", (*vals, prog, code))
            n["sites_updated"] += 1
        else:
            c.execute("INSERT INTO prog_sites (market, team, priority, pl_stage, energy_id, in_pm, in_completion, services, "
                      "fm_ticket, fm_status, fm_name, price_pm, price_thermography, price_cleaning, invoice_due, note, program, code) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*vals, prog, code))
            n["sites_new"] += 1
        for k, rng in (r.get("plan") or {}).items():
            a, b = (rng + [rng[0]])[:2] if isinstance(rng, list) else (rng, rng)
            cur = _get(c, prog, code, k)
            if cur.get("done_date") or (cur.get("planned_from"), cur.get("planned_to")) == (a, b):
                continue
            _put(c, prog, code, k, by, planned_from=a, planned_to=b)
            n["plans"] += 1
        if r.get("fm_ticket") and not _get(c, prog, code, "ticket").get("ref"):
            _put(c, prog, code, "ticket", by, ref=r["fm_ticket"], done_date=r.get("fm_created", "") or "")
    _audit(c, by, "", "program_seed", prog, json.dumps(n))
    c.commit()
    return n


# ------------------------------------------------------------------ export (pure)
def to_csv(views: Sequence[SiteView], names: Dict[str, str], money: bool) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    head = ["code", "site", "market", "team", "priority", "programs", "phase", "late_items", "progress_pct"]
    keys = [k for k, *_ in STEPS]
    for k in keys:
        head += [f"{k}_planned", f"{k}_done", f"{k}_due", f"{k}_state"]
    head += ["open_high", "open_medium", "open_low"]
    if money:
        head += ["fm_ticket", "price_total_mxn", "quote_mxn", "invoice_mxn"]
    w.writerow(head)
    for sv in views:
        s = sv.site
        by = {v.key: v for v in sv.views}
        row = [s.code, names.get(s.code, ""), s.market, s.team, s.priority,
               "+".join(x for x, on in (("PM", s.in_pm), ("completion", s.in_completion)) if on), sv.phase, sv.late,
               round(sv.progress * 100)]
        for k in keys:
            v = by.get(k)
            row += ([f"{v.planned_from}..{v.planned_to}" if v.planned_from else "", v.done,
                     v.due.isoformat() if v.due else "", v.state] if v else ["", "", "", "n/a"])
        row += [sv.open_findings.get("high", 0), sv.open_findings.get("medium", 0), sv.open_findings.get("low", 0)]
        if money:
            row += [s.fm_ticket, round(s.price_total, 2), (by["quote"].amount if "quote" in by else "") or "",
                    (by["invoice"].amount if "invoice" in by else "") or ""]
        w.writerow(row)
    return buf.getvalue()


def ics(views: Sequence[SiteView], names: Dict[str, str], stamp: str) -> str:
    """The planned visits as an iCalendar file (facility teams add it to Outlook or Google Calendar)."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ARGIA//Prologis program//EN", "CALSCALE:GREGORIAN"]
    for sv in views:
        for v in sv.views:
            if STEP[v.key][3] != "visit" or not v.planned_from:
                continue
            a = _d(v.planned_from)
            b = (_d(v.planned_to) or a) + dt.timedelta(days=1)
            what = SERVICE_LBL[v.key][0]
            lines += ["BEGIN:VEVENT", f"UID:{sv.site.code}-{v.key}@prologis.argia.com.mx", f"DTSTAMP:{stamp}",
                      f"DTSTART;VALUE=DATE:{a:%Y%m%d}", f"DTEND;VALUE=DATE:{b:%Y%m%d}",
                      f"SUMMARY:{what} - {names.get(sv.site.code, sv.site.code)} ({sv.site.code})"
                      + (" - done" if v.state == "done" else ""), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ------------------------------------------------------------------ new sites into the registry (server-only data)
def merge_sites(reg_data: dict, new_sites: Iterable[dict]) -> Tuple[dict, List[str]]:
    """Add the program's sites the registry does not have yet (completion-only sites); existing ones untouched."""
    have = {str(s.get("code", "")).upper() for s in reg_data.get("sites", [])}
    added = []
    out = dict(reg_data)
    out["sites"] = list(reg_data.get("sites", []))
    for r in new_sites:
        code = str(r.get("code", "")).upper()
        if code and code not in have:
            out["sites"].append(dict(r, code=code))
            have.add(code)
            added.append(code)
    return out, added


# ------------------------------------------------------------------ v413: the two Prologis lists (Tomasz, 4 Dec 2026)
# "1. plants that have been already handed over to [the O&M] team and are considered for O&M 2. plants that are
# still in EPC and are about to be commissioned, interconnected and handed over ... If there is a cross match,
# probably we should have them on both sides, and get the exact confirmation where they should stay (my guess under
# [O&M] ...) 3. if we know about the plants that are not part of any list, lets keep them as third list TBC".
# Who owns each list (names, sources) is in the server-only program file under "lists".
LISTS = [("om", "O&M - handed over", "O&M - entregados"),
         ("epc", "EPC - to commission and hand over", "EPC - por poner en marcha y entregar"),
         ("both", "On both lists - to confirm", "En ambas listas - por confirmar"),
         ("tbc", "On no list - TBC", "En ninguna lista - por confirmar")]
LIST_LBL = {k: (en, es) for k, en, es in LISTS}
CHOICES = ("om", "epc", "both")
PROPOSED = "om"            # Tomasz: if the O&M team knows the plant, it should have been handed over already


@dataclass(frozen=True)
class Placement:
    lists: Tuple[str, ...]          # the lists the site shows on: ("om",), ("epc",), ("om", "epc") or ("tbc",)
    pending: bool = False           # on both source lists and nobody has confirmed where it stays
    choice: str = ""                # the confirmed choice (om | epc | both), '' while pending
    decided_by: str = ""
    decided_utc: str = ""
    note: str = ""


def placement(s: Optional[SiteRow], choice: Optional[dict] = None) -> Placement:
    """Where a site stands: on the O&M list (handed over), the EPC list (still to commission and hand over), both
    (cross match: shown on both sides until someone confirms) or neither (TBC). Pure."""
    if s is None:
        return Placement(("tbc",))
    ch = (choice or {}).get("choice", "")
    meta = dict(decided_by=(choice or {}).get("decided_by", ""), decided_utc=(choice or {}).get("decided_utc", ""),
                note=(choice or {}).get("note", ""))
    if ch == "om":
        return Placement(("om",), False, ch, **meta)
    if ch == "epc":
        return Placement(("epc",), False, ch, **meta)
    if ch == "both":
        return Placement(("om", "epc"), False, ch, **meta)
    if s.in_pm and s.in_completion:
        return Placement(("om", "epc"), True)
    return Placement(("om",) if s.in_pm else ("epc",))


def list_choices(c: sqlite3.Connection, program: str) -> Dict[str, dict]:
    return {r["code"]: dict(r) for r in c.execute("SELECT * FROM prog_list_choice WHERE program=?", (program,))}


def confirm_list(c: sqlite3.Connection, program: str, s: Optional[SiteRow], choice: str, by: str, ip: str = "",
                 note: str = "") -> None:
    """Record where a site stays (om | epc | both), or clear the decision (''); audited."""
    if s is None:
        raise Invalid("this site is not in the program")
    if choice and choice not in CHOICES:
        raise Invalid("unknown list")
    old = c.execute("SELECT choice FROM prog_list_choice WHERE program=? AND code=?", (program, s.code)).fetchone()
    if not choice:
        c.execute("DELETE FROM prog_list_choice WHERE program=? AND code=?", (program, s.code))
    else:
        c.execute("INSERT INTO prog_list_choice (program, code, choice, note, decided_by, decided_utc) VALUES (?,?,?,?,?,?) "
                  "ON CONFLICT(program, code) DO UPDATE SET choice=excluded.choice, note=excluded.note, "
                  "decided_by=excluded.decided_by, decided_utc=excluded.decided_utc",
                  (program, s.code, choice, (note or "").strip()[:300], by, now_utc()))
    _audit(c, by, ip, "program_list", s.code, f"{old['choice'] if old else 'from the source lists'} -> {choice or 'from the source lists'}"
           + (f" ({note.strip()[:200]})" if (note or "").strip() else ""))
    c.commit()


def list_counts(places: Dict[str, Placement]) -> Dict[str, int]:
    n = {"om": 0, "epc": 0, "both": 0, "tbc": 0, "pending": 0}
    for p in places.values():
        for k in p.lists:
            n[k] += 1
        if p.lists == ("om", "epc"):
            n["both"] += 1
        n["pending"] += p.pending
    return n
