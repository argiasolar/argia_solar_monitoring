"""v409 - the offer engine probe (pio06 watches dko06).

HTTP is always faked here: no test touches the live engine. The job is run
through its real main() with a fake fetcher, a temp state file and a fake
mail relay, so the rules are tested where they are used.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import socket
import ssl
import sys
import urllib.error

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "scripts"))
import engine_probe as JOB                                  # noqa: E402
from argia.alerts import engine_probe as EP                 # noqa: E402
from argia.alerts import monitor as MON                     # noqa: E402

T0 = dt.datetime(2026, 12, 1, 18, 0, tzinfo=dt.timezone.utc)      # 12:00 in Mexico City
HEALTHY = {"ok": True, "release": "abc1234", "schema_version": 40,
           "cfe": {"healthy": True, "stale": False},
           "backup": {"configured": True, "age_h": 17.9, "stale": False},
           "pdf_renderer": {"status": "ok"}}
UP = EP.Answer(status=200, body=json.dumps(HEALTHY))
OFFER_UP = EP.Answer(status=302)
DOWN_CASES = {
    "timeout": EP.Answer(error="timeout"),
    "tls error": EP.Answer(error="tls"),
    "no answer": EP.Answer(error="connection"),
    "http 500": EP.Answer(status=500, body="oops"),
    "http 503 with ok json": EP.Answer(status=503, body=json.dumps(HEALTHY)),
    "ok false": EP.Answer(status=200, body=json.dumps({**HEALTHY, "ok": False})),
    "ok missing": EP.Answer(status=200, body="{}"),
    "ok is the string true": EP.Answer(status=200, body='{"ok": "true"}'),
    "garbage json": EP.Answer(status=200, body="<html>502 Bad Gateway</html>"),
    "json but not an object": EP.Answer(status=200, body="[1, 2]"),
    "http 404": EP.Answer(status=404, body="not found"),
}


class Rig:
    """The job with fake HTTP, a fake relay and a temp state file."""

    def __init__(self, tmp_path, monkeypatch):
        self.state = tmp_path / "state.json"
        self.sent = []                 # (subject, body, recipients)
        self.relay_ok = True
        self.engine, self.offer = UP, OFFER_UP
        monkeypatch.setattr(JOB.emailer, "load_smtp", lambda *a, **k: {"SMTP_USER": "service@example.invalid"})
        monkeypatch.setattr(JOB.subscriptions, "admin_emails", lambda *a, **k: frozenset({"admin@example.invalid"}))
        monkeypatch.setattr(JOB.emailer, "send", self._send)

    def _send(self, msg, cfg):
        if not self.relay_ok:
            return False
        self.sent.append((msg["Subject"], msg.get_content(), msg["To"]))
        return True

    def _fetch(self, url, timeout):
        return self.engine if "engine" in url else self.offer

    def run(self, minutes, *extra):
        rc = JOB.main(["--state", str(self.state), *extra], fetcher=self._fetch,
                      now=T0 + dt.timedelta(minutes=minutes))
        assert rc == 0
        return [s for s, _, _ in self.sent]

    def check(self, key="engine-down"):
        return json.loads(self.state.read_text(encoding="utf-8"))["checks"][key]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


# ------------------------------------------------------------ up / debounce
def test_up_sends_nothing_and_the_state_says_up(rig):
    assert rig.run(0) == []
    assert rig.check()["status"] == "up" and rig.check("offer-down")["status"] == "up"
    assert rig.check("engine-pdf")["status"] == "up" and rig.check("engine-backup")["status"] == "up"


def test_one_or_two_failures_send_nothing(rig):
    rig.engine = DOWN_CASES["timeout"]
    assert rig.run(0) == [] and rig.run(5) == []
    assert rig.check()["fails"] == 2 and rig.check()["alerted"] is False


def test_third_failure_sends_exactly_one_critical(rig):
    rig.engine = DOWN_CASES["timeout"]
    rig.run(0), rig.run(5)
    subjects = rig.run(10)
    assert len(subjects) == 1 and "CRITICAL" in subjects[0] and "engine" in subjects[0]
    assert rig.check()["status"] == "down" and rig.check()["alerted"] is True


def test_a_blip_that_recovers_before_the_threshold_is_silent_and_resets_the_count(rig):
    rig.engine = DOWN_CASES["timeout"]
    rig.run(0), rig.run(5)
    rig.engine = UP
    assert rig.run(10) == [] and rig.check()["fails"] == 0
    rig.engine = DOWN_CASES["timeout"]
    assert rig.run(15) == [] and rig.run(20) == []          # the count starts again from zero


def test_still_down_no_duplicate_before_six_hours_then_one_reminder(rig):
    rig.engine = DOWN_CASES["http 500"]
    for m in (0, 5, 10):
        rig.run(m)
    assert len(rig.sent) == 1
    for m in range(15, 10 + 360, 5):                        # every probe up to 5 h 55 min after the mail
        rig.run(m)
    assert len(rig.sent) == 1, "a mail was repeated before the reminder interval"
    subjects = rig.run(10 + 360)                            # exactly 6 h after the first mail
    assert len(subjects) == 2 and "still down" in subjects[1]
    rig.run(10 + 365)
    assert len(rig.sent) == 2                               # and the reminder is not repeated either


def test_recovery_sends_exactly_one_recovered_and_resets_the_state(rig):
    rig.engine = DOWN_CASES["timeout"]
    for m in (0, 5, 10):
        rig.run(m)
    rig.engine = UP
    subjects = rig.run(15)
    assert len(subjects) == 2 and "RECOVERED" in subjects[1]
    assert rig.check() == {"status": "up", "fails": 0, "first_fail_utc": None, "alerted": False,
                           "last_mail_utc": None, "last_error": ""}
    assert rig.run(20) == subjects                          # up again: nothing more
    rig.engine = DOWN_CASES["timeout"]                      # a NEW incident needs three failures again
    assert len(rig.run(25)) == 2 and len(rig.run(30)) == 2 and len(rig.run(35)) == 3


@pytest.mark.parametrize("case", sorted(DOWN_CASES))
def test_every_kind_of_failure_counts_as_down(rig, case):
    rig.engine = DOWN_CASES[case]
    for m in (0, 5, 10):
        rig.run(m)
    assert len(rig.sent) == 1 and "CRITICAL" in rig.sent[0][0], case


def test_offer_site_any_answer_below_500_is_up_and_500_or_silence_is_down():
    for st in (200, 301, 302, 401, 403, 404, 499):
        assert EP.offer_result(EP.Answer(status=st)) is None, st
    for ans in (EP.Answer(status=500), EP.Answer(status=502), EP.Answer(error="timeout"), EP.Answer()):
        assert EP.offer_result(ans) is not None, ans


def test_offer_site_down_is_its_own_incident(rig):
    rig.offer = EP.Answer(status=502)
    for m in (0, 5, 10):
        rig.run(m)
    assert len(rig.sent) == 1 and "offer site" in rig.sent[0][0] and "http-502" in rig.sent[0][1]
    assert rig.check()["status"] == "up"


# ------------------------------------------------------------ warnings
def test_pdf_renderer_not_ok_warns_once_and_never_again(rig):
    rig.engine = EP.Answer(status=200, body=json.dumps({**HEALTHY, "pdf_renderer": {"status": "failed"}}))
    for m in range(0, 12 * 60, 5):                          # twelve hours of it
        rig.run(m)
    assert len(rig.sent) == 1
    subject, body, _ = rig.sent[0]
    assert "WARNING" in subject and "CRITICAL" not in subject and "PDF" in subject and "pdf_renderer status failed" in body
    rig.engine = UP
    assert len(rig.run(12 * 60)) == 1                       # a warning clears quietly


def test_stale_backup_warns_and_cfe_never_alerts(rig):
    doc = {**HEALTHY, "backup": {"configured": True, "stale": True},
           "cfe": {"healthy": False, "stale": True, "data_stale": True}}
    rig.engine = EP.Answer(status=200, body=json.dumps(doc))
    for m in (0, 5, 10):
        rig.run(m)
    assert len(rig.sent) == 1 and "WARNING" in rig.sent[0][0] and "backup" in rig.sent[0][0]
    assert all("cfe" not in s.lower() and "cfe" not in b.lower() for s, b, _ in rig.sent)


def test_warnings_keep_their_state_while_the_engine_is_down(rig):
    """The PDF renderer cannot be judged without a health document: its count neither grows nor resets."""
    rig.engine = EP.Answer(status=200, body=json.dumps({**HEALTHY, "pdf_renderer": {"status": "failed"}}))
    rig.run(0), rig.run(5)
    rig.engine = DOWN_CASES["timeout"]
    rig.run(10)
    assert rig.check("engine-pdf")["fails"] == 2 and "WARNING" not in " ".join(s for s, _, _ in rig.sent)


# ------------------------------------------------------------ state file, idempotency
@pytest.mark.parametrize("content", [None, "", "not json", "[]", '{"checks": 5}', '{"version": 1}',
                                     '{"checks": {"engine-down": {"fails": "x"}}}',
                                     '{"checks": {"engine-down": {"fails": 2, "last_mail_utc": "yesterday"}}}'])
def test_missing_or_corrupt_state_file_starts_clean_without_crashing(rig, content):
    if content is not None:
        rig.state.write_text(content, encoding="utf-8")
    rig.engine = DOWN_CASES["timeout"]
    assert rig.run(0) == [] and rig.check()["fails"] == 1


def test_binary_garbage_in_the_state_file_starts_clean(rig):
    rig.state.write_bytes(b"\xff\xfe\x00\x81")
    assert rig.run(0) == [] and rig.check()["status"] == "up"


def test_same_state_same_answer_never_adds_a_mail(rig):
    """Idempotency: once the incident is mailed, running again and again says nothing new."""
    rig.engine = DOWN_CASES["timeout"]
    for m in (0, 5, 10):
        rig.run(m)
    for _ in range(20):
        rig.run(10)                                         # the same minute, twenty times
    assert len(rig.sent) == 1


def test_step_is_pure_it_does_not_change_the_state_it_was_given():
    old = EP.clean_state()
    frozen = json.dumps(old, sort_keys=True)
    EP.step(old, {"engine-down": "timeout", "offer-down": None}, T0)
    assert json.dumps(old, sort_keys=True) == frozen


def test_a_mail_the_relay_refused_is_sent_on_the_next_run_not_lost(rig):
    rig.engine = DOWN_CASES["timeout"]
    rig.run(0), rig.run(5)
    rig.relay_ok = False
    assert rig.run(10) == [] and rig.check()["alerted"] is False
    rig.relay_ok = True
    assert len(rig.run(15)) == 1 and "CRITICAL" in rig.sent[0][0]
    rig.engine, rig.relay_ok = UP, False                    # and the same for the recovery mail
    assert len(rig.run(20)) == 1 and rig.check()["alerted"] is True
    rig.relay_ok = True
    assert len(rig.run(25)) == 2 and "RECOVERED" in rig.sent[1][0]


def test_dry_run_sends_nothing_writes_nothing_and_prints_the_mail(rig, caplog):
    rig.engine = DOWN_CASES["timeout"]
    rig.run(0), rig.run(5)
    before = rig.state.read_text(encoding="utf-8")
    with caplog.at_level("INFO"):
        assert rig.run(10, "--dry-run") == []
    assert rig.state.read_text(encoding="utf-8") == before
    assert "[dry-run] would send CRITICAL" in caplog.text and "Where to look" in caplog.text
    caplog.clear()
    rig.engine = UP
    with caplog.at_level("INFO"):
        rig.run(10, "--dry-run")
    assert "[dry-run] would send nothing" in caplog.text


def test_threshold_and_label_flags_for_the_end_to_end_proof(rig):
    rig.engine = DOWN_CASES["tls error"]
    subjects = rig.run(0, "--threshold", "1", "--label", "TEST - engine probe, ignore")
    assert len(subjects) == 1 and "TEST - engine probe, ignore" in subjects[0]
    assert rig.sent[0][1].startswith("TEST - engine probe, ignore")


# ------------------------------------------------------------ the words in the mail
def test_the_critical_mail_says_what_since_when_why_and_where(rig):
    rig.engine = DOWN_CASES["timeout"]
    for m in (0, 5, 10):
        rig.run(m)
    subject, body, to = rig.sent[0]
    assert to == "admin@example.invalid"
    assert "offer engine" in subject and "DOWN" in subject
    assert "2026-12-01 12:00 Mexico City (2026-12-01 18:00 UTC)" in body        # since = the FIRST failed probe
    assert "Last error: timeout" in body and "3 failed probe(s)" in body
    assert "engine server dko06, service argia-v3" in body


def test_the_recovered_mail_says_from_when_until_when(rig):
    rig.engine = DOWN_CASES["timeout"]
    for m in (0, 5, 10):
        rig.run(m)
    rig.engine = UP
    rig.run(40)
    body = rig.sent[1][1]
    assert "2026-12-01 12:00 Mexico City" in body and "2026-12-01 12:40 Mexico City" in body and "about 40 min" in body


def test_no_query_string_token_or_exception_text_reaches_a_mail_or_the_log(rig, caplog):
    secret = "https://engine.argia.com.mx/health?token=SECRET123"
    assert EP.safe_url(secret) == "https://engine.argia.com.mx/health"
    assert EP.safe_url("https://user:pw@engine.argia.com.mx:9/health?x=1") == "https://engine.argia.com.mx:9/health"
    rig.engine = DOWN_CASES["timeout"]
    with caplog.at_level("INFO"):
        rig.run(0, "--threshold", "1", "--engine-url", secret)
    assert rig.sent and "SECRET123" not in caplog.text
    assert all("SECRET123" not in s + b and "?" not in b for s, b, _ in rig.sent)


def test_exceptions_become_error_classes():
    assert JOB.classify(urllib.error.URLError(ssl.SSLCertVerificationError("bad cert"))) == "tls"
    assert JOB.classify(urllib.error.URLError(socket.timeout("timed out"))) == "timeout"
    assert JOB.classify(TimeoutError()) == "timeout"
    assert JOB.classify(urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))) == "dns"
    assert JOB.classify(urllib.error.URLError(ConnectionRefusedError(111, "refused"))) == "connection"
    assert JOB.classify(urllib.error.URLError("some text")) == "connection"


def test_fetch_turns_a_dead_port_into_an_error_class_without_raising():
    ans = JOB.fetch("http://127.0.0.1:9/health", timeout=3)            # this machine, nothing listens: no internet
    assert ans.status is None and ans.error in ("connection", "timeout")


# ------------------------------------------------------------ wiring
def test_defaults_are_the_agreed_numbers():
    assert (EP.THRESHOLD, EP.INTERVAL_MIN, EP.TIMEOUT_S, EP.REMINDER_HOURS) == (3, 5, 15, 6.0)
    assert EP.ENGINE_HEALTH_URL == "https://engine.argia.com.mx/health" and EP.OFFER_URL == "https://offer.argia.com.mx/"


def test_the_timer_runs_every_five_minutes_and_a_dead_probe_is_watched():
    timer = (V2 / "server" / "bundle" / "argia-engine-probe.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:01/5:00" in timer
    unit = (V2 / "server" / "bundle" / "argia-engine-probe.service").read_text(encoding="utf-8")
    assert "run_job.sh engine-probe engine_probe.py" in unit
    assert "argia-engine-probe" in MON.MONITORING_UNITS and MON.in_scope("unit-failed:argia-engine-probe.service")


def test_the_job_uses_the_existing_relay_and_admin_list_no_new_mail_path():
    src = (V2 / "scripts" / "engine_probe.py").read_text(encoding="utf-8")
    assert "emailer.send(" in src and "subscriptions.admin_emails()" in src
    assert "smtplib" not in src and "@" not in src.replace("@dataclass", "")
