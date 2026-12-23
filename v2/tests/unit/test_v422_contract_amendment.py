"""v422 - a PPA contract amendment (yearly expansion energy) into contract_monthly (Tomasz, 23 Dec 2026).

Invented plant DEMO1 and invented curve; the real amendment figures live only on the server."""
from __future__ import annotations

import datetime as dt
import pathlib
import sys

import pytest

V2 = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(V2 / "tools"))
import contract_amendment as CA  # noqa: E402

SHAPE = [70, 80, 100, 105, 108, 96, 95, 98, 83, 84, 74, 69]          # MWh, sums to 1,062


def curve(years=(2026, 2027)):
    return {(y, m): SHAPE[m - 1] * 1000.0 * (1 - 0.005 * (y - 2026)) for y in years for m in range(1, 13)}


class TestTable:
    def test_parse(self):
        assert CA.parse_table("2026:388, 2027:386") == {2026: 388000.0, 2027: 386000.0}

    @pytest.mark.parametrize("bad", ["", "2026:-1", "2026:1,2026:2"])
    def test_bad(self, bad):
        with pytest.raises(CA.Refused):
            CA.parse_table(bad)


class TestExpansionRows:
    def test_full_year_follows_the_original_shape(self):
        add = CA.expansion_rows(curve(), {2027: 386000.0}, dt.date(2026, 8, 4))
        assert sum(add.values()) == pytest.approx(386000.0)
        assert add[(2027, 5)] / add[(2027, 1)] == pytest.approx(108 / 70)

    def test_counts_from_the_start_day_only(self):
        add = CA.expansion_rows(curve(), {2026: 388000.0}, dt.date(2026, 8, 4))
        assert min(add) == (2026, 8) and (2026, 7) not in add
        assert add[(2026, 8)] == pytest.approx(388000.0 * 98 / 1062 * 28 / 31)        # 4-31 Aug
        assert add[(2026, 9)] == pytest.approx(388000.0 * 83 / 1062)
        want = 388000.0 / 1062 * (98 * 28 / 31 + 83 + 84 + 74 + 69)
        assert sum(add.values()) == pytest.approx(want)

    def test_start_on_the_first_counts_the_whole_month(self):
        add = CA.expansion_rows(curve(), {2026: 388000.0}, dt.date(2026, 4, 1))
        assert add[(2026, 4)] == pytest.approx(388000.0 * 105 / 1062) and (2026, 3) not in add

    def test_years_before_the_start_are_ignored(self):
        assert CA.expansion_rows(curve(), {2025: 1.0}, dt.date(2026, 8, 4)) == {}

    def test_incomplete_year_refused(self):
        c = curve()
        del c[(2027, 12)]
        with pytest.raises(CA.Refused, match="11 of 12"):
            CA.expansion_rows(c, {2027: 386000.0}, dt.date(2026, 8, 4))


class TestApplySql:
    def test_guarded_updates_and_one_audit_row_per_year(self):
        orig = curve()
        add = CA.expansion_rows(orig, {2026: 388000.0, 2027: 386000.0}, dt.date(2026, 8, 4))
        new = CA.new_values(orig, add)
        assert all(v == round(v) for v in new.values())
        sql = CA.sql_apply("DEMO1", new, orig, dt.date(2026, 8, 4), "First Amendment", "argia-v422")
        assert sql.startswith("BEGIN;") and sql.rstrip().endswith("COMMIT;")
        assert sql.count("UPDATE contract_monthly") == len(new) == 5 + 12
        assert "AND contract_kwh = 98000.000;" in sql                                # guarded by the old value
        assert sql.count("INSERT INTO finance_audit") == 2 and "'contract_amendment'" in sql
        assert "tariff" not in sql and "design_kwh" not in sql
        assert "expansion from 2026-08-04" in sql

    def test_quotes_escaped(self):
        orig = curve()
        new = CA.new_values(orig, CA.expansion_rows(orig, {2027: 1000.0}, dt.date(2027, 1, 1)))
        assert "O''Neil" in CA.sql_apply("DEMO1", new, orig, dt.date(2027, 1, 1), "O'Neil", "u")


def test_cli_is_dry_run_by_default():
    src = (V2 / "tools/contract_amendment.py").read_text(encoding="utf-8")
    assert 'add_argument("--apply", action="store_true")' in src and "if a.apply:" in src
    assert "an amendment is already loaded" in src
    assert chr(0x2014) not in src and chr(0x2013) not in src
