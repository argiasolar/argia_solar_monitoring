"""v409 - is the offer engine (another server, dko06) alive? Pure logic.

scripts/engine_probe.py asks two questions every 5 minutes from pio06:
does ``/health`` of the engine say ``ok: true``, and does the offer site
answer at all. This module turns the two answers into check results
(``evaluate``) and decides, from a small state file, which mail is due
(``step``): one CRITICAL after THRESHOLD failed probes in a row, a reminder
at most every REMINDER_HOURS while it stays down, one RECOVERED when it is
back. A WARNING (PDF renderer, engine backup) is mailed once, never repeated.

No network, no clock, no files here - the script passes them in, so every
rule is unit-tested (tests/unit/test_v409_engine_probe.py).
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from argia.core.time_utils import MX_TZ

ENGINE_HEALTH_URL = "https://engine.argia.com.mx/health"
OFFER_URL = "https://offer.argia.com.mx/"
INTERVAL_MIN = 5                 # the timer (argia-engine-probe.timer)
TIMEOUT_S = 15
THRESHOLD = 3                    # failed probes in a row before the first mail (~15 min)
REMINDER_HOURS = 6.0
STATE_PATH = "/root/argia_logs/engine_probe_state.json"

SEV_CRIT = "CRITICAL"
SEV_WARN = "WARNING"

# key -> (severity, what it is in plain words, where to look)
CHECKS: Dict[str, Tuple[str, str, str]] = {
    "engine-down": (SEV_CRIT, "The offer engine (engine.argia.com.mx) is DOWN",
                    "engine server dko06, service argia-v3 (systemctl status argia-v3; journalctl -u argia-v3)"),
    "offer-down": (SEV_CRIT, "The offer site (offer.argia.com.mx) does not answer",
                   "the web server behind offer.argia.com.mx (client offer links)"),
    "engine-pdf": (SEV_WARN, "The engine's PDF renderer is not ok",
                   "engine server dko06, service argia-v3 - offers may not render to PDF"),
    "engine-backup": (SEV_WARN, "The engine's backup is flagged stale",
                      "engine server dko06 - the nightly backup of the engine database"),
}


@dataclass(frozen=True)
class Answer:
    """What one HTTP GET gave: a status and body, or an error class."""
    status: Optional[int] = None
    body: str = ""
    error: str = ""              # "timeout" | "tls" | "dns" | "connection" | ""


@dataclass(frozen=True)
class Mail:
    key: str
    kind: str                    # CRITICAL | REMINDER | RECOVERED | WARNING
    subject: str
    body: str


def safe_url(url: str) -> str:
    """scheme://host/path only - never a query string or credentials in a mail or a log."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname or ''}{':' + str(p.port) if p.port else ''}{p.path}"


# ------------------------------------------------------------ what is down
def engine_result(ans: Answer) -> Tuple[Optional[str], Optional[dict]]:
    """(error class or None when up, the health document when readable)."""
    if ans.error:
        return ans.error, None
    if ans.status is None or ans.status >= 500:
        return f"http-{ans.status}", None
    try:
        doc = json.loads(ans.body)
    except ValueError:
        return "bad-json", None
    if not isinstance(doc, dict):
        return "bad-json", None
    if doc.get("ok") is not True:
        return ("ok-false" if ans.status == 200 else f"http-{ans.status}"), None
    return None, doc


def offer_result(ans: Answer) -> Optional[str]:
    """Any HTTP answer below 500 counts as up (a redirect to the login is alive)."""
    if ans.error:
        return ans.error
    if ans.status is None or ans.status >= 500:
        return f"http-{ans.status}"
    return None


def evaluate(engine: Answer, offer: Answer) -> Dict[str, Optional[str]]:
    """{check key: error class, or None when fine}. A key that cannot be
    judged is LEFT OUT (the PDF renderer and the backup are unknown while
    the engine itself is down - their state must not move). ``cfe`` in the
    health document is not read: that feed is this system's own job and
    has its own alerts."""
    err, doc = engine_result(engine)
    out: Dict[str, Optional[str]] = {"engine-down": err, "offer-down": offer_result(offer)}
    if doc is not None:
        pdf = doc.get("pdf_renderer")
        if isinstance(pdf, dict):
            st = str(pdf.get("status", "missing"))[:40]
            out["engine-pdf"] = None if st == "ok" else f"pdf_renderer status {st}"
        backup = doc.get("backup")
        if isinstance(backup, dict) and backup.get("configured") is not False:
            out["engine-backup"] = "backup stale" if backup.get("stale") is True else None
    return out


# ------------------------------------------------------------ state
def clean_state() -> dict:
    return {"version": 1, "checks": {}}


def parse_state(text: Optional[str]) -> dict:
    """The state file's content -> state. Missing, empty, corrupt or of an
    unknown shape -> a clean start (never a crash: a broken state file
    must not blind the probe)."""
    try:
        st = json.loads(text or "")
        checks = st["checks"]
        if not isinstance(checks, dict):
            raise ValueError
        good = {}
        for k, c in checks.items():
            if k in CHECKS and isinstance(c, dict) and isinstance(c.get("fails"), int):
                for f in ("first_fail_utc", "last_mail_utc"):
                    if c.get(f):
                        _ts(c[f])
                good[k] = c
        return {"version": 1, "checks": good}
    except (ValueError, KeyError, TypeError):
        return clean_state()


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def _up() -> dict:
    return {"status": "up", "fails": 0, "first_fail_utc": None, "alerted": False,
            "last_mail_utc": None, "last_error": ""}


# ------------------------------------------------------------ what to mail
def step(state: dict, results: Dict[str, Optional[str]], now: dt.datetime,
         threshold: int = THRESHOLD, reminder_hours: float = REMINDER_HOURS,
         label: str = "") -> Tuple[dict, List[Mail]]:
    """(the new state, the mails due now). Pure; ``state`` is not modified."""
    new = {"version": 1, "checks": {k: dict(v) for k, v in state.get("checks", {}).items()},
           "last_run_utc": _iso(now)}
    mails: List[Mail] = []
    for key in CHECKS:
        if key not in results:
            continue                                    # cannot be judged this time
        sev = CHECKS[key][0]
        old = new["checks"].get(key) or _up()
        err = results[key]
        if err is None:
            if old.get("alerted") and sev == SEV_CRIT:
                mails.append(_mail(key, "RECOVERED", old, now, label))
            new["checks"][key] = _up()
            continue
        c = dict(old)
        c["fails"] = int(old.get("fails", 0)) + 1
        c["first_fail_utc"] = old.get("first_fail_utc") or _iso(now)
        c["last_error"] = err
        c["status"] = "down" if c["fails"] >= threshold else "failing"
        if c["fails"] >= threshold:
            if not old.get("alerted"):
                c["alerted"], c["last_mail_utc"] = True, _iso(now)
                mails.append(_mail(key, sev, c, now, label))
            elif sev == SEV_CRIT and (now - _ts(old["last_mail_utc"])).total_seconds() >= reminder_hours * 3600.0:
                c["last_mail_utc"] = _iso(now)
                mails.append(_mail(key, "REMINDER", c, now, label))
        new["checks"][key] = c
    return new, mails


def keep_old(new: dict, old: dict, key: str) -> None:
    """A mail could not be sent: put this check back as it was, so the
    next run plans the same mail again instead of believing it went out."""
    if key in old.get("checks", {}):
        new["checks"][key] = dict(old["checks"][key])
    else:
        new["checks"].pop(key, None)


def _both(t: dt.datetime) -> str:
    return f"{t.astimezone(MX_TZ).strftime('%Y-%m-%d %H:%M')} Mexico City ({t.astimezone(dt.timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC)"


def _mail(key: str, kind: str, c: dict, now: dt.datetime, label: str = "") -> Mail:
    sev, what, where = CHECKS[key]
    since = _ts(c["first_fail_utc"]) if c.get("first_fail_utc") else now
    mins = max(0, int((now - since).total_seconds() // 60))
    tag = f"{label} " if label else ""
    if kind == "RECOVERED":
        head = what.replace(" is DOWN", "").replace(" does not answer", "")
        subject = f"[ARGIA] {tag}RECOVERED: {head} is back"
        lines = [f"RECOVERED: {head} answers again.", "",
                 f"It was down from {_both(since)}",
                 f"until {_both(now)} - about {mins} min.",
                 f"Last error seen: {c.get('last_error') or 'unknown'}"]
    else:
        word = {"REMINDER": "CRITICAL (still down)"}.get(kind, sev)
        subject = f"[ARGIA] {tag}{word}: {what}"
        lines = [f"{word}: {what}.", "",
                 f"Since: {_both(since)} - {mins} min, {c['fails']} failed probe(s) in a row.",
                 f"Last error: {c.get('last_error') or 'unknown'}",
                 f"Where to look: {where}."]
        if sev == SEV_CRIT:
            lines.append(f"Next mail: when it is back, or a reminder in {REMINDER_HOURS:.0f} h if it is still down.")
        else:
            lines.append("This warning is mailed once; it is not repeated.")
    if label:
        lines = [label, ""] + lines
    lines += ["", f"Probed from pio06 every {INTERVAL_MIN} min (argia-engine-probe)."]
    return Mail(key, kind, subject, "\n".join(lines))
