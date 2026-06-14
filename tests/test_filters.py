from app import (
    currency_filter,
    pretty_date_filter,
    pretty_datetime_filter,
    status_label_filter,
)


def test_currency_filter_formats_values():
    assert currency_filter(None) == '--'
    assert currency_filter(1234.5) == '$1,234.50'


def test_pretty_date_filter_formats_iso_dates_and_preserves_invalid_values():
    assert pretty_date_filter(None) == '--'
    assert pretty_date_filter('2026-06-14') == 'Jun 14, 2026'
    assert pretty_date_filter('not-a-date') == 'not-a-date'


def test_pretty_datetime_filter_formats_iso_datetimes_and_preserves_invalid_values():
    assert pretty_datetime_filter('2026-06-14T16:48:00') == 'Jun 14, 2026 04:48 PM'
    assert pretty_datetime_filter('not-a-date') == 'not-a-date'


def test_status_label_filter_humanizes_statuses():
    assert status_label_filter('in_progress') == 'In Progress'
    assert status_label_filter('') == ''
