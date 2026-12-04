"""v414 - string-level monitoring (manual module 15), DEMO until a rooftop's strings are on its drawings and the
inverters send per-string data (Tomasz, 4 Dec 2026: "if we are missing live portal functionality added it").

A string is a row of modules on one inverter input. A damaged connector, an open fuse or a dirty row shows first as a
string that produces less than its neighbours. The page puts every string on a picture of the roof and colours it:

* Health view - the string's current against its neighbours (same module, same roof plane) over the day, with the
  thresholds of ARGIA's string monitoring (argia.analytics.string_layout): ok 90 % or more, low 75 to 90 %, very low
  below 75 %, no current;
* Inverter view - every string in the colour of its inverter, so a crew finds the right inverter and input.

DEMO: without the as-built drawing the roof is a schematic (blocks of strings, one block per inverter) and the
day's string indices are SAMPLE values (deterministic per site and day, a few strings out of line). At onboarding
ARGIA places every string on the as-built drawing and the HelioScope design, numbered as on the plan.

Pure functions; no I/O.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
from dataclasses import dataclass
from typing import Dict, List

from argia.analytics import string_layout as SL

KW_PER_INVERTER = 110.0              # a 100-125 kW string inverter
STRINGS_PER_INVERTER = 12
CLASS_ORDER = (SL.OK, SL.LOW, SL.VLOW, SL.ZERO)


@dataclass(frozen=True)
class StringView:
    inverter: int                   # 1..n
    input: int                      # 1..STRINGS_PER_INVERTER
    index: float                    # the day's current against the neighbours (1.0 = like them)
    cls: str                        # SL.OK | SL.LOW | SL.VLOW | SL.ZERO

    @property
    def label(self) -> str:
        return f"INV{self.inverter}-S{self.input}"


def _h(*parts) -> int:
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:8], 16)


def layout(kwp: float) -> List[int]:
    """Strings per inverter for a rooftop of ``kwp`` (at least one inverter)."""
    n = max(1, math.ceil((kwp or KW_PER_INVERTER) / KW_PER_INVERTER))
    return [STRINGS_PER_INVERTER] * n


def sample(code: str, kwp: float, day: dt.date) -> List[StringView]:
    """The day's string indices (SAMPLE): most strings within 3 % of their neighbours, a few out of line - the same
    strings for the same site and week, so the picture is stable from one visit to the next."""
    out = []
    week = day.isocalendar()[1]
    n_inv = len(layout(kwp))
    picks = {}
    for k, (kind, idx) in enumerate((("vlow", 0.68), ("low", 0.84), ("zero", 0.02))):
        if k == 2 and _h(code, week, "zero") % 3:        # a dead string only on some sites and weeks
            continue
        inv = 1 + _h(code, week, kind, "inv") % n_inv
        inp = 1 + _h(code, week, kind, "in") % STRINGS_PER_INVERTER
        picks[(inv, inp)] = idx
    for i, n in enumerate(layout(kwp), 1):
        for j in range(1, n + 1):
            idx = picks.get((i, j), 0.97 + (_h(code, day, i, j) % 600) / 10000.0)
            cls = SL.classify_index(idx, 60)
            out.append(StringView(i, j, round(idx, 3), cls))
    return out


def summary(strings: List[StringView]) -> Dict[int, Dict[str, int]]:
    """{inverter: {class: count}}."""
    out: Dict[int, Dict[str, int]] = {}
    for s in strings:
        d = out.setdefault(s.inverter, {c: 0 for c in CLASS_ORDER})
        d[s.cls] = d.get(s.cls, 0) + 1
    return out
