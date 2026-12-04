"""v415 - the LED project documents move from the server to Google Drive (Tomasz, 4 Dec 2026: "do the next step").

The copy job puts every file under lighting/docs/ on the shared drive, checks Drive's md5, records the copies in
lighting/docs_drive.json and only then may delete the server copies; the portal serves a document from the server
when it is there, otherwise streams it from Drive. All data invented (public repo).
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import time

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2))
sys.path.insert(0, str(V2 / "scripts"))

from argia.prologis import drive_docs as DD          # noqa: E402
import lighting_docs_to_drive as JOB                 # noqa: E402

FID = "1AbCdEfGhIjKlMnOpQrStUv"


def md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


# ------------------------------------------------------------------ pure
class TestPure:
    @pytest.mark.parametrize("rel, ok", [("a/b.pdf", True), ("x.pdf", True), ("../x", False), ("/etc/passwd", False),
                                         ("a/../../x", False), ("a\\b.pdf", False), ("", False), ("a/\x01.pdf", False)])
    def test_valid_rel(self, rel, ok):
        assert DD.valid_rel(rel) is ok

    def test_parse_map_keeps_good_entries_only(self):
        m = DD.parse_map({"schema": 1, "files": {
            "a/x.pdf": {"id": FID, "md5": "0" * 32, "size": 5},
            "../y.pdf": {"id": FID, "md5": "0" * 32, "size": 5},
            "a/z.pdf": {"id": "bad id!", "md5": "0" * 32, "size": 5},
            "a/w.pdf": {"id": FID, "md5": "nothex", "size": 5}}})
        assert list(m) == ["a/x.pdf"]

    @pytest.mark.parametrize("d", [{"schema": 2, "files": {}}, {"files": {}}, [], {"schema": 1, "files": []}])
    def test_parse_map_wrong_schema_raises(self, d):
        with pytest.raises(ValueError):
            DD.parse_map(d)

    def test_plan_uploads(self):
        mapping = {"a.pdf": {"id": FID, "md5": "0" * 32, "size": 10}, "b.pdf": {"id": FID, "md5": "0" * 32, "size": 10}}
        assert DD.plan_uploads({"a.pdf": 10, "b.pdf": 11, "c.pdf": 3}, mapping) == ["b.pdf", "c.pdf"]

    def test_local_files_skips_folder_junk_and_follows_a_link(self, tmp_path):
        real = tmp_path / "real" / "1_DELIVERED"
        real.mkdir(parents=True)
        (real / "x.pdf").write_bytes(b"%PDF x")
        (real / "desktop.ini").write_text("junk")
        (real / "Thumbs.db").write_bytes(b"junk")
        try:
            (tmp_path / "docs").symlink_to(tmp_path / "real")
        except OSError:
            pytest.skip("symlinks not allowed here")
        assert DD.local_files(str(tmp_path / "docs")) == {"1_DELIVERED/x.pdf": 6}

    def test_map_roundtrip_and_broken_file_keeps_last_good(self, tmp_path):
        DD.save_map(str(tmp_path), {"a/x.pdf": {"id": FID, "md5": "1" * 32, "size": 3}})
        assert DD.load_map(str(tmp_path))["a/x.pdf"]["id"] == FID
        p = tmp_path / DD.MAP_NAME
        p.write_text("{broken", encoding="utf-8")
        os.utime(p, (time.time() + 5, time.time() + 5))
        assert DD.load_map(str(tmp_path))["a/x.pdf"]["id"] == FID

    def test_fetch_streams_and_refuses_errors(self):
        class R:
            def __init__(self, code, body=b""):
                self.status_code, self.headers, self.body, self.closed = code, {"Content-Length": str(len(body))}, body, False

            def iter_content(self, n):
                yield self.body[:3]
                yield self.body[3:]

            def close(self):
                self.closed = True

        class Sess:
            def __init__(self, r):
                self.r, self.calls = r, []

            def get(self, url, params=None, stream=False, timeout=None):
                self.calls.append((url, params))
                return self.r
        ok = Sess(R(200, b"%PDF-1.4 x"))
        chunks, n = DD.fetch(FID, session_factory=lambda: ok)
        assert b"".join(chunks) == b"%PDF-1.4 x" and n == 10 and ok.r.closed
        assert ok.calls[0][1] == {"alt": "media", "supportsAllDrives": "true"}
        with pytest.raises(RuntimeError):
            DD.fetch(FID, session_factory=lambda: Sess(R(404)))
        with pytest.raises(ValueError):
            DD.fetch("../x", session_factory=lambda: ok)


# ------------------------------------------------------------------ the copy job
class FakeStore:
    """In-memory shared drive: folders and files by id."""

    def __init__(self, corrupt=()):
        self.items, self.n, self.corrupt, self.uploads = {}, 0, set(corrupt), 0

    def _new(self, **kw):
        self.n += 1
        fid = f"F{self.n:012d}abc"
        self.items[fid] = dict(kw, trashed=False)
        return fid

    def drive_id(self, name):
        return "DRIVE00000001"

    def folder(self, parent, name, drive):
        for fid, it in self.items.items():
            if it.get("folder") and it["parent"] == parent and it["name"] == name:
                return fid
        return self._new(folder=True, parent=parent, name=name)

    def find(self, parent, name, drive):
        return [{"id": fid, "md5Checksum": it["md5"], "size": str(it["size"])} for fid, it in self.items.items()
                if not it.get("folder") and not it["trashed"] and it["parent"] == parent and it["name"] == name]

    def upload(self, parent, name, path):
        self.uploads += 1
        data = open(path, "rb").read()
        if name in self.corrupt:
            data = data + b"!"
        fid = self._new(parent=parent, name=name, md5=md5(data), size=len(data))
        return {"id": fid, "md5Checksum": md5(data), "size": str(len(data))}

    def meta(self, fid):
        it = self.items[fid]
        return {"id": fid, "md5Checksum": it["md5"], "size": str(it["size"]), "trashed": it["trashed"]}

    def trash(self, fid):
        self.items[fid]["trashed"] = True


def _tree(tmp):
    d = tmp / "lighting" / "docs" / "1_DELIVERED" / "Mexico City" / "MXC09901 Parque Uno [P001]"
    d.mkdir(parents=True)
    (d / "MXC09901_1-AUDIT.pdf").write_bytes(b"%PDF audit")
    (d / "MXC09901_4-WO.xlsx").write_bytes(b"PK wo")
    (tmp / "lighting" / "docs" / "desktop.ini").write_text("junk")
    return str(tmp / "lighting")


class TestJob:
    def test_plan_only_writes_nothing(self, tmp_path):
        ld = _tree(tmp_path)
        res = JOB.copy_all(None, ld, apply=False, log=lambda *a: None)
        assert res["todo"] == 2 and not (tmp_path / "lighting" / DD.MAP_NAME).exists()

    def test_copy_verify_record_then_rerun_does_nothing(self, tmp_path):
        ld = _tree(tmp_path)
        st = FakeStore()
        res = JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        assert res["uploaded"] == 2 and not res["errors"]
        m = DD.load_map(ld)
        rel = "1_DELIVERED/Mexico City/MXC09901 Parque Uno [P001]/MXC09901_1-AUDIT.pdf"
        assert m[rel]["md5"] == md5(b"%PDF audit") and m[rel]["size"] == 10
        folder = st.items[m[rel]["id"]]["parent"]
        assert st.items[folder]["name"] == "MXC09901 Parque Uno [P001]"                         # same sub-folders as on the server
        res2 = JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        assert res2["todo"] == 0 and st.uploads == 2

    def test_a_copy_that_differs_is_trashed_and_never_mapped(self, tmp_path):
        ld = _tree(tmp_path)
        st = FakeStore(corrupt={"MXC09901_4-WO.xlsx"})
        res = JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        assert res["uploaded"] == 1 and len(res["errors"]) == 1
        assert not any(k.endswith("WO.xlsx") for k in DD.load_map(ld))
        assert sum(1 for it in st.items.values() if it.get("trashed")) == 1

    def test_resume_reuses_a_copy_already_on_drive(self, tmp_path):
        ld = _tree(tmp_path)
        st = FakeStore()
        JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        os.remove(os.path.join(ld, DD.MAP_NAME))                     # the map was lost (crash before saving)
        DD._CACHE.update(path=None, mtime=None, map={})
        res = JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        assert res["reused"] == 2 and res["uploaded"] == 0 and st.uploads == 2

    def test_delete_local_only_what_is_verified(self, tmp_path):
        ld = _tree(tmp_path)
        st = FakeStore()
        JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        m = DD.load_map(ld)
        wo = next(k for k in m if k.endswith("WO.xlsx"))
        st.trash(m[wo]["id"])                                         # someone trashed the Drive copy
        res = JOB.delete_local(st, ld, log=lambda *a: None)
        assert res["deleted"] == 1 and len(res["kept"]) == 1 and "Drive copy missing" in res["kept"][0]
        docs = pathlib.Path(ld) / "docs"
        assert not (docs / next(k for k in m if k.endswith("AUDIT.pdf"))).exists()
        assert (docs / wo).exists() and (docs / "desktop.ini").exists()

    def test_delete_local_keeps_a_changed_file(self, tmp_path):
        ld = _tree(tmp_path)
        st = FakeStore()
        JOB.copy_all(st, ld, apply=True, log=lambda *a: None)
        m = DD.load_map(ld)
        audit = pathlib.Path(ld) / "docs" / next(k for k in m if k.endswith("AUDIT.pdf"))
        audit.write_bytes(b"%PDF NEWX!")                              # same size, other content
        res = JOB.delete_local(st, ld, log=lambda *a: None)
        assert audit.exists() and res["deleted"] == 1 and "differs" in res["kept"][0]

    def test_cli_refuses_delete_without_apply(self):
        with pytest.raises(SystemExit):
            JOB.main(["--delete-local"])


# ------------------------------------------------------------------ the portal
flask = pytest.importorskip("flask")
from tests.unit.test_v345_lighting import env, sign_in   # noqa: E402,F401  (fixture re-used)
from tests.unit.test_v357_lighting_documents import FILES, REL, _docs   # noqa: E402


def _drive_only(tmp, files=FILES):
    """The documents are listed, the first one exists only on Drive."""
    _docs(tmp, files)
    os.remove(tmp / "lighting" / "docs" / (REL + "MXC09901_1-AUDIT_20220101_Acme.pdf"))
    DD.save_map(str(tmp / "lighting"), {REL + "MXC09901_1-AUDIT_20220101_Acme.pdf": {"id": FID, "md5": "2" * 32, "size": 16}})


class TestPortal:
    def test_a_moved_document_streams_from_drive(self, env, monkeypatch):
        mod, pws, tmp = env
        _drive_only(tmp)
        seen = []
        monkeypatch.setattr(mod.DDOCS, "fetch", lambda fid: (seen.append(fid) or (iter([b"%PDF-1.4 ", b"from drive"]), 19)))
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        r = cl.get("/lighting/p/1/doc/0")
        assert r.status_code == 200 and r.data == b"%PDF-1.4 from drive" and r.mimetype == "application/pdf" and seen == [FID]
        assert r.headers["Content-Disposition"].startswith("inline") and r.headers["Cache-Control"] == "private, no-store"
        r = cl.get("/lighting/p/1/doc/0?dl=1")
        assert r.headers["Content-Disposition"].startswith("attachment") and "MXC09901_1-AUDIT_20220101_Acme.pdf" in r.headers["Content-Disposition"]
        assert cl.get("/lighting/p/1/doc/1").data == b"PK\x03\x04 wo"                          # still on the server: served from there
        from argia.prologis import store as S
        c = S.connect(os.environ["ARGIA_PL_DB"])
        assert c.execute("SELECT COUNT(*) FROM audit WHERE action='lighting_doc' AND detail LIKE '%(Drive)'").fetchone()[0] == 2
        c.close()

    def test_not_on_server_and_not_on_drive_is_404(self, env, monkeypatch):
        mod, pws, tmp = env
        _drive_only(tmp)
        DD.save_map(str(tmp / "lighting"), {})
        monkeypatch.setattr(mod.DDOCS, "fetch", lambda fid: pytest.fail("must not call Drive"))
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        assert cl.get("/lighting/p/1/doc/0").status_code == 404

    def test_drive_down_is_a_clear_502(self, env, monkeypatch):
        mod, pws, tmp = env
        _drive_only(tmp)

        def boom(fid):
            raise RuntimeError("Drive answered HTTP 503")
        monkeypatch.setattr(mod.DDOCS, "fetch", boom)
        cl = sign_in(mod, "viewer", pws["viewer"], tmp)
        r = cl.get("/lighting/p/1/doc/0")
        assert r.status_code == 502 and "Google Drive" in r.get_data(as_text=True)

    def test_signed_out_never_reaches_drive(self, env, monkeypatch):
        mod, pws, tmp = env
        _drive_only(tmp)
        monkeypatch.setattr(mod.DDOCS, "fetch", lambda fid: pytest.fail("must not call Drive"))
        assert mod.app.test_client().get("/lighting/p/1/doc/0").status_code in (302, 401, 403)
