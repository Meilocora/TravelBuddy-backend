"""Password hashing with bcrypt."""

import bcrypt

# bcrypt only uses the first 72 bytes of a password. Up to version 4 it cut off the
# rest silently, since version 5 it raises an error instead. Cutting here keeps the
# previous behavior, so accounts with a longer password can still log in.
MAX_PASSWORD_BYTES = 72


def _encode(password: str) -> bytes:
    return password.encode("utf-8")[:MAX_PASSWORD_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_encode(password), bcrypt.gensalt()).decode("utf-8")


def check_password(password: str, stored_hash: str | bytes) -> bool:
    if isinstance(stored_hash, str):
        stored_hash = stored_hash.encode("utf-8")
    return bcrypt.checkpw(_encode(password), stored_hash)
