"""v426 - the MXN/USD rate of the financial report: Banxico's official FIX, nothing typed by hand.

Tomasz, 23 Dec 2026: "update the exchange rate to whatever value you consider correct, maybe we can use the
engine.argia.com.mx automatic exchange rate updates?". The Engine reads the same FIX (Banxico series SF43718)
with a key kept on its own server; Banxico also publishes it on two public pages that need no key, and those are
read here, so the portal does not depend on another server being up.

One rule for every month and every USD loan (the LaaS fee of a month uses the same rate as its debt service):

* a closed month    -> the average of the FIX values determined in that month (revenue accrues day by day);
* the current month -> the average of its FIX values so far;
* a future month    -> the latest FIX (a projection, replaced as soon as the month has values of its own).

Pure functions; scripts/fx_sync.py does the fetching and the writing.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Dict, List, Mapping, Tuple

URL_RECENT = "https://www.banxico.org.mx/tipcamb/tipCamMIAction.do?idioma=sp"   # the last days
URL_HISTORY = "https://www.banxico.org.mx/tipcamb/tipCamIHAction.do"            # every day since 2006
PAIR, SOURCE = "USD/MXN", "banxico"
LOW, HIGH = 10.0, 40.0        # the window the Engine accepts too
SINCE = "2023-01-01"          # before the first loan; older days are not needed
MAX_STEP = 0.10               # two consecutive FIX values further apart than this are not believed

_DATE = re.compile(r"\d{2}/\d{2}/\d{4}")
_VALUE = re.compile(r"\d{1,2}\.\d{4}|N/E")


class BadPage(ValueError):
    """Banxico's page does not look as expected - nothing may be written from it."""


def _cells(html: str) -> List[str]:
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    return [c for c in (x.strip() for x in re.sub(r"<[^>]+>", "\n", html).splitlines()) if c]


def _iso(d: str) -> str:
    return dt.datetime.strptime(d, "%d/%m/%Y").date().isoformat()


def _checked(fix: Dict[str, float]) -> Dict[str, float]:
    if not fix:
        raise BadPage("no FIX value on the page")
    prev = None
    for d in sorted(fix):
        v = fix[d]
        if not LOW <= v <= HIGH:
            raise BadPage(f"{d}: {v} is outside {LOW:g}-{HIGH:g}")
        if prev is not None and abs(v / prev - 1) > MAX_STEP:
            raise BadPage(f"{d}: {v} is more than {MAX_STEP:.0%} away from the value before it ({prev})")
        prev = v
    return fix


def parse_recent(html: str) -> Dict[str, float]:
    """{ISO date: FIX} from the page of the last days: rows of date, FIX, DOF, for payments. The FIX is the
    FIRST value after the date (the other two are older FIX values under a later date)."""
    cells = [c for c in _cells(html) if _DATE.fullmatch(c) or _VALUE.fullmatch(c)]
    out: Dict[str, float] = {}
    rows = 0
    for i, c in enumerate(cells):
        if not _DATE.fullmatch(c):
            continue
        vals = []
        for x in cells[i + 1:i + 4]:
            if _DATE.fullmatch(x):
                break
            vals.append(x)
        if len(vals) != 3:
            continue                    # a date in the page's text, not a table row
        rows += 1
        if vals[0] != "N/E":
            out[_iso(c)] = float(vals[0])
    if not rows:
        raise BadPage("no table row found")
    return _checked(out)


def parse_history(html: str, since: str = SINCE) -> Dict[str, float]:
    """{ISO date: FIX} from ``since`` on, from the history page: one table of dates, then the FIX, DOF and
    payment columns, each as long as the dates."""
    cells = _cells(html)
    dates = [c for c in cells if _DATE.fullmatch(c)]
    vals = [c for c in cells if _VALUE.fullmatch(c)]
    if not dates or len(vals) != 3 * len(dates):
        raise BadPage(f"{len(dates)} dates and {len(vals)} values - expected three values per date")
    iso = [_iso(d) for d in dates]
    if iso != sorted(set(iso)):
        raise BadPage("dates are repeated or not in order")
    return _checked({d: float(v) for d, v in zip(iso, vals) if v != "N/E" and d >= since})


def month_averages(fix: Mapping[str, float]) -> Dict[str, float]:
    by: Dict[str, List[float]] = {}
    for d, v in fix.items():
        by.setdefault(d[:7], []).append(float(v))
    return {m: round(sum(v) / len(v), 4) for m, v in by.items()}


def latest(fix: Mapping[str, float]) -> Tuple[str, float]:
    d = max(fix)
    return d, float(fix[d])


def rate_for(ym: str, fix: Mapping[str, float]) -> float:
    """The rate of month ``ym`` by the rule above; a month before the first value has none (KeyError)."""
    avg = month_averages(fix)
    if ym in avg:
        return avg[ym]
    d, v = latest(fix)
    if ym >= d[:7]:
        return round(v, 4)
    raise KeyError(f"no Banxico FIX stored for {ym}")
