"""Weekly security review of pio06 and the client platforms (v416).

Policy pack v1.0, section 7 R5: "Authentication and administrator events shall be reviewed every week and the review
recorded." Every Monday this job gathers the last 7 days and mails one short report to the Security Owner; the same
report is kept in /root/argia_logs/security_review/ (the record). Read-only: it changes nothing on the server.

What it reads:
* the audit log of each client platform (Prologis, Irritec, MRP): sign-ins, failed sign-ins and lock-outs, user and
  role changes, exports and document downloads, with the user and IP of the noteworthy ones;
* /var/log/auth.log (and .1): SSH sign-ins by user, address and key, failed SSH attempts, sudo;
* /var/log/fail2ban.log: bans per jail;
* the latest weekly malware scan of the server (server_malware_scan.py) and of the Prologis encrypted volume state.

  run_job.sh security-review security_review.py                 # report + mail
  run_job.sh security-review security_review.py --no-mail --out /tmp/r.md
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import pathlib
import re
import sqlite3
import sys
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PLATFORMS = (("Prologis", "/opt/argia/prologis/prologis.db"), ("Irritec", "/opt/argia/irritec/irritec.db"),
             ("MRP", "/opt/argia/mrp/mrp.db"))
OUT_DIR = os.environ.get("ARGIA_SECURITY_REVIEW_DIR", "/root/argia_logs/security_review")
SCAN_FILE = os.environ.get("ARGIA_MALWARE_SCAN_FILE", "/root/argia_logs/malware_scan_latest.json")
TO = os.environ.get("ARGIA_SECURITY_REVIEW_TO", "tomasz.zemelka@argia.com.mx")

FAIL = {"login_fail", "login_locked", "mfa_fail"}
SIGNIN = {"login_ok", "login_ok_no_mfa", "mfa_enrolled"}             # login_password_ok is only the first step
ACCOUNT = {"user_create", "user_role", "user_disable", "user_password_reset", "user_mfa_reset", "password_change",
           "setting", "site_pin", "site_pin_reset", "light_pin", "light_pin_reset", "contract_terms"}
BLOCKED = {"upload_infected", "upload_refused", "doc_download_blocked", "equipment_import_refused"}


def classify(action: str) -> str:
    """failed / signin / account (users, roles, passwords, PINs, settings) / export / blocked / download / other."""
    a = (action or "").lower()
    if a in FAIL:
        return "failed"
    if a in SIGNIN:
        return "signin"
    if a in ACCOUNT or a.startswith("user_"):
        return "account"
    if a in BLOCKED:
        return "blocked"
    if "export" in a:
        return "export"
    if "download" in a:
        return "download"
    return "other"


def summarize_audit(rows: Iterable[Tuple[str, str, str, str, str]]) -> Dict:
    """rows: (ts_utc, username, ip, action, target). Counts per class, sign-ins per user, failures per IP, and the
    account changes, exports, blocked files and MFA-exception sign-ins themselves (rare; each deserves a look)."""
    c = collections.Counter()
    users, fail_ip, notable = collections.Counter(), collections.Counter(), []
    for ts, user, ip, action, target in rows:
        k = classify(action)
        c[k] += 1
        if k == "signin":
            users[user or "?"] += 1
        if k == "failed":
            fail_ip[ip or "?"] += 1
        if k in ("account", "export", "blocked") or action == "login_ok_no_mfa":
            notable.append(f"{(ts or '')[:16]} {user or '?'} {action} {target or ''}".strip())
    return {"counts": dict(c), "signins_by_user": dict(users.most_common()), "failures_by_ip": dict(fail_ip.most_common(10)),
            "notable": notable}


def read_audit(db: str, since: dt.datetime) -> Optional[List[Tuple]]:
    if not os.path.exists(db):
        return None
    c = sqlite3.connect(pathlib.Path(db).resolve().as_uri() + "?mode=ro", uri=True)   # read-only (Windows paths too)
    try:
        return c.execute("SELECT ts_utc, username, ip, action, target FROM audit WHERE ts_utc >= ? ORDER BY ts_utc",
                         (since.strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
    finally:
        c.close()


# ------------------------------------------------------------------ pure: system logs
# OpenSSH 9.8+ (Debian 13) logs the session part as "sshd-session[pid]", older ones as "sshd[pid]" (v417: the first
# run on pio06 counted 0 sign-ins because only "sshd[" was matched)
_ACCEPT = re.compile(r"sshd(?:-session)?\[\d+\]: Accepted (\w+) for (\S+) from (\S+) port \d+ ssh2(?:: \S+ (SHA256:\S+))?")
_FAILSSH = re.compile(r"sshd(?:-session)?\[\d+\]: (?:Failed \w+ for (?:invalid user )?(\S+)|Invalid user (\S+)"
                      r"|error: maximum authentication attempts exceeded for (?:invalid user )?(\S+)) from (\S+)")
_SUDO = re.compile(r"sudo(?:\[\d+\])?:\s+(\S+) : .*COMMAND=(.*)$")
_BAN = re.compile(r"\[(\S+)\] Ban (\S+)")


def log_time(line: str, year: int) -> Optional[dt.datetime]:
    """Both syslog formats: ISO ('2026-12-04T13:24:27.1+01:00 host ...') and classic ('Dec  4 13:24:27 host ...')."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", line)
    if m:
        return dt.datetime.fromisoformat(f"{m.group(1)} {m.group(2)}")
    m = re.match(r"([A-Z][a-z]{2})\s+(\d{1,2}) (\d{2}:\d{2}:\d{2})", line)
    if m:
        try:
            return dt.datetime.strptime(f"{year} {m.group(1)} {m.group(2)} {m.group(3)}", "%Y %b %d %H:%M:%S")
        except ValueError:
            return None
    return None


def parse_auth(lines: Iterable[str], since: dt.datetime) -> Dict:
    """SSH sign-ins grouped by user, method and key (the key says who; addresses change: 83 in one week on pio06),
    failed attempts per address, sudo commands."""
    ok: Dict[Tuple[str, str, str], Dict] = {}
    failed_by_ip, sudo = collections.Counter(), []
    failed = 0
    for ln in lines:
        t = log_time(ln, since.year)
        if t is None or t < since:
            continue
        m = _ACCEPT.search(ln)
        if m:
            g = ok.setdefault((m.group(2), m.group(1), m.group(4) or ""), {"n": 0, "addresses": set()})
            g["n"] += 1
            g["addresses"].add(m.group(3))
            continue
        m = _FAILSSH.search(ln)
        if m:
            failed += 1
            failed_by_ip[m.group(4)] += 1
            continue
        m = _SUDO.search(ln)
        if m:
            sudo.append(f"{t:%Y-%m-%d %H:%M} {m.group(1)}: {m.group(2)[:80]}")
    groups = sorted(({"user": u, "method": meth, "key": key, "n": g["n"], "addresses": len(g["addresses"])}
                     for (u, meth, key), g in ok.items()), key=lambda x: -x["n"])
    return {"ssh_ok": groups, "ssh_failed": failed, "ssh_failed_top": dict(failed_by_ip.most_common(5)), "sudo": sudo}


def parse_bans(lines: Iterable[str], since: dt.datetime) -> Dict[str, int]:
    c = collections.Counter()
    for ln in lines:
        t = log_time(ln, since.year)
        if t is None or t < since:
            continue
        m = _BAN.search(ln)
        if m:
            c[m.group(1)] += 1
    return dict(c.most_common())


# ------------------------------------------------------------------ report
PLAIN_NAMES = ("prologis.db",)            # prefix: also prologis.db-wal, prologis.db.bak-v356 (v420)
PLAIN_ROOTS = ("/root", "/tmp", "/var/tmp", "/opt/argia", "/home")
PLAIN_SKIP = ("/opt/argia/prologis", "/root/argia_v2", "/proc")


def plain_copies(roots=PLAIN_ROOTS, skip=PLAIN_SKIP, names=PLAIN_NAMES) -> List[str]:
    """v419: copies of the Prologis database outside the encrypted volume (a deploy's rollback copy made before the
    volume existed was found in /root/argia_attic on 4 Dec). Names only; the files are not opened."""
    out = []
    skip = tuple(os.path.realpath(x) for x in skip)
    for r in roots:
        for d, dirs, files in os.walk(r):
            rd = os.path.realpath(d)
            if rd.startswith(skip) and any(rd == x or rd.startswith(x + os.sep) for x in skip):
                dirs[:] = []
                continue
            dirs[:] = [x for x in dirs if x not in (".venv", "node_modules", ".git", "__pycache__")]
            out += [os.path.join(d, f) for f in files if f.startswith(names)]
    return sorted(set(out))


def build_report(week: str, period: str, platforms: Dict[str, Optional[Dict]], auth: Dict, bans: Dict[str, int],
                 scan: Optional[Dict], vault: str, known_keys: Optional[set] = None,
                 plain: Optional[List[str]] = None) -> Tuple[str, List[str]]:
    """Plain-text report and the list of points that need a look (empty = nothing unusual)."""
    attention: List[str] = []
    L = [f"ARGIA weekly security review {week} ({period})", ""]
    for name, s in platforms.items():
        if s is None:
            L.append(f"{name} platform: no database on this server")
            continue
        n = s["counts"]
        L.append(f"{name} platform: {n.get('signin', 0)} sign-ins, {n.get('failed', 0)} failed / locked, "
                 f"{n.get('account', 0)} account or setting changes, {n.get('export', 0)} exports, "
                 f"{n.get('download', 0)} downloads, {n.get('blocked', 0)} files blocked")
        if s["signins_by_user"]:
            L.append("  signed in: " + ", ".join(f"{u} x{k}" for u, k in s["signins_by_user"].items()))
        for ip, k in s["failures_by_ip"].items():
            L.append(f"  failed from {ip}: {k}")
            if k >= 10:
                attention.append(f"{name}: {k} failed sign-ins from {ip}")
        for e in s["notable"][:30]:
            L.append(f"  - {e}")
        if s["notable"]:
            attention.append(f"{name}: {len(s['notable'])} account change(s), export(s) or blocked file(s) - check they were expected")
    keys = {g["key"] for g in auth["ssh_ok"] if g["key"]}
    L += ["", f"Server SSH: {sum(g['n'] for g in auth['ssh_ok'])} sign-ins with {len(keys)} key(s), "
              f"{auth['ssh_failed']} failed attempts"]
    for g in auth["ssh_ok"]:
        how = f"key {g['key'][:20]}" if g["key"] else g["method"]
        new = known_keys is not None and g["key"] and g["key"] not in known_keys
        L.append(f"  {g['user']}, {how}: {g['n']} sign-ins from {g['addresses']} address(es)" + ("  << NEW KEY" if new else ""))
        if new:
            attention.append(f"SSH: a key not seen before signed in as {g['user']} ({g['key'][:20]}) - check it is one of ours")
        if g["method"] == "password":
            attention.append(f"SSH: password sign-in as {g['user']} (the server should accept keys only)")
    if known_keys is None and keys:
        L.append("  (first review: these keys are recorded as the known ones; a new key is flagged from next week)")
    for ip, k in auth["ssh_failed_top"].items():
        L.append(f"  failed from {ip}: {k}")
    if auth["sudo"]:
        L.append(f"  sudo: {len(auth['sudo'])}")
        L += [f"    {s}" for s in auth["sudo"][:10]]
    L.append("fail2ban bans: " + (", ".join(f"{j} {k}" for j, k in bans.items()) if bans else "none"))
    if scan is None:
        L.append("Malware scan of the server: no result yet")
        attention.append("no weekly malware scan result")
    else:
        inf = scan.get("infected") or []
        L.append(f"Malware scan of the server ({scan.get('date', '?')}): {scan.get('scanned_files', '?')} files, "
                 f"{len(inf)} infected" + (f", scanner error rc {scan.get('rc')}" if scan.get("rc") not in (0, 1) else ""))
        L += [f"  INFECTED {x}" for x in inf[:20]]
        if inf:
            attention.append(f"malware scan found {len(inf)} infected file(s)")
        if scan.get("rc") not in (0, 1):
            attention.append("malware scan did not complete")
    L.append(f"Prologis encrypted volume: {vault}")
    if "mounted: yes" not in vault:
        attention.append("Prologis encrypted volume not mounted")
    if plain:
        L.append(f"Unencrypted copies of the Prologis database outside the volume: {len(plain)}")
        L += [f"  {x}" for x in plain[:10]]
        attention.append(f"{len(plain)} unencrypted copy(ies) of the Prologis database outside the encrypted volume - move them into it")
    L += ["", "Needs a look: " + ("; ".join(attention) if attention else "nothing unusual"),
          "", "Record: reply \"reviewed\" to this e-mail (or note what was done); this report is kept in "
          f"{OUT_DIR} as the weekly review record (policy pack v1.0, section 7 R5)."]
    return "\n".join(L) + "\n", attention


def load_keys(path: str) -> Optional[set]:
    """Key fingerprints of earlier reviews; None when there is no record yet (the first review sets the baseline)."""
    try:
        with open(path, encoding="utf-8") as fh:
            return {ln.strip() for ln in fh if ln.strip().startswith("SHA256:")}
    except OSError:
        return None


def save_keys(path: str, keys: set) -> None:
    """A key is reported once (as new) and then known; fingerprints only, never the keys themselves."""
    if not keys:
        return
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        fh.write("".join(k + "\n" for k in sorted(keys)))
    os.replace(path + ".tmp", path)


def _read_lines(paths: List[str]) -> Iterator[str]:
    """Lines of the files in order, streamed (auth.log is over 100 MB on pio06); a missing file is skipped."""
    for p in paths:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    yield ln.rstrip("\n")
        except OSError:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-mail", action="store_true")
    ap.add_argument("--out", help="write the report here instead of the record folder")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--auth-log", default="/var/log/auth.log")
    ap.add_argument("--fail2ban-log", default="/var/log/fail2ban.log")
    ap.add_argument("--scan-file", default=SCAN_FILE, help="the weekly malware scan result")
    ap.add_argument("--known-keys", help="SSH keys seen in earlier reviews (default: known_ssh_keys.txt beside the report)")
    ap.add_argument("--db", action="append", help="NAME=PATH (default: the three client platforms)")
    a = ap.parse_args(argv)
    now = dt.datetime.now()
    since_local = now - dt.timedelta(days=a.days)
    since_utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=a.days)
    dbs = [tuple(x.split("=", 1)) for x in a.db] if a.db else list(PLATFORMS)
    platforms = {}
    for name, path in dbs:
        rows = read_audit(path, since_utc)
        platforms[name] = None if rows is None else summarize_audit(rows)
    auth = parse_auth(_read_lines([a.auth_log + ".1", a.auth_log]), since_local)
    bans = parse_bans(_read_lines([a.fail2ban_log + ".1", a.fail2ban_log]), since_local)
    try:
        with open(a.scan_file, encoding="utf-8") as fh:
            scan = json.load(fh)
    except (OSError, ValueError):
        scan = None
    vault_sh = "/opt/argia/bundle/prologis_vault.sh"
    if os.path.exists(vault_sh):
        import subprocess
        vault = subprocess.run(["bash", vault_sh, "status"], capture_output=True, text=True).stdout.replace("\n", ", ").strip(", ")
        plain = plain_copies()
    else:
        vault, plain = "not on this server", []
    iso = now.isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    out = a.out or os.path.join(OUT_DIR, f"security_review_{week}.txt")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    kfile = a.known_keys or os.path.join(os.path.dirname(out) or ".", "known_ssh_keys.txt")
    known = load_keys(kfile)
    text, attention = build_report(week, f"{since_local:%d %b} - {now:%d %b %Y}".replace(" - ", " to "), platforms, auth, bans,
                                   scan, vault, known, plain)
    save_keys(kfile, (known or set()) | {g["key"] for g in auth["ssh_ok"] if g["key"]})
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"security review: {week}, {len(attention)} point(s) to look at, report {out}")
    if not a.no_mail:
        from argia.alerts import emailer
        cfg = emailer.load_smtp()
        if not cfg:
            print("no SMTP configuration - report kept, not mailed")
            return 1
        subj = f"ARGIA security review {week}: " + (f"{len(attention)} point(s) to look at" if attention else "nothing unusual")
        if not emailer.send(emailer.build_email(subj, text, cfg["SMTP_USER"], [TO]), cfg):
            print("mail not sent - report kept")
            return 1
        print(f"mailed to {TO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
