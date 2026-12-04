"""v415 - the Prologis lighting (LED) project documents live on Google Drive, not on the server (Tomasz, 8 Nov 2026: "I would
rather keep only code on server and any backups, documents, files, databases on google drive"; 4 Dec 2026: "do the next
step" after the encrypted volume left the 4.5 GB of LED documents outside it).

* scripts/lighting_docs_to_drive.py copies every file under lighting/docs/ into the shared drive ARGIA_MONT_ARCHIVE, folder
  "Prologis lighting documents" (same sub-folders), checks Drive's md5 against the local file and records each copy in
  lighting/docs_drive.json: {"schema": 1, "files": {"<path under docs/>": {"id", "md5", "size"}}}. With --delete-local it
  then removes the server copies whose Drive copy is verified.
* The portal serves a document from the server when the file is there, otherwise streams it from Drive (read-only scope),
  so links and the audit log stay the same. Users still need no Google account.

Pure functions plus one small fetcher; the Drive client for uploads lives in the script.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Callable, Dict, Iterator, List, Optional, Tuple

MAP_NAME = "docs_drive.json"
SKIP_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}           # Windows / macOS folder junk: never copied
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
_MD5_RE = re.compile(r"^[0-9a-f]{32}$")
_CACHE: Dict = {"path": None, "mtime": None, "map": {}}


def valid_rel(rel: str) -> bool:
    """A path under docs/: relative, forward slashes, no '..' part, no control characters."""
    return (bool(rel) and not rel.startswith("/") and "\\" not in rel and ".." not in rel.split("/")
            and not any(ord(ch) < 32 for ch in rel))


def parse_map(d: dict) -> Dict[str, Dict]:
    """Validated {path: {id, md5, size}}; a wrong schema raises, a bad entry is left out."""
    if not isinstance(d, dict) or d.get("schema") != 1 or not isinstance(d.get("files"), dict):
        raise ValueError("docs_drive.json: unknown schema")
    out = {}
    for rel, e in d["files"].items():
        if not isinstance(e, dict) or not valid_rel(rel):
            continue
        fid, md5 = str(e.get("id", "")), str(e.get("md5", ""))
        if _ID_RE.match(fid) and _MD5_RE.match(md5):
            out[rel] = {"id": fid, "md5": md5, "size": int(e.get("size") or 0)}
    return out


def load_map(light_dir: str) -> Dict[str, Dict]:
    """The Drive copies, re-read when the file changes; a broken file keeps the last good map, no file = empty."""
    path = os.path.join(light_dir, MAP_NAME)
    try:
        mt = os.path.getmtime(path)
    except OSError:
        _CACHE.update(path=path, mtime=None, map={})
        return {}
    if _CACHE["path"] != path or _CACHE["mtime"] != mt:
        try:
            with open(path, encoding="utf-8") as fh:
                m = parse_map(json.load(fh))
            _CACHE.update(path=path, mtime=mt, map=m)
        except (OSError, ValueError, TypeError) as ex:
            _CACHE.update(path=path, mtime=mt)
            print(f"{MAP_NAME} not loaded: {ex}")
    return _CACHE["map"]


def save_map(light_dir: str, mapping: Dict[str, Dict]) -> None:
    """Atomic write (temp file + rename), sorted for stable diffs."""
    path = os.path.join(light_dir, MAP_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"schema": 1, "files": {k: mapping[k] for k in sorted(mapping)}}, fh, ensure_ascii=False, indent=0)
    os.replace(tmp, path)


def local_files(base: str) -> Dict[str, int]:
    """{path under base: size} of every regular file (links followed: docs/ may be a link), folder junk left out."""
    out = {}
    for root, _dirs, files in os.walk(base, followlinks=True):
        for n in files:
            if n.lower() in SKIP_NAMES:
                continue
            full = os.path.join(root, n)
            if os.path.isfile(full):
                out[os.path.relpath(full, base).replace(os.sep, "/")] = os.path.getsize(full)
    return out


def md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan_uploads(local: Dict[str, int], mapping: Dict[str, Dict]) -> List[str]:
    """Paths to copy: not on Drive yet, or the local size differs from the recorded copy (a newer version)."""
    return sorted(rel for rel, size in local.items() if rel not in mapping or mapping[rel]["size"] != size)


def drive_name(rel: str) -> Tuple[List[str], str]:
    """'a/b/c.pdf' -> (['a', 'b'], 'c.pdf')."""
    parts = rel.split("/")
    return parts[:-1], parts[-1]


# ------------------------------------------------------------------ serving
CHUNK = 256 * 1024
DRIVE_READONLY = ["https://www.googleapis.com/auth/drive.readonly"]


def credentials_file() -> str:
    return os.environ.get("ARGIA_GOOGLE_CREDENTIALS_FILE", "/root/.googlecredentials.json")


def fetch(file_id: str, session_factory: Optional[Callable] = None) -> Tuple[Iterator[bytes], Optional[int]]:
    """Stream one Drive file (read-only scope). Returns (chunks, length). Raises on any HTTP or credential problem."""
    if not _ID_RE.match(file_id):
        raise ValueError("bad Drive file id")
    if session_factory is None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(credentials_file(), scopes=DRIVE_READONLY)
        session = AuthorizedSession(creds)
    else:
        session = session_factory()
    r = session.get(f"https://www.googleapis.com/drive/v3/files/{file_id}",
                    params={"alt": "media", "supportsAllDrives": "true"}, stream=True, timeout=60)
    if r.status_code != 200:
        r.close()
        raise RuntimeError(f"Drive answered HTTP {r.status_code}")
    length = r.headers.get("Content-Length")

    def chunks() -> Iterator[bytes]:
        try:
            for c in r.iter_content(CHUNK):
                if c:
                    yield c
        finally:
            r.close()
    return chunks(), int(length) if length and length.isdigit() else None
