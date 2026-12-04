"""Copy the Prologis lighting (LED) project documents from the server to Google Drive (v415).

Tomasz, 4 Dec 2026: "do the next step" - the LED documents (4.5 GB) leave the server for the shared drive
ARGIA_MONT_ARCHIVE, folder "Prologis lighting documents" (same sub-folders as lighting/docs/ on the server).

  run_job.sh lighting-drive lighting_docs_to_drive.py                 # plan only (default)
  run_job.sh lighting-drive lighting_docs_to_drive.py --apply         # copy, verify, record in docs_drive.json
  run_job.sh lighting-drive lighting_docs_to_drive.py --apply --delete-local
                                                                      # ... then delete the verified server copies

Rules:
* every copy is checked: Drive's md5 and size must equal the local file's, else the copy is trashed and the file stays
  unmapped (and is never deleted locally);
* resumable: a file already in its Drive folder with the same name and md5 is recorded, not uploaded again;
  lighting/docs_drive.json is saved every 25 files;
* --delete-local deletes a server copy only when the local md5 equals the recorded one AND Drive still reports that
  md5 and size for the file id (one metadata call per file); folders are kept;
* folder junk (desktop.ini, Thumbs.db) is never copied.

The planning and the verification are in argia/prologis/drive_docs.py (pure, tested); the store is injectable.
"""
from __future__ import annotations

import argparse
import mimetypes
import os
import sys
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from argia.prologis import drive_docs as DD  # noqa: E402

LIGHT_DIR = os.environ.get("ARGIA_PL_LIGHTING_DIR", "/opt/argia/prologis/lighting")
DRIVE_NAME = os.environ.get("ARGIA_LIGHTING_DRIVE_NAME", "ARGIA_MONT_ARCHIVE")
ROOT_FOLDER = os.environ.get("ARGIA_LIGHTING_DRIVE_FOLDER", "Prologis lighting documents")
SAVE_EVERY = 25


class DriveStore:
    """The few Drive calls the job needs (shared drive; the robot account has no quota of its own)."""

    def __init__(self, svc):
        self.svc = svc

    def drive_id(self, name: str) -> str:
        ds = self.svc.drives().list(pageSize=100, fields="drives(id,name)").execute().get("drives", [])
        hit = [d["id"] for d in ds if d["name"] == name]
        if not hit:
            raise RuntimeError(f"shared drive {name!r} not visible to the robot account")
        return hit[0]

    def folder(self, parent: str, name: str, drive: str) -> str:
        q = (f"name = '{_q(name)}' and '{parent}' in parents and trashed = false "
             "and mimeType = 'application/vnd.google-apps.folder'")
        fs = self.svc.files().list(q=q, fields="files(id)", corpora="drive", driveId=drive,
                                   supportsAllDrives=True, includeItemsFromAllDrives=True).execute().get("files", [])
        if fs:
            return fs[0]["id"]
        return self.svc.files().create(body={"name": name, "parents": [parent], "mimeType": "application/vnd.google-apps.folder"},
                                       fields="id", supportsAllDrives=True).execute()["id"]

    def find(self, parent: str, name: str, drive: str) -> List[dict]:
        q = f"name = '{_q(name)}' and '{parent}' in parents and trashed = false"
        return self.svc.files().list(q=q, fields="files(id,md5Checksum,size)", corpora="drive", driveId=drive,
                                     supportsAllDrives=True, includeItemsFromAllDrives=True).execute().get("files", [])

    def upload(self, parent: str, name: str, path: str) -> dict:
        from googleapiclient.http import MediaFileUpload
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        media = MediaFileUpload(path, mimetype=mime, resumable=True, chunksize=16 << 20)
        return self.svc.files().create(body={"name": name, "parents": [parent]}, media_body=media,
                                       fields="id,md5Checksum,size", supportsAllDrives=True).execute()

    def meta(self, fid: str) -> dict:
        return self.svc.files().get(fileId=fid, fields="id,md5Checksum,size,trashed", supportsAllDrives=True).execute()

    def trash(self, fid: str) -> None:
        self.svc.files().update(fileId=fid, body={"trashed": True}, supportsAllDrives=True).execute()


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def copy_all(store, light_dir: str, apply: bool, log=print) -> Dict:
    """Upload what is missing or changed; returns counters. Plan only unless apply."""
    base = os.path.join(light_dir, "docs")
    local = DD.local_files(base)
    mapping = dict(DD.load_map(light_dir))
    todo = DD.plan_uploads(local, mapping)
    res = {"local": len(local), "mapped": len(mapping), "todo": len(todo), "todo_bytes": sum(local[r] for r in todo),
           "uploaded": 0, "reused": 0, "errors": []}
    log(f"plan: {len(local)} local files, {len(mapping)} already on Drive, {len(todo)} to copy ({res['todo_bytes'] / 1e9:.2f} GB)")
    if not apply or not todo:
        return res
    drive = store.drive_id(DRIVE_NAME)
    root = store.folder(drive, ROOT_FOLDER, drive)
    folders: Dict[str, str] = {"": root}

    def folder_of(parts: List[str]) -> str:
        key = ""
        for p in parts:
            nk = f"{key}/{p}" if key else p
            if nk not in folders:
                folders[nk] = store.folder(folders[key], p, drive)
            key = nk
        return folders[key]

    done = 0
    for rel in todo:
        path = os.path.join(base, rel)
        try:
            md5, size = DD.md5_file(path), os.path.getsize(path)
            parts, name = DD.drive_name(rel)
            parent = folder_of(parts)
            same = [f for f in store.find(parent, name, drive) if f.get("md5Checksum") == md5 and int(f.get("size") or -1) == size]
            if same:
                mapping[rel] = {"id": same[0]["id"], "md5": md5, "size": size}
                res["reused"] += 1
            else:
                up = store.upload(parent, name, path)
                if up.get("md5Checksum") != md5 or int(up.get("size") or -1) != size:
                    store.trash(up["id"])
                    raise RuntimeError(f"Drive copy differs (md5 {up.get('md5Checksum')} vs {md5}) - trashed")
                mapping[rel] = {"id": up["id"], "md5": md5, "size": size}
                res["uploaded"] += 1
        except Exception as ex:                                    # one bad file never stops the others
            res["errors"].append(f"{rel}: {ex}")
            log(f"ERROR {rel}: {ex}")
        done += 1
        if done % SAVE_EVERY == 0:
            DD.save_map(light_dir, mapping)
            log(f"{done}/{len(todo)} done ({res['uploaded']} uploaded, {res['reused']} already there, {len(res['errors'])} errors)")
    DD.save_map(light_dir, mapping)
    res["mapped"] = len(mapping)
    log(f"copied: {res['uploaded']} uploaded, {res['reused']} already there, {len(res['errors'])} errors; {len(mapping)} on Drive")
    return res


def delete_local(store, light_dir: str, log=print) -> Dict:
    """Delete server copies whose Drive copy is verified (local md5 = recorded md5 = Drive md5, same size, not trashed)."""
    base = os.path.join(light_dir, "docs")
    mapping = DD.load_map(light_dir)
    res = {"deleted": 0, "deleted_bytes": 0, "kept": []}
    for rel, size in sorted(DD.local_files(base).items()):
        e = mapping.get(rel)
        path = os.path.join(base, rel)
        why = None
        if not e:
            why = "not on Drive"
        elif e["size"] != size or DD.md5_file(path) != e["md5"]:
            why = "local file differs from the Drive copy"
        else:
            try:
                m = store.meta(e["id"])
                if m.get("trashed") or m.get("md5Checksum") != e["md5"] or int(m.get("size") or -1) != size:
                    why = "Drive copy missing or different"
            except Exception as ex:
                why = f"Drive check failed: {ex}"
        if why:
            res["kept"].append(f"{rel}: {why}")
            continue
        os.remove(path)
        res["deleted"] += 1
        res["deleted_bytes"] += size
    log(f"deleted {res['deleted']} server copies ({res['deleted_bytes'] / 1e9:.2f} GB); kept {len(res['kept'])}")
    for k in res["kept"][:20]:
        log(f"kept {k}")
    return res


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="copy (default: plan only)")
    ap.add_argument("--delete-local", action="store_true", help="after copying, delete the verified server copies")
    a = ap.parse_args(argv)
    if a.delete_local and not a.apply:
        ap.error("--delete-local needs --apply")
    store = None
    if a.apply:
        from argia.core.drive import DriveClient
        store = DriveStore(DriveClient()._svc)
    res = copy_all(store, LIGHT_DIR, a.apply)
    if a.delete_local:
        if res["errors"]:
            print("not deleting anything: the copy had errors")
            return 1
        delete_local(store, LIGHT_DIR)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
