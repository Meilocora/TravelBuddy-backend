"""Tests for the shared validation helpers."""

import pytest

from app.validation.validation import format_euro


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (0, "0,00 €"),
        (80.5, "80,50 €"),
        (4300, "4.300,00 €"),
        (1234567.891, "1.234.567,89 €"),
        (-25, "-25,00 €"),
    ],
)
def test_format_euro_uses_german_separators(amount, expected):
    """Amounts get a dot per thousand and a decimal comma, whatever the system locale is."""
    assert format_euro(amount) == expected
