"""v424 - the en dash goes the way of the em dash; the O&M setting and the debt text say what is true.

Tomasz, 23 Dec 2026: "fix obvious issues that you see and release". After v423 the financial page still
showed "2026-12-01 – 2026-12-22" (an en dash built by the page's own script), Setup → Finance still offered an
O&M value that nothing reads, and the debt text did not say the bank tables overstate today's interest."""
from __future__ import annotations

import pathlib
import sys

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "server" / "bundle"))

from plain_text import plain as bundle_plain      # noqa: E402
from argia.core.text import plain                 # noqa: E402

EN = chr(0x2013)
EM = chr(0x2014)


class TestEnDash:
    def test_spaced_en_dash_becomes_spaced_hyphen(self):
        assert plain(f"2026-12-01 {EN} 2026-12-22") == "2026-12-01 - 2026-12-22"

    def test_range_en_dash_becomes_hyphen(self):
        assert plain(f"06:00{EN}20:00 and 0.90{EN}0.96") == "06:00-20:00 and 0.90-0.96"

    def test_escape_and_entities(self):
        assert plain("a " + "\\" + "u2013 b") == "a - b"
        assert plain("a &" + "ndash; b") == "a - b"
        assert plain("1&#" + "8211;2") == "1-2"

    def test_mixed_with_em_dash(self):
        assert plain(f"x {EM} y {EN} z") == "x - y - z"

    def test_plain_text_still_returned_as_is(self):
        s = "nothing to do - already plain"
        assert plain(s) is s

    def test_both_copies_agree(self):
        cases = [f"a {EN} b", EN, f"1{EN}2", "\\" + "u2013", "&" + "ndash;", f"a {EM} b", "plain", None]
        assert [bundle_plain(c) for c in cases] == [plain(c) for c in cases]

    def test_the_financial_page_header_range_is_scrubbed(self):
        """The page's script writes d0+' – '+d1; the page passes through plain() on its way to disk."""
        src = (V2 / "server" / "bundle" / "report_gen.py").read_text(encoding="utf-8")
        line = [ln for ln in src.splitlines() if "hdr_range'); if(hr)hr.textContent" in ln][0]
        assert EN not in plain(line) and "d0+' - '+d1" in plain(line)
        assert "fh.write(plain(content))" in src


def test_setup_says_om_is_not_used():
    src = (V2 / "server" / "bundle" / "setup_app.py").read_text(encoding="utf-8")
    assert "Not used by the financial report since v423 (23 Dec 2026)" in src
    assert "No se usa en el reporte financiero desde" in src


def test_debt_text_says_the_tables_are_conservative():
    src = (V2 / "server" / "bundle" / "report_gen.py").read_text(encoding="utf-8")
    assert "So this debt service is on the safe side" in src
    assert "Así que este servicio de deuda es conservador" in src
    # v425: the v424 figure (75-85% of the interest) was a rough read; the July 2026 totals replace it
    assert "75-85%" not in src and "about 10% more than what was really paid" in src
    assert "could be checked only to Aug 2026" in src
    assert "(v1 LoanPayments)" not in src
