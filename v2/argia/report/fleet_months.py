"""v406 - the overview's year columns (Tomasz, 1 Dec 2026: "looks that fleet overview is not updated with
recent data as it is already december"). PURE.

The data was current (every plant through 30 Nov, the last closed day) but the page called the month of the
last closed day "this month": on every 1st the finished month was drawn as still running, actual over a
full-month expectation, and the tile said "This month". Two rules:

* a month whose last day is closed is COMPLETE - a normal finished column, and the tile says "Last month";
* a plant with no data at all in the month being judged (QRO1's dormant SolarEdge feed since 28 Jul) is not
  counted in the expected figures, and the page names it - its expectation against nobody's actual made
  November look like 82 % of plan. A plant that reported 0 kWh is data, and stays in.
"""
from __future__ import annotations

import datetime as dt
from typing import Callable, Dict, Iterable, List, Optional, Tuple


def month_complete(asof_iso: str) -> bool:
    """True when ``asof`` (the last closed day) is the last day of its month."""
    return (dt.date.fromisoformat(asof_iso) + dt.timedelta(days=1)).day == 1


def no_data_keys(keys: Iterable[str], monthly_kwh: Dict[Tuple[str, str], float], ym: str) -> List[str]:
    """Plants without a single daily row in month ``ym`` (a 0 kWh row is data)."""
    return [k for k in keys if (k, ym) not in monthly_kwh]


def year_columns(asof_iso: str, keys: Iterable[str], monthly_kwh: Dict[Tuple[str, str], float],
                 expected: Callable[[str, str], float], drop_silent: bool = True
                 ) -> Tuple[List[Tuple[str, float]], list, Optional[float], List[str]]:
    """12 columns of ``asof``'s year. Flags: False = actual (finished month), 2 = the running month (actual so
    far, drawn over its expectation), True = expected (grey). Returns (pairs, flags, running_expected, silent),
    ``silent`` = the plants with no data in the asof month, left out of every expectation when
    ``drop_silent`` (a fleet; a plant's own page keeps its own expectation)."""
    keys = list(keys)
    year, cur_m = asof_iso[:4], asof_iso[:7]
    done = month_complete(asof_iso)
    silent = no_data_keys(keys, monthly_kwh, cur_m)
    live = [k for k in keys if not (drop_silent and k in silent)]
    pairs, flags, cur_exp = [], [], None
    for i in range(1, 13):
        m = f'{year}-{i:02d}'
        if m < cur_m or (m == cur_m and done):
            pairs.append((m, sum(monthly_kwh.get((k, m), 0.0) for k in keys)))
            flags.append(False)
        elif m == cur_m:
            pairs.append((m, sum(monthly_kwh.get((k, m), 0.0) for k in keys)))
            flags.append(2)
            cur_exp = sum(expected(k, m) for k in live)
        else:
            pairs.append((m, sum(expected(k, m) for k in live)))
            flags.append(True)
    return pairs, flags, cur_exp, silent


# ------------------------------------------------------------------ v408: one month rule for every page
MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December")
MONTHS_ES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
             "noviembre", "diciembre")


def month_name(ym: str, es: bool = False) -> str:
    """'2026-11' -> 'November 2026' / 'noviembre 2026'."""
    return f"{(MONTHS_ES if es else MONTHS_EN)[int(ym[5:7]) - 1]} {ym[:4]}"


def month_of(last_closed_iso: str) -> Tuple[str, bool]:
    """The month a page reports on: the month of the last closed day, and whether it is complete."""
    return last_closed_iso[:7], month_complete(last_closed_iso)


def month_title(last_closed_iso: str, running_en: str = "This month", running_es: str = "Este mes"
                ) -> Tuple[str, str]:
    """The label of a 'this month' figure: the running wording inside a month, the month's own name once its
    last day is closed ('November 2026 · complete') - never 'This month' for a finished month (v406/v408)."""
    ym, done = month_of(last_closed_iso)
    if not done:
        return running_en, running_es
    return f"{month_name(ym)} · complete", f"{month_name(ym, es=True)} · completo"
