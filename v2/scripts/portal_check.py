"""The portal and month-end watch (v408, pio06 only; every 30 min, before the health job).

    portal_check.py              # write /root/argia_logs/portal_check_latest.json, print the findings
    portal_check.py --print      # only print

Reads the facts (PostgreSQL, the published portal pages, the month's invoice report, the 19:00 mail's record) and judges them with
argia.alerts.portal_check. Never changes anything. Exit 0 with findings (the health job turns them into
alerts: CRITICAL ones are pushed to the phone by the office Pi); exit 1 only when it could not run.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from argia.alerts import portal_check as PC          # noqa: E402
from argia.core.time_utils import MX_TZ               # noqa: E402
from argia.store.pgq import psql_rows                 # noqa: E402

WWW = os.environ.get("ARGIA_PORTAL_ROOT", "/www/hosting/portal.argia.com.mx/www")
OUT = os.environ.get("ARGIA_PORTAL_CHECK_JSON", "/root/argia_logs/portal_check_latest.json")
PERF_MAIL = os.environ.get("ARGIA_PERF_MAIL_RECORD", "/root/argia_logs/daily_perf_mail_last.json")   # v410


def _f(x):
    try:
        return float(x) if x not in ("", None) else None
    except ValueError:
        return None


def facts(now_mx: dt.datetime) -> dict:
    ym = PC.previous_month(now_mx.date())
    first = f"{ym}-01"
    today = now_mx.date().isoformat()
    plants = psql_rows("SELECT plant_key, coalesce(customer, plant_key), portfolio FROM plant WHERE active;")
    names = {r[0]: r[1] for r in plants}
    ppa = sorted(r[0] for r in plants if len(r) > 2 and r[2] == "PPA")
    last = {r[0]: (r[1] or None) for r in psql_rows(
        "SELECT p.plant_key, max(d.prod_date)::text FROM plant p LEFT JOIN daily_production d"
        f" ON d.plant_key = p.plant_key AND d.prod_date <= DATE '{today}' WHERE p.active GROUP BY 1;")}
    fleet = max((d for d in last.values() if d), default=None)
    closed = {r[0]: r[1] == "t" for r in psql_rows(
        "SELECT plant_key, (closed_at IS NOT NULL) FROM reconciliation_monthly"
        f" WHERE ref_month = DATE '{first}';")}
    register = {r[0]: _f(r[1]) for r in psql_rows(
        f"SELECT plant_key, produced_kwh FROM invoicing WHERE ref_month = DATE '{first}';")}
    table = {r[0]: _f(r[1]) for r in psql_rows(
        "SELECT plant_key, sum(energy_kwh) FROM daily_production"
        f" WHERE prod_date >= DATE '{first}' AND prod_date < DATE '{first}' + interval '1 month' GROUP BY 1;")}
    inv_path = os.path.join(WWW, "invoices", ym, f"invariants_{ym.replace('-', '')}.json")
    try:
        with open(inv_path, encoding="utf-8") as f:
            invariants = json.load(f)
    except (OSError, ValueError):
        invariants = None
    now_s = time.time()
    ages = {}
    for root, _dirs, files in os.walk(WWW):
        for fn in files:
            if fn.endswith(".html"):
                p = os.path.join(root, fn)
                try:
                    ages["/" + os.path.relpath(p, WWW).replace(os.sep, "/")] = (now_s - os.path.getmtime(p)) / 60.0
                except OSError:
                    pass
    texts = {}
    for rel in PC.TEXT_PAGES:
        try:
            with open(WWW + rel, encoding="utf-8", errors="replace") as f:
                texts[rel] = PC.visible_text(f.read())
        except OSError:
            pass
    try:
        with open(PERF_MAIL, encoding="utf-8") as f:
            perf_mail = json.load(f)
    except (OSError, ValueError):
        perf_mail = None
    return {"perf_mail": perf_mail, "names": names, "ppa": ppa, "fleet_last": fleet, "plant_last": last, "closed": closed,
            "register": register, "table": table, "invariants": invariants, "ages_min": ages, "texts": texts}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="portal and month-end watch")
    ap.add_argument("--print", action="store_true", help="print only, do not write the report")
    a = ap.parse_args(argv)
    now_mx = dt.datetime.now(MX_TZ)
    try:
        fx = facts(now_mx)
    except Exception as e:  # noqa: BLE001 - a run that cannot read must fail loudly (unit failed = CRITICAL)
        print(f"portal_check: could not read the facts: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    found = PC.run_all(now_mx, fx)
    rep = {"generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "now_mx": now_mx.strftime("%Y-%m-%d %H:%M"), "fleet_last": fx["fleet_last"],
           "pages": len(fx["ages_min"]), "month": PC.previous_month(now_mx.date()),
           "findings": [{"key": x.key, "severity": x.severity, "title": x.title, "detail": x.detail} for x in found]}
    print(f"{rep['now_mx']} MX: data through {rep['fleet_last']}, {rep['pages']} pages, "
          f"{len(found)} finding(s)")
    for x in found:
        print(f"  [{x.severity}] {x.key}: {x.title} - {x.detail[:300]}")
    if not a.print:
        tmp = OUT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, ensure_ascii=False)
        os.replace(tmp, OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
