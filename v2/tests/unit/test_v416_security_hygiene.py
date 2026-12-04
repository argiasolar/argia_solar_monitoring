"""v416 - security hygiene (policy pack v1.0): the published security contact (RFC 9116 security.txt), the weekly
security review and the weekly malware scan of the whole server. All data here is invented."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2))
sys.path.insert(0, str(V2 / "scripts"))

import security_review as SR          # noqa: E402
import server_malware_scan as MS      # noqa: E402

DASHES = (chr(0x2013), chr(0x2014))
SINCE = dt.datetime(2026, 11, 27, 0, 0, 0)


# ------------------------------------------------------------------ review: platform audit
class TestAudit:
    @pytest.mark.parametrize("action, cls", [
        ("login_fail", "failed"), ("login_locked", "failed"), ("mfa_fail", "failed"),
        ("login_ok", "signin"), ("mfa_enrolled", "signin"), ("login_ok_no_mfa", "signin"),
        ("login_password_ok", "other"),                       # only the first step: not counted as a sign-in
        ("user_create", "account"), ("user_role", "account"), ("user_mfa_reset", "account"), ("password_change", "account"),
        ("setting", "account"), ("light_pin_reset", "account"), ("user_something_new", "account"),
        ("data_export", "export"), ("audit_export", "export"), ("equipment_export", "export"),
        ("upload_infected", "blocked"), ("doc_download_blocked", "blocked"), ("equipment_import_refused", "blocked"),
        ("doc_download", "download"), ("ticket_comment", "other"), ("", "other"), (None, "other")])
    def test_classify(self, action, cls):
        assert SR.classify(action) == cls

    def test_summary_counts_users_failures_and_notable_events(self):
        rows = [("2026-11-30 14:00:01", "ana", "203.0.113.5", "login_ok", "ana"),
                ("2026-11-30 15:00:01", "ana", "203.0.113.5", "login_ok", "ana"),
                ("2026-11-30 15:10:00", "bob", "203.0.113.9", "login_ok_no_mfa", "bob"),
                ("2026-11-30 16:00:00", "", "198.51.100.7", "login_fail", "x"),
                ("2026-11-30 16:00:05", "", "198.51.100.7", "login_fail", "x"),
                ("2026-11-30 17:00:00", "ana", "203.0.113.5", "user_role", "carl"),
                ("2026-11-30 17:05:00", "ana", "203.0.113.5", "data_export", "sites.csv"),
                ("2026-11-30 17:06:00", "ana", "203.0.113.5", "doc_download", "7")]
        s = SR.summarize_audit(rows)
        assert s["counts"] == {"signin": 3, "failed": 2, "account": 1, "export": 1, "download": 1}
        assert s["signins_by_user"] == {"ana": 2, "bob": 1}
        assert s["failures_by_ip"] == {"198.51.100.7": 2}
        assert s["notable"] == ["2026-11-30 15:10 bob login_ok_no_mfa bob", "2026-11-30 17:00 ana user_role carl",
                                "2026-11-30 17:05 ana data_export sites.csv"]

    def test_read_audit_is_read_only_and_filters_the_week(self, tmp_path):
        db = tmp_path / "p.db"
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, ts_utc TEXT, username TEXT, ip TEXT, action TEXT, target TEXT, detail TEXT)")
        c.executemany("INSERT INTO audit (ts_utc, username, ip, action, target, detail) VALUES (?,?,?,?,?,?)",
                      [("2026-11-01 10:00:00", "old", "", "login_ok", "", ""), ("2026-11-28 10:00:00", "new", "", "login_ok", "", "")])
        c.commit()
        c.close()
        before = db.read_bytes()
        rows = SR.read_audit(str(db), SINCE)
        assert [r[1] for r in rows] == ["new"]
        assert db.read_bytes() == before
        assert SR.read_audit(str(tmp_path / "missing.db"), SINCE) is None
        assert not (tmp_path / "missing.db").exists()


# ------------------------------------------------------------------ review: system logs
AUTH = """2026-11-20T10:00:00.1+01:00 pio06 sshd[11]: Accepted publickey for root from 192.0.2.10 port 5000 ssh2: ED25519 SHA256:oldoldold
2026-12-01T10:00:00.123+01:00 pio06 sshd[12]: Accepted publickey for root from 192.0.2.10 port 5001 ssh2: ED25519 SHA256:AbCdEfGhIjKlMnOpQrStUvWxYz
2026-12-01T11:00:00.123+01:00 pio06 sshd[13]: Accepted publickey for root from 192.0.2.10 port 5002 ssh2: ED25519 SHA256:AbCdEfGhIjKlMnOpQrStUvWxYz
2026-12-02T03:00:00.000+01:00 pio06 sshd[14]: Failed password for invalid user admin from 198.51.100.66 port 4000 ssh2
2026-12-02T03:00:01.000+01:00 pio06 sshd[15]: Invalid user oracle from 198.51.100.66 port 4001
2026-12-02T03:00:02.000+01:00 pio06 sshd[16]: Failed password for root from 198.51.100.67 port 4002 ssh2
2026-12-02T09:00:00.000+01:00 pio06 sudo:     zemel : TTY=pts/0 ; PWD=/home/zemel ; USER=root ; COMMAND=/usr/bin/systemctl restart nginx
Dec  3 08:00:00 pio06 sshd[17]: Accepted password for zemel from 192.0.2.20 port 6000 ssh2
garbage line without a date
"""


class TestSystemLogs:
    def test_log_time_both_formats(self):
        assert SR.log_time("2026-12-01T10:00:00.123+01:00 h x", 2026) == dt.datetime(2026, 12, 1, 10, 0, 0)
        assert SR.log_time("Dec  3 08:00:00 h x", 2026) == dt.datetime(2026, 12, 3, 8, 0, 0)
        assert SR.log_time("Feb 30 08:00:00 h x", 2026) is None
        assert SR.log_time("nothing", 2026) is None

    def test_parse_auth(self):
        a = SR.parse_auth(AUTH.splitlines(), SINCE)
        assert a["ssh_ok"] == [{"user": "root", "method": "publickey", "key": "SHA256:AbCdEfGhIjKlMnOpQrStUvWxYz", "n": 2, "addresses": 1},
                               {"user": "zemel", "method": "password", "key": "", "n": 1, "addresses": 1}]
        assert a["ssh_failed"] == 3
        assert a["ssh_failed_top"] == {"198.51.100.66": 2, "198.51.100.67": 1}
        assert a["sudo"] == ["2026-12-02 09:00 zemel: /usr/bin/systemctl restart nginx"]

    def test_openssh_98_session_tag(self):
        """v417: Debian 13 (OpenSSH 9.8+) logs "sshd-session[pid]"; the first run on pio06 counted 0 sign-ins."""
        lines = ["2026-12-04T21:09:43+01:00 h sshd-session[20133]: Accepted publickey for root from 192.0.2.10 port 17575 ssh2: ED25519 SHA256:Zz",
                 "2026-12-04T21:09:44+01:00 h sshd-session[20134]: Failed password for invalid user test from 198.51.100.9 port 1 ssh2",
                 "2026-12-04T21:09:45+01:00 h sshd-session[20135]: Invalid user oracle from 198.51.100.9 port 2",
                 "2026-12-04T21:09:46+01:00 h sshd-session[20136]: error: maximum authentication attempts exceeded for root from 198.51.100.8 port 3 ssh2 [preauth]",
                 "2026-12-04T21:09:46+01:00 h sshd-session[20136]: Disconnecting authenticating user root 198.51.100.8 port 3: Too many authentication failures [preauth]",
                 "2026-12-04T21:10:43+01:00 h sshd-session[20140]: Accepted publickey for root from 192.0.2.77 port 17576 ssh2: ED25519 SHA256:Zz"]
        a = SR.parse_auth(lines, SINCE)
        assert a["ssh_ok"] == [{"user": "root", "method": "publickey", "key": "SHA256:Zz", "n": 2, "addresses": 2}]
        assert a["ssh_failed"] == 3 and a["ssh_failed_top"] == {"198.51.100.9": 2, "198.51.100.8": 1}   # one per attempt, not per line

    def test_logs_are_streamed_and_missing_files_skipped(self, tmp_path):
        (tmp_path / "a.log").write_text("one\ntwo\n")
        it = SR._read_lines([str(tmp_path / "missing.log"), str(tmp_path / "a.log")])
        assert not isinstance(it, list) and list(it) == ["one", "two"]

    def test_parse_bans(self):
        lines = ["2026-11-20 01:00:00,1 fail2ban.actions [9]: NOTICE  [sshd] Ban 198.51.100.1",
                 "2026-12-01 01:00:00,1 fail2ban.actions [9]: NOTICE  [sshd] Ban 198.51.100.2",
                 "2026-12-01 01:00:00,1 fail2ban.actions [9]: NOTICE  [sshd] Unban 198.51.100.2",
                 "2026-12-01 02:00:00,1 fail2ban.actions [9]: NOTICE  [argia-prologis] Ban 198.51.100.3",
                 "2026-12-01 02:00:00,1 fail2ban.actions [9]: NOTICE  [sshd] Ban 198.51.100.4"]
        assert SR.parse_bans(lines, SINCE) == {"sshd": 2, "argia-prologis": 1}


# ------------------------------------------------------------------ review: the report
def _quiet():
    return {"Prologis": SR.summarize_audit([("2026-11-30 14:00:01", "ana", "203.0.113.5", "login_ok", "ana")]), "MRP": None}


AUTH0 = {"ssh_ok": [], "ssh_failed": 0, "ssh_failed_top": {}, "sudo": []}
SCAN_OK = {"date": "2026-11-29 02:30", "rc": 0, "infected": [], "scanned_files": 51234}
VAULT_OK = "initialised: yes, open: yes, mounted: yes, service: active"


class TestReport:
    def test_quiet_week_says_nothing_unusual(self):
        text, att = SR.build_report("2026-W49", "p", _quiet(), AUTH0, {}, SCAN_OK, VAULT_OK)
        assert att == []
        assert "Needs a look: nothing unusual" in text
        assert "MRP platform: no database on this server" in text
        assert "51234 files, 0 infected" in text
        assert not any(d in text for d in DASHES)

    def test_every_attention_point(self):
        many = [("2026-11-30 16:00:00", "", "198.51.100.7", "login_fail", "x")] * 12 + \
               [("2026-11-30 17:00:00", "ana", "1.1.1.1", "user_create", "zed")]
        plat = {"Prologis": SR.summarize_audit(many)}
        text, att = SR.build_report("2026-W49", "p", plat, AUTH0, {"sshd": 3}, None, "mounted: no")
        assert "Prologis: 12 failed sign-ins from 198.51.100.7" in att
        assert any("1 account change(s)" in x for x in att)
        assert "no weekly malware scan result" in att
        assert "Prologis encrypted volume not mounted" in att
        assert "fail2ban bans: sshd 3" in text
        _, att2 = SR.build_report("w", "p", {}, AUTH0, {}, {"rc": 1, "infected": ["/tmp/x: Eicar FOUND"]}, VAULT_OK)
        assert att2 == ["malware scan found 1 infected file(s)"]
        _, att3 = SR.build_report("w", "p", {}, AUTH0, {}, {"rc": 2, "infected": []}, VAULT_OK)
        assert att3 == ["malware scan did not complete"]

    def test_password_sign_in_is_a_point(self):
        auth = dict(AUTH0, ssh_ok=[{"user": "zemel", "method": "password", "key": "", "n": 1, "addresses": 1}])
        text, att = SR.build_report("w", "p", {}, auth, {}, SCAN_OK, VAULT_OK, known_keys=set())
        assert att == ["SSH: password sign-in as zemel (the server should accept keys only)"]
        assert "zemel, password: 1 sign-ins from 1 address(es)" in text

    def test_nine_failures_are_noise_ten_are_a_point(self):
        nine = [("t", "", "198.51.100.7", "login_fail", "")] * 9
        _, att = SR.build_report("w", "p", {"P": SR.summarize_audit(nine)}, AUTH0, {}, SCAN_OK, VAULT_OK)
        assert att == []


def _world(tmp_path):
    db = tmp_path / "p.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, ts_utc TEXT, username TEXT, ip TEXT, action TEXT, target TEXT, detail TEXT)")
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    c.execute("INSERT INTO audit (ts_utc, username, ip, action, target, detail) VALUES (?,?,?,?,?,?)",
              ((now - dt.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S"), "ana", "203.0.113.5", "login_ok", "ana", ""))
    c.commit()
    c.close()
    (tmp_path / "auth.log").write_text(dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S.0+01:00")
                                       + " h sshd-session[1]: Accepted publickey for root from 192.0.2.10 port 1 ssh2: ED25519 SHA256:KeyOne\n")
    (tmp_path / "scan.json").write_text(json.dumps(SCAN_OK))
    return ["--out", str(tmp_path / "r.txt"), "--db", f"Prologis={db}", "--auth-log", str(tmp_path / "auth.log"),
            "--fail2ban-log", str(tmp_path / "none.log"), "--scan-file", str(tmp_path / "scan.json")]


class TestReviewMain:
    def test_writes_the_record(self, tmp_path, capsys):
        assert SR.main(["--no-mail"] + _world(tmp_path)) == 0
        text = (tmp_path / "r.txt").read_text()
        assert "Prologis platform: 1 sign-ins" in text and "signed in: ana x1" in text
        assert "root, key SHA256:KeyOne: 1 sign-ins from 1 address(es)" in text
        assert "these keys are recorded as the known ones" in text
        assert (tmp_path / "known_ssh_keys.txt").read_text() == "SHA256:KeyOne\n"
        assert "security review: " in capsys.readouterr().out

    def test_a_new_ssh_key_is_flagged_once(self, tmp_path):
        args = ["--no-mail"] + _world(tmp_path)
        (tmp_path / "known_ssh_keys.txt").write_text("SHA256:OldKey\n")
        SR.main(args)
        text = (tmp_path / "r.txt").read_text()
        assert "<< NEW KEY" in text and "a key not seen before signed in as root (SHA256:KeyOne)" in text
        assert (tmp_path / "known_ssh_keys.txt").read_text() == "SHA256:KeyOne\nSHA256:OldKey\n"
        SR.main(args)
        assert "NEW KEY" not in (tmp_path / "r.txt").read_text()

    def test_mails_the_security_owner(self, tmp_path, monkeypatch):
        from argia.alerts import emailer
        sent = []
        monkeypatch.setattr(emailer, "load_smtp", lambda *a: {"SMTP_USER": "robot@example.invalid"})
        monkeypatch.setattr(emailer, "send", lambda msg, cfg: sent.append(msg) or True)
        monkeypatch.setattr(SR, "TO", "owner@example.invalid")
        assert SR.main(_world(tmp_path)) == 0
        assert sent and sent[0]["To"] == "owner@example.invalid"
        assert sent[0]["Subject"].startswith("ARGIA security review ")

    def test_mail_failure_is_an_error_but_the_record_is_kept(self, tmp_path, monkeypatch):
        from argia.alerts import emailer
        monkeypatch.setattr(emailer, "load_smtp", lambda *a: {"SMTP_USER": "robot@example.invalid"})
        monkeypatch.setattr(emailer, "send", lambda msg, cfg: False)
        assert SR.main(_world(tmp_path)) == 1
        assert (tmp_path / "r.txt").exists()
        monkeypatch.setattr(emailer, "load_smtp", lambda *a: None)
        (tmp_path / "again").mkdir()
        assert SR.main(_world(tmp_path / "again")) == 1


# ------------------------------------------------------------------ malware scan
CLEAN = """
----------- SCAN SUMMARY -----------
Known viruses: 8700000
Engine version: 1.0.7
Scanned directories: 900
Scanned files: 51234
Infected files: 0
Total errors: 2
Data scanned: 3.10 GiB
Time: 812.000 sec (13 m 32 s)
"""
FOUND = "/home/u/x.zip: Win.Test.EICAR_HDB-1 FOUND\n/tmp/a b.pdf: Pdf.Exploit.Test FOUND\n" + CLEAN.replace("Infected files: 0", "Infected files: 2")


class TestMalwareScan:
    def test_command(self):
        cmd = MS.build_cmd(["/opt/argia", "/root"], "/usr/bin/clamscan")
        assert cmd[:6] == ["nice", "-n", "19", "ionice", "-c", "3"]
        assert cmd[6] == "/usr/bin/clamscan" and "-r" in cmd and "--infected" in cmd
        assert not any(x.startswith("--remove") or x.startswith("--move") or x.startswith("--copy") for x in cmd)   # report only
        assert not any(x.startswith("--cross-fs") for x in cmd)   # the vault is a separate mount: it must be scanned
        assert r"--exclude=^/opt/argia/prologis\.luks$" in cmd and "--exclude-dir=/quarantine$" in cmd
        assert cmd[-2:] == ["/opt/argia", "/root"]

    def test_parse_clean_found_and_error(self):
        r = MS.parse(CLEAN, 0)
        assert r == {"rc": 0, "ok": True, "infected": [], "scanned_files": 51234, "errors": 2, "data_scanned": "3.10 GiB",
                     "signatures": 8700000, "engine": "1.0.7"}
        r = MS.parse(FOUND, 1)
        assert r["ok"] and r["infected"] == ["/home/u/x.zip: Win.Test.EICAR_HDB-1", "/tmp/a b.pdf: Pdf.Exploit.Test"]
        r = MS.parse("", 2)
        assert not r["ok"] and r["scanned_files"] is None

    def test_mail_only_when_a_person_is_needed(self):
        assert MS.mail_text(MS.parse(CLEAN, 0)) is None
        subj, body = MS.mail_text(MS.parse(FOUND, 1))
        assert subj == "ARGIA server malware scan: 2 infected file(s)" and "/home/u/x.zip" in body and "Nothing was moved" in body
        subj, _ = MS.mail_text({"rc": 2, "ok": False, "infected": []})
        assert subj == "ARGIA server malware scan did not complete"
        for s, b in (MS.mail_text(MS.parse(FOUND, 1)), MS.mail_text({"rc": 2, "ok": False, "infected": []})):
            assert not any(d in s + b for d in DASHES)

    def _main(self, tmp_path, stdout, rc, monkeypatch, which="/usr/bin/clamscan"):
        from argia.alerts import emailer
        sent = []
        monkeypatch.setattr(emailer, "load_smtp", lambda *a: {"SMTP_USER": "robot@example.invalid"})
        monkeypatch.setattr(emailer, "send", lambda msg, cfg: sent.append(msg) or True)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, rc, stdout, "LibClamAV Error: boom\n" if rc == 2 else "")
        out = tmp_path / "scan.json"
        code = MS.main(["--out", str(out), "--path", str(tmp_path)], run=run, which=lambda n: which)
        return code, json.loads(out.read_text()), sent, calls

    def test_main_clean(self, tmp_path, monkeypatch):
        code, res, sent, calls = self._main(tmp_path, CLEAN, 0, monkeypatch)
        assert code == 0 and res["scanned_files"] == 51234 and res["paths"] == [str(tmp_path)] and sent == []
        assert calls[0][-1] == str(tmp_path)

    def test_main_found_mails_at_once(self, tmp_path, monkeypatch):
        code, res, sent, _ = self._main(tmp_path, FOUND, 1, monkeypatch)
        assert code == 1 and len(res["infected"]) == 2 and len(sent) == 1

    def test_main_scanner_error_mails(self, tmp_path, monkeypatch):
        code, res, sent, _ = self._main(tmp_path, "", 2, monkeypatch)
        assert code == 1 and res["note"] == "LibClamAV Error: boom" and "did not complete" in sent[0]["Subject"]

    def test_main_without_clamscan_mails(self, tmp_path, monkeypatch):
        code, res, sent, calls = self._main(tmp_path, "", 0, monkeypatch, which=None)
        assert code == 1 and calls == [] and res["note"] == "clamscan is not installed" and len(sent) == 1

    def test_the_review_reads_what_the_scan_writes(self, tmp_path, monkeypatch):
        _, res, _, _ = self._main(tmp_path, FOUND, 1, monkeypatch)
        _, att = SR.build_report("w", "p", {}, AUTH0, {}, res, VAULT_OK)
        assert att == ["malware scan found 2 infected file(s)"]

    @pytest.mark.skipif(not shutil.which("clamscan") or os.name == "nt", reason="ClamAV not installed here")
    def test_real_clamscan_finds_and_excludes(self, tmp_path):
        """Against the real scanner with a private test signature (no internet signature database needed)."""
        sig = b"ARGIA-TEST-SIGNATURE-0123456789abcdef"
        data = tmp_path / "data"
        for d in ("sub", "quarantine", "__pycache__"):
            (data / d).mkdir(parents=True)
        (data / "sub" / "bad.txt").write_bytes(sig + b"\n")
        (data / "quarantine" / "known.txt").write_bytes(sig)
        (data / "__pycache__" / "x.pyc").write_bytes(sig)
        (data / "ok.txt").write_text("clean")
        (tmp_path / "db").mkdir()
        (tmp_path / "db" / "t.ndb").write_text(f"Argia.Test.Sig:0:*:{sig.hex()}\n")
        wrapper = tmp_path / "clamscan"
        wrapper.write_text(f'#!/bin/sh\nexec {shutil.which("clamscan")} -d {tmp_path / "db"} "$@"\n')
        wrapper.chmod(0o755)
        out = tmp_path / "scan.json"
        assert MS.main(["--no-mail", "--out", str(out), "--path", str(data)], which=lambda n: str(wrapper)) == 1
        res = json.loads(out.read_text())
        assert res["rc"] == 1 and res["scanned_files"] == 2
        assert res["infected"] == [f"{data / 'sub' / 'bad.txt'}: Argia.Test.Sig.UNOFFICIAL"]


# ------------------------------------------------------------------ security.txt
flask = pytest.importorskip("flask")
from tests.unit.test_v345_lighting import env   # noqa: E402,F401  (fixture re-used)


class TestSecurityTxt:
    def test_body(self, env):
        mod, _, _ = env
        b = mod.security_txt_body("prologis.argia.com.mx", dt.date(2026, 12, 4))
        assert b.splitlines() == ["Contact: mailto:tomasz.zemelka@argia.com.mx", "Expires: 2027-06-02T00:00:00Z",
                                  "Preferred-Languages: es, en", "Canonical: https://prologis.argia.com.mx/.well-known/security.txt"]
        assert "Canonical" not in mod.security_txt_body("evil.example.com", dt.date(2026, 12, 4))
        assert "Canonical" not in mod.security_txt_body("x.argia.com.mx.evil.test", dt.date(2026, 12, 4))
        assert "Canonical: https://mrp.argia.com.mx/" in mod.security_txt_body("MRP.argia.com.mx:443", dt.date(2026, 12, 4))

    def test_expires_is_always_under_a_year(self, env):
        mod, _, _ = env
        exp = mod.security_txt_body("h", dt.date.today()).split("Expires: ")[1][:10]
        days = (dt.date.fromisoformat(exp) - dt.date.today()).days
        assert 90 <= days < 365

    @pytest.mark.parametrize("path", ["/.well-known/security.txt", "/security.txt"])
    def test_public_without_login(self, env, path):
        mod, _, _ = env
        r = mod.app.test_client().get(path, headers={"Host": "prologis.argia.com.mx"})
        assert r.status_code == 200 and r.mimetype == "text/plain"
        assert r.get_data(as_text=True).startswith("Contact: mailto:")
        assert r.headers["Cache-Control"] == "max-age=86400"

    def test_the_rest_still_needs_the_login(self, env):
        mod, _, _ = env
        r = mod.app.test_client().get("/.well-known/other.txt")
        assert r.status_code in (302, 401, 403, 404)
        assert mod.app.test_client().get("/sites/").status_code in (302, 401, 403)
