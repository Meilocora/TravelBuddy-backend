"""Tests for password hashing in app/passwords.py."""

import bcrypt

from app.passwords import check_password, hash_password


def test_hash_is_text_and_matches_only_the_right_password():
    stored_hash = hash_password("Secret123!")

    assert isinstance(stored_hash, str)
    assert check_password("Secret123!", stored_hash)
    assert not check_password("Secret123?", stored_hash)


def test_accounts_with_a_long_password_can_still_log_in():
    """bcrypt 4 cut passwords to 72 bytes when hashing; bcrypt 5 raises an error."""
    long_password = "ü" * 50  # 100 bytes
    hash_from_bcrypt_4 = bcrypt.hashpw(long_password.encode("utf-8")[:72], bcrypt.gensalt(4))

    assert check_password(long_password, hash_from_bcrypt_4)
    assert check_password(long_password, hash_password(long_password))
