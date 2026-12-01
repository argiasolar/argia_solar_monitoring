"""v409 - probe the offer engine (dko06) from pio06, every 5 minutes.

argia-engine-probe.timer. GET the engine's /health and the offer site,
decide with argia.alerts.engine_probe (pure) and mail the administrator
through the same relay and the same admin list as the server-health mailer
(argia.alerts.emailer, subscriptions.admin_emails) - no new mail path.

State: one small JSON file (engine_probe.STATE_PATH). Running the job again
never repeats a mail; a mail that could not be sent is planned again on the
next run. ``--dry-run`` prints what it would send and writes nothing.

Exit code 0 also when the engine is down (that is a finding, not a job
failure); non-zero only when the probe itself cannot work.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import socket
import ssl
import sys
import urllib.error
import urllib.request

from argia.alerts import emailer, subscriptions
from argia.alerts import engine_probe as EP

LOG = logging.getLogger("argia.engine_probe")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):      # a 302 is an answer; do not wander to other hosts
        return None


def fetch(url: str, timeout: float = EP.TIMEOUT_S) -> EP.Answer:
    """One GET -> Answer. Every failure becomes an error CLASS (no message
    text: exception strings can carry addresses and URLs)."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "argia-engine-probe"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return EP.Answer(status=resp.status, body=resp.read(65536).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return EP.Answer(status=e.code)
    except Exception as e:  # noqa: BLE001 - any failure to get an answer is "down", classified below
        return EP.Answer(error=classify(e))


def classify(e: BaseException) -> str:
    """Exception -> 'timeout' | 'tls' | 'dns' | 'connection'. Pure."""
    for _ in range(5):                        # URLError wraps the real cause in .reason
        if isinstance(e, ssl.SSLError):
            return "tls"
        if isinstance(e, (socket.timeout, TimeoutError)):
            return "timeout"
        if isinstance(e, socket.gaierror):
            return "dns"
        inner = getattr(e, "reason", None)
        e = inner if isinstance(inner, BaseException) else e.__cause__
        if e is None:
            break
    return "connection"


def read_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return EP.parse_state(fh.read())
    except (OSError, UnicodeDecodeError):
        return EP.clean_state()


def write_state(path: str, state: dict) -> None:
    import json
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1)
    os.replace(tmp, path)


def main(argv=None, fetcher=fetch, now=None) -> int:
    ap = argparse.ArgumentParser(description="offer engine health probe")
    ap.add_argument("--dry-run", action="store_true", help="print what would be mailed; send nothing, write nothing")
    ap.add_argument("--engine-url", default=os.environ.get("ARGIA_ENGINE_HEALTH_URL", EP.ENGINE_HEALTH_URL))
    ap.add_argument("--offer-url", default=os.environ.get("ARGIA_OFFER_URL", EP.OFFER_URL))
    ap.add_argument("--state", default=os.environ.get("ARGIA_ENGINE_PROBE_STATE", EP.STATE_PATH))
    ap.add_argument("--threshold", type=int, default=EP.THRESHOLD, help="failed probes in a row before the first mail")
    ap.add_argument("--timeout", type=float, default=EP.TIMEOUT_S)
    ap.add_argument("--label", default="", help="marks every mail of this run, e.g. 'TEST - engine probe, ignore'")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    now = now or dt.datetime.now(dt.timezone.utc)

    results = EP.evaluate(fetcher(a.engine_url, a.timeout), fetcher(a.offer_url, a.timeout))
    old = read_state(a.state)
    new, mails = EP.step(old, results, now, threshold=max(1, a.threshold), label=a.label)
    LOG.info("engine=%s offer=%s checks=%s mails=%d (%s, %s)",
             results.get("engine-down") or "up", results.get("offer-down") or "up",
             ",".join(f"{k}:{v['status']}/{v['fails']}" for k, v in sorted(new["checks"].items())),
             len(mails), EP.safe_url(a.engine_url), EP.safe_url(a.offer_url))
    if a.dry_run:
        if not mails:
            LOG.info("[dry-run] would send nothing; state file not written")
        for m in mails:
            LOG.info("[dry-run] would send %s to the administrator(s):\nSubject: %s\n%s", m.kind, m.subject, m.body)
        return 0
    if mails:
        cfg = emailer.load_smtp()
        admins = sorted(subscriptions.admin_emails())      # v217: infrastructure goes to the administrator only
        for m in mails:
            ok = bool(cfg and admins) and emailer.send(
                emailer.build_email(m.subject, m.body, cfg["SMTP_USER"], admins), cfg)
            LOG.info("%s mail for %s %s to %d recipient(s)", m.kind, m.key, "SENT" if ok else "FAILED", len(admins))
            if not ok:
                EP.keep_old(new, old, m.key)               # not sent = not said: plan it again next run
    write_state(a.state, new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
