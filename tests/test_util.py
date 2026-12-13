"""Tests for the helpers in app/routes/util.py."""

from datetime import datetime

import pytz

from app.routes.util import calculate_time_zone_offset


def test_time_zone_offset_without_daylight_saving_time():
    """Tokyo is always nine hours ahead of UTC."""
    assert calculate_time_zone_offset(35.68, 139.69) == 9


def test_time_zone_offset_follows_daylight_saving_time():
    """Berlin is one hour ahead of UTC in winter and two in summer; the offset is the current one."""
    expected = datetime.now(pytz.timezone("Europe/Berlin")).utcoffset().total_seconds() / 3600

    assert calculate_time_zone_offset(52.52, 13.40) == expected
    assert expected in (1, 2)
