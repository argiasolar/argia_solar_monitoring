"""v419 - the compliance file on the Security page: manifest checks, install, integrity-checked downloads, signed-in only,
internal documents listed without a file. Invented documents only."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2))

from argia.prologis import compliance as C   # noqa: E402

PDF = b"%PDF-1.4\n% invented test document\n%%EOF\n"


def _src(tmp, docs=None):
    src = tmp / "src"
    src.mkdir(exist_ok=True)
    (src / "01_Test_Measures.pdf").write_bytes(PDF)
    (src / "07_Test_Plan.pdf").write_bytes(PDF + b"plan")
    docs = docs if docs is not None else [
        {"id": "toms", "title_en": "Measures", "title_es": "Medidas", "ref": "DPA Exhibit E", "version": "v1.0 DRAFT",
         "date": "2026-12-04", "status": "draft", "file": "01_Test_Measures.pdf"},
        {"id": "bcdr", "title_en": "Plan", "title_es": "Plan", "ref": "Exhibit E 8", "version": "v1.0",
         "date": "2026-12-04", "status": "signed", "file": "07_Test_Plan.pdf"},
        {"id": "risk", "title_en": "Risk register", "title_es": "Registro de riesgos", "ref": "Exhibit E 2", "version": "v1.0",
         "date": "2026-12-04", "status": "internal"},
        {"id": "privacy", "title_en": "Privacy notice", "title_es": "Aviso de privacidad", "ref": "LFPDPPP", "version": "draft",
         "date": "2026-12-04", "status": "preparation"},
    ]
    (src / "compliance.json").write_text(json.dumps({"schema": 1, "docs": docs}), encoding="utf-8")
    return src


class TestManifest:
    def test_install_records_hashes_and_writes_manifest_last(self, tmp_path):
        dest = tmp_path / "dest"
        r = C.install(str(_src(tmp_path)), str(dest), dt.date(2026, 12, 4))
        assert r == {"listed": 4, "files": 2, "removed": []}
        m = json.loads((dest / "compliance.json").read_text())
        assert m["updated"] == "2026-12-04"
        toms = m["docs"][0]
        assert toms["sha256"] == C.sha256_file(str(dest / "01_Test_Measures.pdf")) and toms["size"] == len(PDF)
        assert "file" not in m["docs"][2] and "sha256" not in m["docs"][2]
        assert sorted(os.listdir(dest)) == ["01_Test_Measures.pdf", "07_Test_Plan.pdf", "compliance.json"]

    def test_reinstall_replaces_a_draft_by_the_signed_file_and_removes_the_old_one(self, tmp_path):
        dest = tmp_path / "dest"
        C.install(str(_src(tmp_path)), str(dest))
        src = tmp_path / "src"
        (src / "01_Test_Measures_signed.pdf").write_bytes(PDF + b"signed")
        m = json.loads((src / "compliance.json").read_text())
        m["docs"][0].update(status="signed", version="v1.0", file="01_Test_Measures_signed.pdf")
        (src / "compliance.json").write_text(json.dumps(m))
        r = C.install(str(src), str(dest))
        assert r["removed"] == ["01_Test_Measures.pdf"]
        assert C.entry(C.load(str(dest)), "toms")["status"] == "signed"

    @pytest.mark.parametrize("bad, msg", [
        ({"schema": 2, "docs": []}, "unknown schema"),
        ({"schema": 1, "docs": [{"id": "Bad Id"}]}, "bad or repeated id"),
        ({"schema": 1, "docs": [{"id": "a1", "title_en": "x", "title_es": "x", "ref": "x", "version": "x", "date": "4 Dec", "status": "draft"}]}, "date must be"),
        ({"schema": 1, "docs": [{"id": "a1", "title_en": "x", "title_es": "x", "ref": "x", "version": "x", "date": "2026-12-04", "status": "public"}]}, "status must be"),
        ({"schema": 1, "docs": [{"id": "a1", "title_en": "x", "title_es": "x", "ref": "x", "version": "x", "date": "2026-12-04", "status": "draft", "file": "../x.pdf"}]}, "needs a .pdf file name"),
        ({"schema": 1, "docs": [{"id": "a1", "title_en": "x", "title_es": "x", "ref": "x", "version": "x", "date": "2026-12-04", "status": "internal", "file": "x.pdf"}]}, "listed without a file"),
        ({"schema": 1, "docs": [{"id": "a1", "title_en": "", "title_es": "x", "ref": "x", "version": "x", "date": "2026-12-04", "status": "internal"}]}, "title_en missing"),
    ])
    def test_validation(self, bad, msg):
        with pytest.raises(ValueError, match=msg):
            C.validate(bad, need_hash=False)

    def test_a_listed_file_that_is_not_a_pdf_is_refused(self, tmp_path):
        src = _src(tmp_path)
        (src / "01_Test_Measures.pdf").write_bytes(b"MZ not a pdf")
        with pytest.raises(ValueError, match="is not a PDF"):
            C.install(str(src), str(tmp_path / "dest"))
        assert not (tmp_path / "dest" / "compliance.json").exists()

    def test_a_broken_manifest_shows_nothing_rather_than_half(self, tmp_path):
        dest = tmp_path / "dest"
        dest.mkdir()
        (dest / "compliance.json").write_text("{not json")
        assert C.load(str(dest)) is None

    def test_servable_only_with_matching_hash(self, tmp_path):
        dest = tmp_path / "dest"
        C.install(str(_src(tmp_path)), str(dest))
        data = C.load(str(dest))
        assert C.servable(str(dest), C.entry(data, "toms")).endswith("01_Test_Measures.pdf")
        assert C.servable(str(dest), C.entry(data, "risk")) is None
        assert C.servable(str(dest), None) is None
        (dest / "01_Test_Measures.pdf").write_bytes(PDF + b"tampered")
        assert C.servable(str(dest), C.entry(data, "toms")) is None


flask = pytest.importorskip("flask")
from tests.unit.test_v345_lighting import env   # noqa: E402,F401  (fixture re-used)
from tests.unit.test_prologis_app import sign_in   # noqa: E402


class TestPage:
    def _publish(self, mod, tmp_path):
        C.install(str(_src(tmp_path)), mod.COMPLIANCE_DIR)

    def test_signed_out_sees_nothing(self, env, tmp_path):
        mod, _, tmp = env
        self._publish(mod, tmp_path)
        cl = mod.app.test_client()
        assert cl.get("/security/compliance/toms").status_code in (302, 401, 403)
        assert cl.get("/security/").status_code in (302, 401, 403)

    def test_page_lists_all_and_links_only_downloadable(self, env, tmp_path):
        mod, pws, tmp = env
        self._publish(mod, tmp_path)
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        h = cl.get("/security/").get_data(as_text=True)
        assert "ARGIA compliance documents" in h
        for t in ("Measures", "Plan", "Risk register", "Privacy notice"):
            assert t in h
        assert 'href="/security/compliance/toms"' in h and 'href="/security/compliance/bcdr"' in h
        assert "/security/compliance/risk" not in h and "/security/compliance/privacy" not in h
        assert "Draft, awaiting signature" in h and "Internal: available to Prologis on request" in h and "In preparation" in h
        assert chr(0x2014) not in h and chr(0x2013) not in h
        assert 'href="/security/#compliance"' in cl.get("/docs/").get_data(as_text=True)

    def test_download_is_audited_and_not_cached(self, env, tmp_path):
        mod, pws, tmp = env
        self._publish(mod, tmp_path)
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        r = cl.get("/security/compliance/toms")
        assert r.status_code == 200 and r.data == PDF and r.mimetype == "application/pdf"
        assert r.headers["Cache-Control"] == "private, no-store" and r.headers["Content-Disposition"].startswith("inline")
        assert cl.get("/security/compliance/toms?dl=1").headers["Content-Disposition"].startswith("attachment")
        from argia.prologis import store as S
        c = S.connect(os.environ["ARGIA_PL_DB"])
        assert c.execute("SELECT COUNT(*) FROM audit WHERE action='compliance_download' AND target='01_Test_Measures.pdf'").fetchone()[0] == 2
        c.close()

    def test_internal_unknown_and_tampered_are_404(self, env, tmp_path):
        mod, pws, tmp = env
        self._publish(mod, tmp_path)
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        assert cl.get("/security/compliance/risk").status_code == 404
        assert cl.get("/security/compliance/nothing").status_code == 404
        pathlib.Path(mod.COMPLIANCE_DIR, "07_Test_Plan.pdf").write_bytes(b"%PDF-1.4 changed")
        assert cl.get("/security/compliance/bcdr").status_code == 404

    def test_no_file_on_this_instance_no_section(self, env):
        """The same app runs the Irritec and MRP platforms: without a compliance file there is no section at all."""
        mod, pws, tmp = env
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        assert "compliance" not in cl.get("/security/").get_data(as_text=True).lower()


# ------------------------------------------------------------------ weekly review: unencrypted copies of the store
sys.path.insert(0, str(V2 / "scripts"))
import security_review as SR   # noqa: E402


class TestPlainCopies:
    def test_found_outside_the_volume_only(self, tmp_path):
        vault = tmp_path / "opt" / "prologis"
        (vault / "sub").mkdir(parents=True)
        (vault / "prologis.db").write_bytes(b"x")
        (vault / "sub" / "prologis.db").write_bytes(b"x")
        attic = tmp_path / "root" / "argia_attic" / "v412_before"
        attic.mkdir(parents=True)
        (attic / "prologis.db").write_bytes(b"x")
        (attic / "registry.json").write_text("{}")
        (tmp_path / "root" / "prologis.db.bak-v356").write_bytes(b"x")        # v420: the name found on pio06 the review missed
        (tmp_path / "root" / "notprologis.db").write_bytes(b"x")
        (tmp_path / "opt" / "prologis_lighting_docs").mkdir()
        (tmp_path / "opt" / "prologis_lighting_docs" / "prologis.db-wal").write_bytes(b"x")
        (tmp_path / "root" / ".venv").mkdir()
        (tmp_path / "root" / ".venv" / "prologis.db").write_bytes(b"x")
        got = SR.plain_copies(roots=(str(tmp_path / "root"), str(tmp_path / "opt")), skip=(str(vault),))
        assert got == sorted([str(attic / "prologis.db"), str(tmp_path / "opt" / "prologis_lighting_docs" / "prologis.db-wal"),
                              str(tmp_path / "root" / "prologis.db.bak-v356")])

    def test_reported_as_a_point(self):
        auth0 = {"ssh_ok": [], "ssh_failed": 0, "ssh_failed_top": {}, "sudo": []}
        scan = {"date": "d", "rc": 0, "infected": [], "scanned_files": 1}
        vault = "initialised: yes, open: yes, mounted: yes"
        text, att = SR.build_report("w", "p", {}, auth0, {}, scan, vault, set(), ["/root/argia_attic/v412_before/prologis.db"])
        assert att == ["1 unencrypted copy(ies) of the Prologis database outside the encrypted volume - move them into it"]
        assert "  /root/argia_attic/v412_before/prologis.db" in text
        _, att = SR.build_report("w", "p", {}, auth0, {}, scan, vault, set(), [])
        assert att == []
