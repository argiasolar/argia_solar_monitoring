"""v419 - the compliance file on the platform (Tomasz, 4 Dec 2026: "keep a copy of all these documents online in the
prologis.argia.com.mx portal so anyone can see that it is there and is available"; signed-in users; internal documents
listed by title as available on request; drafts now, replaced by the signed versions later).

The files and their list live on the server only, in the platform's data folder (the encrypted volume):
  <data dir>/compliance/compliance.json   {"schema": 1, "updated": "YYYY-MM-DD", "docs": [entry, ...]}
  <data dir>/compliance/<file>.pdf
An entry: id, title_en, title_es, ref (contract reference), version, date (YYYY-MM-DD), status, and for a downloadable
status also file, size and sha256 (written by install()).

Status: "signed" and "draft" can be downloaded; "internal" (exists, given to Prologis on request) and "preparation" are
listed without a file. A download is served only when the file's SHA-256 still equals the recorded one.
Pure functions plus install(); the app and scripts/compliance_docs_install.py call them.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
from typing import Dict, List, Optional

MANIFEST = "compliance.json"
DOWNLOADABLE = ("signed", "draft")
STATUSES = ("signed", "draft", "internal", "preparation")
LABELS = {"signed": ("Signed", "Firmado"),
          "draft": ("Draft, awaiting signature", "Borrador, pendiente de firma"),
          "internal": ("Internal: available to Prologis on request", "Interno: disponible para Prologis a solicitud"),
          "preparation": ("In preparation", "En preparación")}
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.pdf$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CACHE: Dict = {"path": None, "mtime": None, "data": None}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(d: dict, need_hash: bool = True) -> List[Dict]:
    """The entries of a manifest, checked; raises ValueError with the first problem (pure)."""
    if not isinstance(d, dict) or d.get("schema") != 1 or not isinstance(d.get("docs"), list):
        raise ValueError("compliance.json: unknown schema")
    seen, out = set(), []
    for i, e in enumerate(d["docs"]):
        if not isinstance(e, dict):
            raise ValueError(f"entry {i}: not an object")
        did = str(e.get("id", ""))
        if not _ID.match(did) or did in seen:
            raise ValueError(f"entry {i}: bad or repeated id {did!r}")
        seen.add(did)
        for k in ("title_en", "title_es", "ref", "version"):
            if not str(e.get(k, "")).strip():
                raise ValueError(f"{did}: {k} missing")
        try:
            dt.date.fromisoformat(str(e.get("date", "")))
        except ValueError:
            raise ValueError(f"{did}: date must be YYYY-MM-DD") from None
        st = e.get("status")
        if st not in STATUSES:
            raise ValueError(f"{did}: status must be one of {', '.join(STATUSES)}")
        f = e.get("file") or ""
        if st in DOWNLOADABLE:
            if not _FILE.match(f):
                raise ValueError(f"{did}: a {st} document needs a .pdf file name (letters, digits, . _ -)")
            if need_hash and not _SHA.match(str(e.get("sha256", ""))):
                raise ValueError(f"{did}: sha256 missing")
        elif f:
            raise ValueError(f"{did}: a {st} document is listed without a file")
        out.append({**{k: str(e.get(k, "")) for k in ("id", "title_en", "title_es", "ref", "version", "date", "status", "file", "sha256")},
                    "size": int(e.get("size") or 0)})
    return out


def load(folder: str) -> Optional[Dict]:
    """{"updated", "docs"} from the server's compliance folder, re-read when the file changes; None if there is none or it
    is broken (the page then says the file is not published, never shows half a list)."""
    path = os.path.join(folder, MANIFEST)
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    if _CACHE["path"] != path or _CACHE["mtime"] != mt:
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
            data = {"updated": str(raw.get("updated", "")), "docs": validate(raw)}
        except (OSError, ValueError, TypeError) as ex:
            print(f"{MANIFEST} not loaded: {ex}")
            data = None
        _CACHE.update(path=path, mtime=mt, data=data)
    return _CACHE["data"]


def entry(data: Optional[Dict], doc_id: str) -> Optional[Dict]:
    for e in (data or {}).get("docs", []):
        if e["id"] == doc_id:
            return e
    return None


def servable(folder: str, e: Optional[Dict]) -> Optional[str]:
    """Path of the file to send, or None: downloadable status, file present, same SHA-256 as recorded."""
    if not e or e["status"] not in DOWNLOADABLE:
        return None
    path = os.path.join(folder, e["file"])
    if os.path.realpath(path) != os.path.join(os.path.realpath(folder), e["file"]) or not os.path.isfile(path):
        return None
    return path if sha256_file(path) == e["sha256"] else None


def install(src: str, dest: str, today: Optional[dt.date] = None) -> Dict:
    """Copy src/compliance.json and the PDFs it names into dest, recording size and SHA-256; files no longer listed are
    removed from dest. The manifest is written last and atomically, so the page never lists a file that is not there."""
    with open(os.path.join(src, MANIFEST), encoding="utf-8") as fh:
        raw = json.load(fh)
    docs = validate(raw, need_hash=False)
    os.makedirs(dest, mode=0o750, exist_ok=True)
    keep = set()
    for e in docs:
        if e["status"] not in DOWNLOADABLE:
            continue
        s = os.path.join(src, e["file"])
        with open(s, "rb") as fh:
            if fh.read(5) != b"%PDF-":
                raise ValueError(f"{e['id']}: {e['file']} is not a PDF")
        tmp = os.path.join(dest, "." + e["file"] + ".tmp")
        shutil.copyfile(s, tmp)
        os.chmod(tmp, 0o640)
        os.replace(tmp, os.path.join(dest, e["file"]))
        e["sha256"], e["size"] = sha256_file(os.path.join(dest, e["file"])), os.path.getsize(os.path.join(dest, e["file"]))
        keep.add(e["file"])
    removed = []
    for n in os.listdir(dest):
        if n.endswith(".pdf") and n not in keep:
            os.remove(os.path.join(dest, n))
            removed.append(n)
    out = {"schema": 1, "updated": (today or dt.date.today()).isoformat(),
           "docs": [{k: v for k, v in e.items() if v not in ("", 0) or k in ("id", "status")} for e in docs]}
    validate(out)
    tmp = os.path.join(dest, "." + MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o640)
    os.replace(tmp, os.path.join(dest, MANIFEST))
    return {"listed": len(docs), "files": len(keep), "removed": removed}
