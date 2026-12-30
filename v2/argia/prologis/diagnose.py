"""v430 - why does a plant make little: dirt, a locked export, or a fault?

Tomasz, 30 Dec 2026: "some plants are not yet interconnected and might be locked for zero export, hence find a way to
verify what we are seeing is really a dirty plant or a zero export".

What the plants' own instruments say, day by day (``facts``):

* the output limit the SolarEdge inverters report (100 % = free);
* the meter at the grid connection (Hark's LOAD_METER): below zero = the plant exports; around zero all day = it is
  held to what the building uses;
* whether the power follows the sun (correlation over the sunny readings). A dirty plant follows the sun perfectly, on a
  lower level. A held plant follows the building, not the sun.

From that the day's mode (``mode_of``): 'free', 'building' (held to the building's use), 'fixed' (held at one level),
'held' (ordered to stand still), or None when the instruments do not tell.

Only free days are judged for dirt (``verdict``): the PR against the plant's own best of the last 30 days, whether it
fell slowly (what dirt does) or in one step (something changed), and whether the plant's peak power fell too - if only the
PR fell, the sun sensor is the suspect. ``compare`` then looks at the neighbours: a plant nearby that jumped back up shows
what a cleaning gives there; the same step on the same day at several plants is weather, not one plant's fault. Checked
against December 2026: three plants recovered 14 to 26 % at the dates of their planned cleaning; four net metering plants
stopped exporting between 14 and 21 December.

A verdict is a pointer with its evidence, not a proof: only a cleaning or a visit proves it.
"""
from __future__ import annotations

import datetime as dt
import json
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from argia.prologis import hark as H
from argia.prologis import metering as M

SUN_MIN = 150.0
FOLLOWS = 0.93                       # correlation of power and sun
LIMIT_FREE = 99.0
LOSS_MIN = 0.10                      # below the own best by this much = losing output
STEP_SHARE = 0.60                    # one step explains this share of the loss
LOW_PR = 0.60
EMPTY_KW = 5.0                       # a building that takes less than this from the grid needs no solar power
JUDGE_SUN = 3.0                      # kWh/m2: a day with real sun
LIMITED_MODES = M.LIMITED_MODES
EXPORT_SCHEMES = ("NET METERING", "QS+FULL EXPORT", "FULL EXPORT", "NET BILLING")


def _ok(v) -> bool:
    return v is not None and v == v


def _med(v: Sequence[float]) -> Optional[float]:
    v = sorted(v)
    n = len(v)
    return None if not n else (v[(n - 1) // 2] + v[n // 2]) / 2


def corr(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    n = len(x)
    if n < 24:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sx, sy = sum((a - mx) ** 2 for a in x), sum((b - my) ** 2 for b in y)
    return None if sx <= 0 or sy <= 0 else sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy) ** 0.5


# ------------------------------------------------------------------ one day's facts
def day_facts(kwp: float, kw: Sequence[Optional[float]], irr: Sequence[Optional[float]], sunny: Sequence[bool],
              limits: Sequence[Sequence[float]], grids: Sequence[Sequence[float]]) -> Dict:
    """``kw``, ``irr`` per slot (None = no reading); ``limits`` in % per inverter; ``grids`` in kW per grid meter. Pure."""
    idx = [i for i in range(H.SLOTS) if sunny[i]]
    known = [i for i in idx if _ok(kw[i])]
    f: Dict = {"known": round(len(known) / len(idx), 3) if idx else 0.0, "lim": None, "held": 0.0, "fixed": False, "grid": None, "export": None,
               "corr": None, "peak": None, "meter": "none" if not grids else "silent", "stuck": None, "load": None}
    lim = [v[i] for v in limits for i in idx if _ok(v[i])]
    if len(lim) >= 24:
        f["lim"] = round(_med(lim), 1)
        f["held"] = round(sum(x < 2.0 for x in lim) / len(lim), 3)
        s = sorted(lim)
        f["fixed"] = 2.0 <= f["lim"] < LIMIT_FREE and s[int(0.9 * (len(s) - 1))] - s[int(0.1 * (len(s) - 1))] < 1.0
    best = None
    for g in grids:
        v, day = [g[i] for i in idx if _ok(g[i])], [x for x in g if _ok(x)]
        if len(v) < 0.5 * max(1, len(idx)):
            continue
        if max(day) - min(day) < 1.0:                                               # a meter that never moves tells nothing
            f["stuck"] = round(_med(v), 1)
            f["meter"] = "stuck" if best is None else f["meter"]
            continue
        m = _med(v)
        if best is None or abs(m) < abs(best[0]):
            best = (m, sum(x < -max(5.0, 0.01 * kwp) for x in v) / len(v), _med([kw[i] + g[i] for i in known if _ok(g[i])]))
    if best:
        f["grid"], f["export"], f["meter"] = round(best[0], 1), round(best[1], 3), "ok"
        f["load"] = None if best[2] is None else round(best[2], 1)                  # what the building used: plant + grid
    both = [i for i in known if _ok(irr[i])]
    c = corr([irr[i] for i in both], [kw[i] for i in both])
    f["corr"] = None if c is None else round(c, 3)
    p = [sum(kw[i:i + 6]) / 6 for i in range(H.SLOTS - 6) if all(_ok(x) for x in kw[i:i + 6])]
    f["peak"] = round(max(p), 1) if p else None
    return f


def mode_of(f: Dict, kwp: float) -> Optional[str]:
    """'free' | 'building' | 'fixed' | 'held' | None (the instruments do not tell). Pure."""
    if not f or f["known"] < 0.5:
        return None
    if f["held"] >= 0.9:                                         # stands still; right only if the building takes nothing either
        return "building" if f["grid"] is not None and -0.5 <= f["grid"] <= EMPTY_KW else "held"
    if f["export"] is not None and f["export"] >= 0.5:
        return "free"
    follows = f["corr"] is not None and f["corr"] >= FOLLOWS
    if f["lim"] is not None:
        if f["lim"] >= LIMIT_FREE or follows:                    # no limit, or one that does not bite
            return "free"
        return "fixed" if f["fixed"] else "building"
    if follows or (f["export"] or 0.0) >= 0.2:
        return "free"
    if f["grid"] is not None and f["export"] < 0.05 and abs(f["grid"]) <= max(10.0, 0.05 * kwp):
        return "building"
    return None


def read_day(c, site, day: dt.date) -> Optional[Dict]:
    """One plant's facts of one finished day from the store; None without data."""
    from argia.prologis.measured import clear_sky
    r = c.execute("SELECT series, irr, irr_check FROM pl_day WHERE code=? AND day=? AND kwh IS NOT NULL", (site.code, day.isoformat())).fetchone()
    if not r or not r["series"]:
        return None
    kw, irr = json.loads(zlib.decompress(r["series"]))
    if r["irr"] is None or r["irr_check"]:
        irr = [None] * H.SLOTS
    clear = clear_sky(site.lat, site.lon, day)
    sunny = [(irr[i] if irr[i] is not None else 0.6 * clear[i]) > SUN_MIN for i in range(H.SLOTS)]
    dev = c.execute("SELECT * FROM hk_dev WHERE code=? AND active=1 AND kind IN ('inverter','load_meter')", (site.code,)).fetchall()
    lims = [H.get(c, d["id"], "dynamic_active_power_limit", day) for d in dev if d["kind"] == "inverter"]
    grids = [[x / 1000.0 for x in H.get(c, d["id"], "activePower", day)] for d in dev if d["kind"] == "load_meter"]
    return day_facts(site.kwp, kw, irr, sunny, lims, grids)


def store(c, sites: Sequence, days: Sequence[dt.date]) -> int:
    """Facts and mode of finished days into pl_diag. Returns the number of plant days written."""
    n = 0
    for s in sites:
        for d in days:
            f = read_day(c, s, d)
            c.execute("DELETE FROM pl_diag WHERE code=? AND day=?", (s.code, d.isoformat()))
            if f is not None:
                c.execute("INSERT INTO pl_diag (code, day, mode, facts) VALUES (?,?,?,?)", (s.code, d.isoformat(), mode_of(f, s.kwp) or "", json.dumps(f)))
                n += 1
        c.commit()
    return n


# ------------------------------------------------------------------ the verdict
@dataclass
class Verdict:
    code: str                                    # a key of TITLES
    mode: Optional[str] = None
    since: Optional[dt.date] = None              # the first day of this mode, as far as the history goes
    recent: Optional[float] = None               # PR now
    best: Optional[float] = None                 # the plant's own best of the period
    loss: Optional[float] = None                 # share lost against the best
    lost_kwh: Optional[float] = None             # a day, about
    step_day: Optional[dt.date] = None
    step: Optional[Tuple[float, float]] = None
    peak: Optional[Tuple[float, float]] = None   # best and present peak power, kW
    rises: List[Tuple[dt.date, float, float]] = field(default_factory=list)      # sudden recoveries (a cleaning)
    evidence: List[Tuple[str, str]] = field(default_factory=list)                # (English, Spanish)
    first: Optional[dt.date] = None

    def say(self, en: str, es: str, first: bool = False) -> None:
        self.evidence.insert(0, (en, es)) if first else self.evidence.append((en, es))


def exports_by_contract(site) -> Optional[bool]:
    """What the registry says about exporting; None = it says nothing."""
    s = str(getattr(site, "scheme", "") or "").upper()
    return True if s in EXPORT_SCHEMES else (False if s else None)


def breaks(days: Sequence[Tuple[dt.date, float]], k: int = 4) -> List[Tuple[dt.date, float, float]]:
    """(first day after, median before, median after) for every place with at least three judged days on both sides, the
    clearest first for a fall (last for a rise). The medians say how much, the means settle on which day."""
    out = []
    for i in range(3, len(days) - 2):
        a, b = [x for _, x in days[max(0, i - k):i]], [x for _, x in days[i:i + k]]
        out.append((round(_med(b) / _med(a), 2), (sum(b) / len(b)) / (sum(a) / len(a)), (days[i][0], _med(a), _med(b))))
    return [x for _, _, x in sorted(out, key=lambda z: z[:2])]


def jump(days: Sequence[Tuple[dt.date, float]], at: dt.date, k: int = 4) -> float:
    """How far the PR fell at ``at`` beyond the slow trend on both sides: a steep but steady fall is not a step."""
    i = next(n for n, (d, _) in enumerate(days) if d == at)
    a, b = [x for _, x in days[max(0, i - k):i]], [x for _, x in days[i:i + k]]
    slope = ((a[-1] - a[0]) / (len(a) - 1) + (b[-1] - b[0]) / (len(b) - 1)) / 2
    return _med(a) - _med(b) + min(0.0, slope) * (len(a) + len(b)) / 2


def _d(d: dt.date) -> str:
    return f"{d.day} {d:%b}"


def _pc(x: float) -> str:
    return f"{x * 100:.0f} %"


def _held_back(v: Verdict, site, f: Dict, first: dt.date, connected: bool) -> Verdict:
    """The plant makes what it is allowed to make: by whom and since when."""
    held, fixed = v.mode == "held", v.mode == "fixed"
    wrong = held and (f.get("grid") or 0) > EMPTY_KW                 # stands still while the building buys power
    since, desde = (f"since {_d(v.since)}", f"desde el {v.since:%d/%m}") if v.since > first else (f"since the first reading ({_d(first)})", f"desde la primera lectura ({first:%d/%m})")
    v.code = "held" if held else ("fixed" if fixed else "limited")
    if not connected or not site.operating:
        v.code = "held" if wrong else "not_interconnected"
        v.say("No interconnection yet: no export allowed, the plant can only make what the building uses.", "Aún sin interconexión: no se permite exportar, la planta solo puede producir lo que consume el edificio.")
    elif exports_by_contract(site):
        v.code = "locked"
        v.say(f"The registry says {site.scheme}, but nothing goes to the grid {since}.", f"El registro dice {site.scheme}, pero no se inyecta nada a la red {desde}.")
    if f.get("lim") is not None:
        same = " all day, whatever the building uses" if fixed else (" (stand still)" if held else "")
        igual = " todo el día, sin importar el consumo" if fixed else (" (detenidos)" if held else "")
        v.say(f"The inverters are ordered to {f['lim']:.0f} % of their power{same}.", f"Los inversores tienen orden de {f['lim']:.0f} % de su potencia{igual}.")
    if f.get("grid") is not None:
        if wrong:
            v.say(f"Yet the building takes {f['grid']:.0f} kW from the grid in the sunny hours: the export control or its meter is wrong.",
                  f"Sin embargo el edificio toma {f['grid']:.0f} kW de la red en las horas de sol: falla el control de exportación o su medidor.")
        elif held:                                                   # it "exports" while the plant makes nothing
            v.say(f"The grid meter shows {f['grid']:.0f} kW of export while the plant makes nothing: the meter is wrong, and the export control relies on it.",
                  f"El medidor de red marca {f['grid']:.0f} kW de exportación con la planta en cero: el medidor está mal, y el control de exportación depende de él.")
        elif f["grid"] > max(10.0, 0.05 * site.kwp):
            v.say(f"Nothing is exported, but the building still takes {f['grid']:.0f} kW from the grid in the sunny hours: the control holds back more than needed.",
                  f"No se exporta nada, pero el edificio aún toma {f['grid']:.0f} kW de la red en las horas de sol: el control limita más de lo necesario.")
        elif abs(f["grid"]) <= EMPTY_KW and (f.get("peak") or 0) < 20:
            v.say(f"The grid meter stands at {f['grid']:.0f} kW: the building uses almost nothing, so the plant may make almost nothing.",
                  f"El medidor de red está en {f['grid']:.0f} kW: el edificio casi no consume, así que la planta casi no puede producir.")
        else:
            v.say(f"The grid meter stands at {f['grid']:.0f} kW in the sunny hours and nothing is exported: the plant makes what the building uses.",
                  f"El medidor de red está en {f['grid']:.0f} kW en las horas de sol y no se exporta nada: la planta produce lo que consume el edificio.")
    elif f.get("meter") == "stuck":
        v.say(f"The grid meter shows the same {f['stuck']:.0f} kW day and night: a meter or wiring problem, and the export control relies on it.",
              f"El medidor de red marca los mismos {f['stuck']:.0f} kW de día y de noche: problema de medidor o cableado, y el control de exportación depende de él.")
    elif f.get("meter") == "silent":
        v.say("The grid meter sends nothing" + (": without it the inverters fall back to a fixed limit." if fixed else "."),
              "El medidor de red no envía nada" + (": sin él los inversores usan un límite fijo." if fixed else "."))
    if f.get("corr") is not None and f["corr"] < FOLLOWS:
        v.say("The power does not follow the sun.", "La potencia no sigue al sol.")
    return v


def verdict(site, hist: Sequence[M.DayResult], connected: bool = True) -> Verdict:
    """``hist``: the last 30 finished days, oldest first (each carries its mode and facts). ``connected``: False = ARGIA
    knows that the plant is not interconnected yet, whatever the registry says. Pure."""
    data = [(d, d.facts or {}, M.true_mode(site, d)) for d in hist if d.has_data]
    if not data or not hist[-1].has_data:
        return Verdict("no_data")
    first, f = data[0][0].day, data[-1][1]
    known = [(d.day, m) for d, _, m in data if m]
    zero = [d.kwh < 1.0 and g.get("known", 0) >= 0.5 for d, g, _ in data]
    if zero[-1] and (not known or known[-1][1] not in LIMITED_MODES):
        since = data[max([i for i, z in enumerate(zero) if not z], default=-1) + 1][0].day
        v = Verdict("stopped", since=since, first=first)
        v.say(f"The inverters answer but make nothing in full sun since {_d(since)}{' or earlier' if since == first else ''}, and report no output limit.",
              f"Los inversores responden pero no producen nada a pleno sol desde el {since:%d/%m}{' o antes' if since == first else ''}, y no reportan límite de salida.")
        return v
    if not known:
        v = Verdict("unknown", first=first)
        v.say("Neither the sun sensor nor the grid meter tells.", "Ni el sensor de sol ni el medidor de red lo indican.")
        return v
    mode = known[-1][1]
    lim, since = mode in LIMITED_MODES, known[-1][0]
    for day, m in reversed(known):
        if (m in LIMITED_MODES) != lim:
            break
        since = day
    if mode == "held":                                               # since when it stands still, not since when it is limited
        since = known[max([i for i, (_, m) in enumerate(known) if m != "held"], default=-1) + 1][0]
    v = Verdict("ok", mode, since, first=first)
    if lim:
        v = _held_back(v, site, f, first, connected)
        was, now = _med([g["load"] for _, g, m in data if m == "free" and g.get("load") is not None]), _med([g["load"] for _, g, m in data[-5:] if m in LIMITED_MODES and g.get("load") is not None])
        if v.code == "locked" and was is not None and now is not None and was > 2 * max(now, 0.0) and was - now > 20:
            v.say(f"The building's use fell too: about {was:.0f} kW before, {max(now, 0.0):.0f} kW now. A holiday stop, or its supply was changed.",
                  f"El consumo del edificio también bajó: unos {was:.0f} kW antes, {max(now, 0.0):.0f} kW ahora. Paro por vacaciones, o cambió su suministro.")
        return v
    # free: judged against itself
    if f.get("export"):
        v.say(f"It exports to the grid in {_pc(f['export'])} of the sunny hours: not locked.", f"Exporta a la red en {_pc(f['export'])} de las horas de sol: no está bloqueada.")
    elif f.get("lim") is not None and f["lim"] >= LIMIT_FREE:
        v.say("The inverters report no output limit.", "Los inversores no reportan límite de salida.")
    if f.get("lim") is not None and f["lim"] < LIMIT_FREE:
        v.say(f"The inverters report a limit of {f['lim']:.0f} %, but the power still follows the sun: the limit may cost some of it.",
              f"Los inversores reportan un límite de {f['lim']:.0f} %, pero la potencia aún sigue al sol: el límite puede costar una parte.")
    if (f.get("export") or 0) >= 0.5 and (exports_by_contract(site) is False or not connected):
        v.code = "exports"
        v.say("Registered as zero export, but it exports." if connected else "Marked as not interconnected, but it exports.",
              "Registrada como cero exportación, pero exporta." if connected else "Marcada sin interconexión, pero exporta.", first=True)
    ok = [(d, g) for d, g, m in data if m == "free" and d.pr is not None and d.irr_ok and d.irr_kwh_m2 >= JUDGE_SUN and d.data_share >= M.PR_COMPLETE
          and (d.availability is None or d.availability >= 0.95)]
    days = [(d.day, d.pr) for d, _ in ok]
    if len(days) < 6:
        if v.code == "ok":
            v.code = "unknown"
            v.say("No usable sun sensor (or too few whole days): whether it makes enough cannot be judged.", "Sin sensor de sol utilizable (o muy pocos días completos): no se puede juzgar si produce lo suficiente.")
        return v
    if f.get("corr") is not None and f["corr"] >= FOLLOWS:
        v.say("The power follows the sun.", "La potencia sigue al sol.")
    s = sorted(x for _, x in days)
    v.best, v.recent = s[int(0.85 * (len(s) - 1))], _med([x for _, x in days[-3:]])
    v.loss = 1 - v.recent / v.best
    br = breaks(days)
    for day, a, b in reversed(br):                                                   # recoveries, the clearest first, each once
        if b / a >= 1.12 and all(abs((day - r[0]).days) > 5 for r in v.rises):
            v.rises.append((day, a, b))
    v.rises.sort()
    for day, a, b in v.rises:
        v.say(f"PR rose from {_pc(a)} to {_pc(b)} around {_d(day)}: typical after a cleaning or rain.", f"El PR subió de {_pc(a)} a {_pc(b)} alrededor del {day:%d/%m}: típico tras una limpieza o lluvia.")
    if v.loss < LOSS_MIN:
        if v.recent < LOW_PR and v.code == "ok":
            v.code = "low"
            v.say(f"PR {_pc(v.recent)}, steady: low all the time, not falling.", f"PR {_pc(v.recent)}, estable: siempre bajo, sin caer.", first=True)
        return v
    down = br[0] if br else None
    if down and jump(days, down[0]) / v.best >= max(0.08, STEP_SHARE * v.loss):
        v.step_day, v.step = down[0], (down[1], down[2])
    pk = [(d.day, g["peak"]) for d, g in ok if g.get("peak")]
    before = [x for d, x in pk if d < v.step_day][-5:] if v.step_day else [x for _, x in pk][:5]
    after = [x for d, x in pk if not v.step_day or d >= v.step_day][-5:]
    tops = sorted((x for _, x in pk), reverse=True)[:4]
    capped = len(tops) == 4 and tops[-1] >= 0.995 * tops[0]                          # the inverters are at their maximum: the peak cannot tell
    if len(before) >= 3 and len(after) >= 3 and len(pk) >= 8 and not capped:
        v.peak = (_med(before), _med(after))
    sensor = bool(v.peak) and 1 - v.peak[1] / v.peak[0] < 0.35 * v.loss
    if sensor:
        v.say(f"But its peak power is nearly the same ({v.peak[0]:.0f} and {v.peak[1]:.0f} kW): perhaps the sun sensor changed, not the plant.",
              f"Pero su potencia pico casi no cambia ({v.peak[0]:.0f} y {v.peak[1]:.0f} kW): quizá cambió el sensor de sol, no la planta.")
    elif v.peak:
        v.say(f"Its peak power fell too, from {v.peak[0]:.0f} to {v.peak[1]:.0f} kW.", f"Su potencia pico también bajó, de {v.peak[0]:.0f} a {v.peak[1]:.0f} kW.")
    if v.code == "ok":
        v.code = "sensor" if sensor else ("step" if v.step else "gradual")
    top, now = _pc(v.best), _pc(v.recent)
    if v.step:
        v.say(f"PR {top} at its best this month, {now} now: it fell in one step around {_d(v.step_day)}.", f"PR {top} en su mejor momento del mes, {now} ahora: bajó de golpe alrededor del {v.step_day:%d/%m}.", first=True)
    else:
        v.say(f"PR {top} at its best this month, {now} now: a little less every day, as dirt does.", f"PR {top} en su mejor momento del mes, {now} ahora: un poco menos cada día, como con la suciedad.", first=True)
    if v.rises and v.rises[-1][0] < days[-1][0]:
        n = (days[-1][0] - v.rises[-1][0]).days
        v.say(f"It lost that gain again within {n} days: look for the source of the dust, or check the sun sensor.", f"Perdió esa mejora en {n} días: buscar el origen del polvo o revisar el sensor de sol.")
    v.lost_kwh = _med([d.kwh for d, _ in ok[-3:]]) * (v.best / v.recent - 1)
    return v


def compare(items: Sequence[Tuple[object, Verdict]], city) -> None:
    """Adds what the neighbours show. ``items``: (site, verdict); ``city``: site -> key of the city."""
    for s, v in items:
        near = [(o, w) for o, w in items if o is not s and city(o) == city(s)]
        if v.code == "gradual":
            up = sorted(((b / a - 1, o, day) for o, w in near for day, a, b in w.rises), key=lambda x: -x[0])[:2]
            if up:
                en, es = ", ".join(f"{o.name} +{g * 100:.0f} % around {_d(d)}" for g, o, d in up), ", ".join(f"{o.name} +{g * 100:.0f} % alrededor del {d:%d/%m}" for g, o, d in up)
                v.say(f"Nearby plants show what a cleaning gives: {en}.", f"Plantas cercanas muestran lo que da una limpieza: {es}.")
        if v.code == "step":
            same = [o.name for o, w in near if w.step_day and abs((w.step_day - v.step_day).days) <= 1]
            if same:
                v.say(f"The same step on the same day at {', '.join(same)}: dust or dirty rain in the area is more likely than a fault.",
                      f"La misma caída el mismo día en {', '.join(same)}: es más probable polvo o lluvia sucia en la zona que una falla.")


def verdicts(sites: Sequence, day: dt.date, unconnected: Sequence[str] = ()) -> Dict[str, Verdict]:
    """Every plant's verdict as of the finished ``day``. {} on a platform without measured plants."""
    from argia.prologis import places as PL
    if not M.real():
        return {}
    out = {s.code: verdict(s, M.history(s, day, 30), s.code not in unconnected) for s in sites}
    compare([(s, out[s.code]) for s in sites], PL.Places(sites).city_key)
    return out


# code: (English, Spanish, pill class, what to do in English, in Spanish)
TITLES = {
    "ok": ("Normal", "Normal", "s-ok", "Nothing to do.", "Nada que hacer."),
    "gradual": ("Dirt likely", "Suciedad probable", "s-warn", "Clean the modules and compare the PR before and after.", "Limpiar los módulos y comparar el PR antes y después."),
    "step": ("Fell in one step", "Bajó de golpe", "s-warn", "Find out what changed that day: dust, work on site, strings, shade, the sun sensor.", "Averiguar qué cambió ese día: polvo, trabajos en sitio, cadenas, sombra, el sensor de sol."),
    "sensor": ("Check the sun sensor", "Revisar el sensor de sol", "s-info", "Clean and check the sun sensor first.", "Primero limpiar y revisar el sensor de sol."),
    "low": ("Always low", "Siempre bajo", "s-info", "Compare with the design: shade, tilt, plant size in the registry, sun sensor.", "Comparar con el diseño: sombra, inclinación, tamaño en el registro, sensor de sol."),
    "limited": ("Zero export", "Cero exportación", "s-off", "Nothing to do: a cleaning would not bring more energy.", "Nada que hacer: una limpieza no daría más energía."),
    "fixed": ("Fixed limit", "Límite fijo", "s-bad", "Restore the grid meter or the export control: the plant could follow the building's use.", "Restablecer el medidor de red o el control de exportación: la planta podría seguir el consumo del edificio."),
    "locked": ("Export locked", "Exportación bloqueada", "s-bad", "Ask whether the interconnection is active and who set the limit.", "Preguntar si la interconexión está activa y quién puso el límite."),
    "not_interconnected": ("Not interconnected yet", "Aún sin interconexión", "s-off", "Wait for the interconnection.", "Esperar la interconexión."),
    "held": ("Held at 0 %", "Detenida en 0 %", "s-bad", "Check the export control and the grid meter, not the inverters.", "Revisar el control de exportación y el medidor de red, no los inversores."),
    "stopped": ("Makes nothing", "No produce nada", "s-bad", "Check the inverters on site or in Hark.", "Revisar los inversores en sitio o en Hark."),
    "exports": ("Exports, not registered", "Exporta, sin registro", "s-bad", "Check the contract and the export control.", "Revisar el contrato y el control de exportación."),
    "unknown": ("Cannot be judged", "No se puede juzgar", "s-off", "Needs a working sun sensor or grid meter.", "Necesita un sensor de sol o un medidor de red que funcione."),
    "no_data": ("No data", "Sin datos", "s-off", "Restore the communication first.", "Primero restablecer la comunicación."),
}
