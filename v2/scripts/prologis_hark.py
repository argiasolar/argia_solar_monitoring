#!/usr/bin/env python3
"""v427 - collect the Prologis plants from Hark (SolarEdge ONE Enterprise). Read-only at Hark.

    prologis_hark.py --refresh              the 20-minute read: new values of inverters, sun, weather, solar meters
    prologis_hark.py --daily                the day before again in full, plus soiling, building meters and string currents
    prologis_hark.py --backfill 2026-12-01  whole days from that day to today (--strings: with the string currents, --strings-only)
    prologis_hark.py --inventory            sites and devices again (also done by --daily)
    prologis_hark.py --derive 2026-12-01    recompute the shown figures from the stored readings, no request to Hark
    prologis_hark.py --last-heard           when the silent inverters were last heard (up to 8 months back)
    prologis_hark.py --status

Environment: HARK_API_KEY (from /root/.argia_hark_env, never in the repo or in a log), ARGIA_PL_REGISTRY (which plants
are ours), ARGIA_PL_HARK (the store). One run at a time: a second --refresh leaves at once, the others wait up to
20 minutes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from argia.prologis import diagnose as DG                  # noqa: E402
from argia.prologis import hark as H                       # noqa: E402
from argia.prologis import measured as MS                  # noqa: E402
from argia.prologis import registry as R                   # noqa: E402

DEFAULT_DB = "/opt/argia/prologis/hark.db"
LOCK_TRIES, LOCK_WAIT = 80, 15               # up to 20 minutes


def diagnose(c, sites, touched, today: dt.date) -> int:
    """v430 - held back or free, for every finished day that was read again."""
    n = sum(DG.store(c, [s], sorted(d for d in touched.get(s.code, ()) if d < today)) for s in sites)
    c.commit()
    return n


def main(argv=None, client=None, now=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--daily", action="store_true")
    g.add_argument("--backfill", metavar="DAY", type=dt.date.fromisoformat)
    g.add_argument("--inventory", action="store_true")
    g.add_argument("--derive", metavar="DAY", type=dt.date.fromisoformat)
    g.add_argument("--last-heard", action="store_true")
    g.add_argument("--status", action="store_true")
    ap.add_argument("--strings", action="store_true")
    ap.add_argument("--strings-only", action="store_true", help="with --backfill: only the string currents")
    a = ap.parse_args(argv)
    path = os.environ.get("ARGIA_PL_HARK", DEFAULT_DB)
    reg_path = os.environ.get("ARGIA_PL_REGISTRY", R.DEFAULT_PATH)
    if not os.path.exists(reg_path):
        print("skipped: the platform's store is not available (encrypted volume locked?)")
        return 0
    if a.status:
        c = H.connect(path, readonly=True)
        for r in c.execute("SELECT * FROM hk_meta ORDER BY key"):
            print(f"{r['key']}: {r['value']}")
        for r in c.execute("SELECT kind, count(*) n, sum(last_ts > ?) f FROM hk_dev WHERE active=1 GROUP BY kind", (time.time() - 3600,)):
            print(f"{r['kind']}: {r['n']} devices, {r['f'] or 0} heard in the last hour")
        print("days:", *c.execute("SELECT min(day), max(day), count(*) FROM pl_day WHERE kwh IS NOT NULL").fetchone())
        return 0
    lock = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    for n in range(1 if a.refresh else LOCK_TRIES):          # the 20-minute read gives way, the others wait their turn
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if n + 1 < (1 if a.refresh else LOCK_TRIES):
                time.sleep(LOCK_WAIT)
    else:
        print("another Hark run is still working - nothing done")
        os.close(lock)
        return 0 if a.refresh else 1
    try:
        sites = R.load(reg_path).sites
        codes = [s.code for s in sites]
        c = H.connect(path)
        now = now or time.time()
        today = H.mx_day(now)
        if a.derive:
            days = {a.derive + dt.timedelta(days=i) for i in range((today - a.derive).days + 1)}
            print(f"derived {MS.derive(c, sites, {x: days for x in codes}, now)} plant days, "
                  f"{diagnose(c, sites, {x: days for x in codes}, today)} with a finding on the output mode")
            return 0
        api = client or H.Client(os.environ.get("HARK_API_KEY", ""))
        t0 = time.time()
        if a.inventory or a.daily or a.backfill or not H.meta(c, "inventory_ts"):
            print("inventory:", H.inventory(c, api, codes))
        if a.inventory:
            return 0
        if a.last_heard:
            n = H.last_heard(c, api, now)
            MS.derive(c, sites, {}, now)
            print(f"found the last reading of {n} silent inverters, {api.calls} requests")
            return 0
        if a.refresh:
            touched = H.refresh(c, api, now)
            print(f"open alarms in Hark: {H.read_alarms(c, api)}")
        elif a.daily:
            y = today - dt.timedelta(days=1)
            touched = H.backfill(c, api, y, y, strings=True)
        else:
            touched = H.backfill(c, api, a.backfill, today, **({"table": {"inverter": ()}, "strings": True} if a.strings_only else {"strings": a.strings}))
        n = MS.derive(c, sites, touched, time.time() if client is None else now)
        diagnose(c, sites, touched, today)
        print(f"{dt.datetime.now(dt.timezone.utc) + H.MX:%Y-%m-%d %H:%M} MX: {len(touched)} plants, {n} plant days, {api.calls} requests, "
              f"{H.meta(c, 'refresh_errors', '0')} errors, {time.time() - t0:.0f} s")
        return 0
    except H.HarkError as e:
        print(f"FAILED: {e}")
        return 1
    finally:
        os.close(lock)


if __name__ == "__main__":
    sys.exit(main())
