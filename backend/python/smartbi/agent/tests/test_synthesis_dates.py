import pytest

from smartbi.agent.synthesis_dates import has_impossible_date


@pytest.mark.parametrize(("valid", "invalid"), [
    ("2026年10月31日", "2026年11月31日"),
    ("October 31, 2026", "November 31, 2026"),
    ("31 ottobre 2026", "31 novembre 2026"),
    ("30 November 2026", "31 November 2026"),
    ("2026-11-30", "2026-11-31"),
    ("2024-02-29", "2026-02-29"),
    ("29 febbraio 2024", "29 febbraio 2026"),
    ("2月29日", "2月30日"),
])
def test_calendar_accepts_valid_month_end_and_rejects_impossible_date(valid, invalid):
    assert not has_impossible_date(valid)
    assert has_impossible_date(invalid)


def test_reporting_months_are_not_interpreted_as_days():
    assert not has_impossible_date("October 2026, novembre 2026, 2026年2月，2026-11")
