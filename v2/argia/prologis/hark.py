"""v427 - the Hark (SolarEdge ONE Enterprise) reader of the Prologis platform.

Tomasz, 28 Dec 2026: read the plants about every 20 minutes, show Prologis weather, generation and performance at a
very high level, raise an alert when an issue lasts an hour, and "start presenting real data instead of demo".

What was proven against the live API that day:

* ``x-api-key`` header, 100 requests per 60 s (HTTP 429 above), gzip answers;
* lists page with ``pageNumber`` / ``pageSize`` (at most 100; other names are silently ignored);
* ``/v1/equipment/{id}/points/metrics?fromUtc&toUtc&pointId=a&pointId=b``: at most 20 points and 31 days per request,
  one value per minute, newest first. Points without data are simply missing from the answer.

Storage (SQLite, beside the platform's own store, so on the encrypted volume): 5-minute values, one packed array of
288 slots per device, point and day. Power, irradiance and the like keep the slot's mean; energy counters keep the
slot's last reading. A slot without a reading is NaN - never zero.

Every time is Mexico City time (UTC-6 all year), also for Ciudad Juarez and Reynosa: that is the platform's one clock
(its pages say so) and the one Hark shows. All plants are dark at Mexico City midnight, so a day's energy is the same
as with the plant's own clock.

The network is only in ``Client``; everything else is testable with invented data. The key is read from the
environment (HARK_API_KEY) and never logged. The site codes come from the server-only registry.
"""
from __future__ import annotations

import array
import datetime as dt
import gzip
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

BASE = "https://platform.harksys.com/public-api"
MX = dt.timedelta(hours=-6)
SLOT = 300                                   # seconds
SLOTS = 288
NAN = float("nan")
MAX_POINTS, MAX_DAYS, PAGE = 20, 31, 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS hk_dev (
  id INTEGER PRIMARY KEY, hark_id TEXT NOT NULL UNIQUE, code TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
  points TEXT NOT NULL DEFAULT '[]', kw_max REAL, tilt REAL, azimuth REAL, active INTEGER NOT NULL DEFAULT 1,
  last_ts INTEGER);
CREATE INDEX IF NOT EXISTS hk_dev_code ON hk_dev(code, kind);
CREATE TABLE IF NOT EXISTS hk_site (code TEXT PRIMARY KEY, hark_id TEXT NOT NULL, hark_name TEXT NOT NULL, mgmt TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS hk_slot (dev INTEGER NOT NULL, day TEXT NOT NULL, pt TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY (dev, day, pt));
CREATE TABLE IF NOT EXISTS hk_alarm (id TEXT PRIMARY KEY, code TEXT NOT NULL, device TEXT NOT NULL, rule TEXT NOT NULL,
  severity TEXT NOT NULL, opened_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hk_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pl_day (
  code TEXT NOT NULL, day TEXT NOT NULL, kwh REAL, irr REAL, irr_kind TEXT NOT NULL DEFAULT '', irr_check TEXT NOT NULL DEFAULT '',
  avail REAL, completeness REAL NOT NULL DEFAULT 0, limited REAL NOT NULL DEFAULT 0, temp_max REAL, temp_avg REAL,
  soiling REAL, meter_kwh REAL, inverters TEXT NOT NULL DEFAULT '[]', series BLOB, updated INTEGER NOT NULL, PRIMARY KEY (code, day));
CREATE TABLE IF NOT EXISTS pl_now (
  code TEXT PRIMARY KEY, last_ts INTEGER, kw REAL, irr REAL, temp REAL, humidity REAL, wind REAL, rain REAL,
  weather_ts INTEGER, down TEXT NOT NULL DEFAULT '[]', silent TEXT NOT NULL DEFAULT '[]', n_inv INTEGER NOT NULL DEFAULT 0,
  limit_pct REAL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pl_diag (code TEXT NOT NULL, day TEXT NOT NULL, mode TEXT NOT NULL DEFAULT '', facts TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (code, day));
"""

# the points the platform needs every 20 minutes, per kind of device (only those the device really has are asked for)
CORE = {
    "inverter": ("acActivePower", "acActiveEnergyExported", "dynamic_active_power_limit", "dc_power", "dcPower", "temperature", "temp"),
    "poa": ("irradiance",), "ghi": ("irradiance",), "sun": ("irradiance",),
    "weather": ("air_temperature", "relative_humidity", "wind_speed", "precipitation_intensity"),
    "gen_meter": ("activePower", "activeEnergyExported", "activeEnergyImported"),
}
# read once a day, for the day before
DAILY = {**CORE, "soiling": ("soiling_ratio",),
         "load_meter": ("activePower", "activeEnergyExported", "activeEnergyImported"),
         "client_meter": ("activePower", "activeEnergyExported", "activeEnergyImported")}
STRINGS = tuple(f"pv_{i}_current" for i in range(21))      # Huawei inverters only: read once a day as well


# ------------------------------------------------------------------ network
class HarkError(RuntimeError):
    pass


def _open(req: urllib.request.Request, timeout: float):
    """(status, headers, body) - an HTTP error status is an answer, not an exception."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


class Client:
    """Read-only client that stays under Hark's 100 requests a minute."""

    def __init__(self, key: str, base: str = "", pause: float = 0.66, opener: Callable = _open,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic, tries: int = 5):
        if not key:
            raise HarkError("no Hark API key (HARK_API_KEY)")
        self._key, self.base = key, (base or os.environ.get("HARK_BASE_URL") or BASE).rstrip("/")
        self.pause, self._open, self._sleep, self._clock, self.tries = pause, opener, sleep, clock, tries
        self._next = 0.0
        self.calls = 0

    def get(self, path: str, params: Sequence[Tuple[str, object]] = ()):
        url = self.base + path + ("?" + urllib.parse.urlencode(list(params)) if params else "")
        req = urllib.request.Request(url, headers={"x-api-key": self._key, "Accept": "application/json", "Accept-Encoding": "gzip"})
        why = ""
        for n in range(self.tries):
            wait = self._next - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._next = self._clock() + self.pause
            self.calls += 1
            try:
                status, head, body = self._open(req, 90)
            except (OSError, urllib.error.URLError) as e:         # network trouble: try again, slower each time
                why = type(e).__name__
                self._sleep(5 * (n + 1))
                continue
            head = {k.lower(): v for k, v in head.items()}
            if status == 200:
                if head.get("content-encoding") == "gzip":
                    body = gzip.decompress(body)
                try:
                    return json.loads(body)
                except ValueError:
                    why = "answer is not JSON"
                    continue
            why = f"HTTP {status}"
            if status == 429:
                try:
                    back = float(head.get("ratelimit-reset") or head.get("retry-after") or 20)
                except ValueError:
                    back = 20.0
                self._sleep(max(1.0, min(65.0, back)))
            elif status >= 500:
                self._sleep(5 * (n + 1))
            else:
                break                                             # 400 / 401 / 403 / 404: asking again changes nothing
        raise HarkError(f"GET {path}: {why}")

    def pages(self, path: str, params: Sequence[Tuple[str, object]] = ()) -> List[dict]:
        out: List[dict] = []
        seen = set()
        for n in range(1, 200):
            j = self.get(path, [*params, ("pageNumber", n), ("pageSize", PAGE)])
            rows = j.get("items", []) if isinstance(j, dict) else j
            new = [r for r in rows if r.get("id") not in seen]
            seen.update(r.get("id") for r in new)
            out += new
            if len(rows) < PAGE or not new:                       # short page, or the same page again
                break
        return out

    def points(self, hark_id: str) -> List[str]:
        j = self.get(f"/v1/equipment/{hark_id}/points")
        return [p["id"] for p in (j if isinstance(j, list) else j.get("items", []))]

    def series(self, hark_id: str, points: Sequence[str], a: int, b: int) -> Dict[str, List[Tuple[int, float]]]:
        """{point: [(epoch, value), ...]} oldest first; only numbers."""
        out: Dict[str, List[Tuple[int, float]]] = {}
        for i in range(0, len(points), MAX_POINTS):
            q = [("fromUtc", _iso(a)), ("toUtc", _iso(b))] + [("pointId", p) for p in points[i:i + MAX_POINTS]]
            j = self.get(f"/v1/equipment/{hark_id}/points/metrics", q)
            for s in (j if isinstance(j, list) else j.get("data", [])):
                rows = [(_epoch(x["ts"]), float(x["v"])) for x in (s.get("data") or [])
                        if isinstance(x.get("v"), (int, float)) and not isinstance(x.get("v"), bool)]
                out[s.get("pointId", "")] = sorted(rows)
        return out


def _iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(s: str) -> int:
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return int((d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp())


# ------------------------------------------------------------------ time (pure)
def day_start(day: dt.date) -> int:
    """Epoch of Mexico City midnight."""
    return int((dt.datetime.combine(day, dt.time(), dt.timezone.utc) - MX).timestamp())


def mx_day(ts: float) -> dt.date:
    return (dt.datetime.fromtimestamp(ts, dt.timezone.utc) + MX).date()


def slot_hhmm(i: int) -> str:
    return f"{i * 5 // 60:02d}:{i * 5 % 60:02d}"


# ------------------------------------------------------------------ what a device is (pure)
_INV = re.compile(r"^(leader inverter|inverter[_ ]?\d+)$", re.I)


def kind_of(name: str, tags: Sequence[str], tilt: Optional[float]) -> str:
    """'' = not used (arrays that repeat the inverters, demo and virtual devices, replaced '(old)' devices)."""
    n, u = name.strip(), name.strip().upper()
    if "(OLD)" in u or "DEMO" in u or u.startswith(("VIRTUAL", "TEST")):
        return ""
    if _INV.match(n):
        return "inverter"
    if re.match(r"^INVERTER_\d+_ALARMS$", u):
        return ""
    if u.startswith("PYRANOMETER"):
        if "POA" in u:
            return "poa"
        if "GHI" in u or tilt == 0:
            return "ghi"
        return "poa" if tilt else "sun"
    if u == "WEATHER_STATION":
        return "weather"
    if u == "DUST_IQ":
        return "soiling"
    if "GEN_METER" in u:
        return "gen_meter"
    if "CLIENT" in u:
        return "client_meter"
    if "LOAD_METER" in u or u.startswith("BILLING_METER"):
        return "load_meter"
    return ""


def match_code(hark_name: str, codes: Iterable[str]) -> str:
    """The registry code of a Hark site: the same code, or the code without Hark's '-1' suffix. '' = not ours."""
    n = hark_name.strip().upper()
    codes = set(codes)
    if n in codes:
        return n
    m = re.match(r"^(.*)-1$", n)
    return m.group(1) if m and m.group(1) in codes else ""


# ------------------------------------------------------------------ store
def connect(path: str, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        c = sqlite3.connect(f"file:{urllib.parse.quote(path)}?mode=ro", uri=True, timeout=20)
    else:
        c = sqlite3.connect(path, timeout=60)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
    c.row_factory = sqlite3.Row
    return c


def meta(c, key: str, default: str = "") -> str:
    r = c.execute("SELECT value FROM hk_meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(c, key: str, value) -> None:
    c.execute("INSERT OR REPLACE INTO hk_meta (key, value) VALUES (?,?)", (key, str(value)))
    c.commit()


def is_counter(pt: str) -> bool:
    return "energy" in pt.lower()


def pack(vals: Sequence[float], pt: str) -> bytes:
    return zlib.compress(array.array("d" if is_counter(pt) else "f", vals).tobytes(), 6)


def unpack(blob: Optional[bytes], pt: str) -> List[float]:
    if not blob:
        return [NAN] * SLOTS
    a = array.array("d" if is_counter(pt) else "f")
    a.frombytes(zlib.decompress(blob))
    return list(a)


def to_slots(rows: Sequence[Tuple[int, float]], counter: bool) -> Dict[Tuple[dt.date, int], float]:
    """{(day, slot): mean} - or the last reading of the slot for a counter. Pure."""
    acc: Dict[Tuple[dt.date, int], List[float]] = {}
    for ts, v in sorted(rows):
        if not math.isfinite(v):
            continue
        d = mx_day(ts)
        acc.setdefault((d, (ts - day_start(d)) // SLOT), []).append(v)
    return {k: (v[-1] if counter else sum(v) / len(v)) for k, v in acc.items()}


def put(c, dev: int, pt: str, slots: Dict[Tuple[dt.date, int], float]) -> List[dt.date]:
    """Merge slots into the stored days (a slot read again is replaced). The caller commits."""
    by: Dict[dt.date, Dict[int, float]] = {}
    for (d, i), v in slots.items():
        by.setdefault(d, {})[i] = v
    for d, m in by.items():
        r = c.execute("SELECT data FROM hk_slot WHERE dev=? AND day=? AND pt=?", (dev, d.isoformat(), pt)).fetchone()
        a = unpack(r[0] if r else None, pt)
        for i, v in m.items():
            a[i] = v
        c.execute("INSERT OR REPLACE INTO hk_slot (dev, day, pt, data) VALUES (?,?,?,?)", (dev, d.isoformat(), pt, pack(a, pt)))
    return sorted(by)


def get(c, dev: int, pt: str, day: dt.date) -> List[float]:
    r = c.execute("SELECT data FROM hk_slot WHERE dev=? AND day=? AND pt=?", (dev, day.isoformat(), pt)).fetchone()
    return unpack(r[0] if r else None, pt)


# ------------------------------------------------------------------ collecting
def inventory(c, api: Client, codes: Iterable[str], log: Callable[[str], None] = print) -> Dict[str, int]:
    """Sites and devices from Hark. A device that disappeared is kept, inactive: its history stays."""
    codes = list(codes)
    sites = {}
    mgmt = {}
    for s in api.pages("/v1/sites"):
        code = match_code(s.get("name", ""), codes)
        if not code:
            log(f"Hark site not on the platform: {s.get('name', '').strip()}")
            continue
        if code in sites.values():
            raise HarkError(f"two Hark sites for {code}")
        sites[s["id"]] = code
        em = (s.get("customMetadata") or {}).get("energyManagement") or ""
        mgmt[code] = em if isinstance(em, str) else json.dumps(em)
        c.execute("INSERT OR REPLACE INTO hk_site (code, hark_id, hark_name, mgmt) VALUES (?,?,?,?)",
                  (code, s["id"], s["name"].strip(), mgmt[code]))
    if not sites:
        raise HarkError("no Hark site matches the registry")
    seen = set()
    n = {}
    for e in api.pages("/v1/equipment"):
        code = sites.get(e.get("siteId"))
        md, cm = e.get("metadata") or {}, e.get("customMetadata") or {}
        kind = kind_of(e.get("name", ""), e.get("tags") or [], md.get("surfaceTilt")) if code else ""
        if not kind:
            continue
        seen.add(e["id"])
        n[kind] = n.get(kind, 0) + 1
        kw = cm.get("MaxActivePower") or cm.get("capacity")
        old = c.execute("SELECT points FROM hk_dev WHERE hark_id=?", (e["id"],)).fetchone()
        pts = json.loads(old[0]) if old else []
        if not pts:
            try:
                pts = api.points(e["id"])
            except HarkError as x:
                log(f"{code} {e['name']}: {x}")
        tilt = md.get("surfaceTilt", md.get("arraySurfaceTilt"))
        az = md.get("surfaceAzimuth", md.get("arraySurfaceAzimuth"))
        c.execute("INSERT INTO hk_dev (hark_id, code, name, kind, points, kw_max, tilt, azimuth, active) VALUES (?,?,?,?,?,?,?,?,1) "
                  "ON CONFLICT(hark_id) DO UPDATE SET code=excluded.code, name=excluded.name, kind=excluded.kind, points=excluded.points, "
                  "kw_max=excluded.kw_max, tilt=excluded.tilt, azimuth=excluded.azimuth, active=1",
                  (e["id"], code, e["name"].strip(), kind, json.dumps(pts), kw / 1000.0 if kw else None, tilt, az))
        c.commit()
    if not seen:
        raise HarkError("Hark lists no device: inventory kept as it was")
    for r in c.execute("SELECT id, hark_id FROM hk_dev WHERE active=1").fetchall():
        if r["hark_id"] not in seen:
            c.execute("UPDATE hk_dev SET active=0 WHERE id=?", (r["id"],))
    set_meta(c, "inventory_ts", int(time.time()))
    return {"sites": len(sites), **n}


def wanted(dev, table: Dict[str, Sequence[str]], strings: bool = False) -> List[str]:
    have = set(json.loads(dev["points"]))
    pts = [p for p in table.get(dev["kind"], ()) if p in have]
    if strings and dev["kind"] == "inverter":
        pts += [p for p in STRINGS if p in have]
    return pts


def fetch(c, api: Client, dev, pts: Sequence[str], a: int, b: int) -> List[dt.date]:
    """Read [a, b) of one device into the store; the touched days. ``a`` is moved back to a slot start, so a
    half-read slot is always replaced by the whole one."""
    a -= a % SLOT
    days = set()
    last = dev["last_ts"] or 0
    step = 7 * 86400
    for s in range(a, b, step):
        for pt, rows in api.series(dev["hark_id"], pts, s, min(b, s + step)).items():
            if not rows or pt not in pts:
                continue
            days.update(put(c, dev["id"], pt, to_slots(rows, is_counter(pt))))
            last = max(last, rows[-1][0])
        c.execute("UPDATE hk_dev SET last_ts=max(coalesce(last_ts,0),?) WHERE id=? AND ?>0", (last, dev["id"], last))
        c.commit()
    return sorted(days)


def devices(c, kinds: Iterable[str]) -> List[sqlite3.Row]:
    kinds = list(kinds)
    return c.execute(f"SELECT * FROM hk_dev WHERE active=1 AND kind IN ({','.join('?' * len(kinds))}) ORDER BY code, kind, name", kinds).fetchall()


def refresh(c, api: Client, now: float, log: Callable[[str], None] = print, look_back_days: int = 3) -> Dict[str, set]:
    """The 20-minute read: every core device from its last reading on (at most 3 days back). {code: touched days}."""
    touched: Dict[str, set] = {}
    errors = n = 0
    started = int(now)
    for dev in devices(c, CORE):
        pts = wanted(dev, CORE)
        if not pts:
            continue
        a = max((dev["last_ts"] or 0) - 600, started - (look_back_days * 86400 if dev["last_ts"] else 86400))
        try:
            days = fetch(c, api, dev, pts, int(a), int(time.time()) if now > time.time() - 7200 else started)
        except HarkError as e:
            errors += 1
            log(f"{dev['code']} {dev['name']}: {e}")
            if errors >= 10 and errors > n:                      # Hark is down or the key is refused: stop asking
                set_meta(c, "last_error", f"{started}|{e}")
                raise HarkError(f"stopped after {errors} errors, last: {e}")
            continue
        n += 1
        touched.setdefault(dev["code"], set()).update(days)
    set_meta(c, "refresh_ts", started)
    set_meta(c, "refresh_errors", errors)
    set_meta(c, "refresh_devices", n)
    return touched


def last_heard(c, api: Client, now: float, months: int = 8, log: Callable[[str], None] = print) -> int:
    """For inverters without any reading in the store: when they were last heard, up to ``months`` windows of 30 days
    back. Only the date is kept, so the pages can say "no data since" instead of "never"."""
    n = 0
    for dev in c.execute("SELECT * FROM hk_dev WHERE active=1 AND kind='inverter' AND last_ts IS NULL ORDER BY code, name").fetchall():
        if "acActivePower" not in json.loads(dev["points"]):
            continue
        for k in range(months):
            b = int(now) - k * 30 * 86400
            try:
                rows = api.series(dev["hark_id"], ["acActivePower"], b - 30 * 86400, b).get("acActivePower")
            except HarkError as e:
                log(f"{dev['code']} {dev['name']}: {e}")
                break
            if rows:
                c.execute("UPDATE hk_dev SET last_ts=? WHERE id=?", (rows[-1][0], dev["id"]))
                c.commit()
                n += 1
                break
    set_meta(c, "last_heard_months", months)
    return n


def read_alarms(c, api: Client) -> int:
    """Hark's own open alarms (ARGIA only)."""
    names = {r["hark_id"]: (r["code"]) for r in c.execute("SELECT code, hark_id FROM hk_site")}
    rows = []
    for a in api.pages("/v1/alarms", [("status", "open")]):
        s = a.get("subject") or {}
        code = names.get(s.get("siteId"))
        if code:
            rows.append((a["id"], code, s.get("equipmentName") or "", a.get("alarmRuleName") or "", a.get("severity") or "",
                         (a.get("openedUtc") or "")[:19].replace("T", " ")))
    with c:
        c.execute("DELETE FROM hk_alarm")
        c.executemany("INSERT OR REPLACE INTO hk_alarm (id, code, device, rule, severity, opened_utc) VALUES (?,?,?,?,?,?)", rows)
    return len(rows)


def backfill(c, api: Client, first: dt.date, last: dt.date, table: Dict[str, Sequence[str]] = DAILY, strings: bool = False,
             log: Callable[[str], None] = print) -> Dict[str, set]:
    """Whole days first..last of every device. Safe to repeat: slots are replaced, not added."""
    touched: Dict[str, set] = {}
    devs = devices(c, table)
    a, b = day_start(first), min(day_start(last) + 86400, int(time.time()))
    for i, dev in enumerate(devs, 1):
        pts = wanted(dev, table, strings)
        if not pts:
            continue
        try:
            touched.setdefault(dev["code"], set()).update(fetch(c, api, dev, pts, a, b))
        except HarkError as e:
            log(f"{dev['code']} {dev['name']}: {e}")
        if i % 25 == 0:
            log(f"{i} of {len(devs)} devices, {api.calls} requests")
    return touched
