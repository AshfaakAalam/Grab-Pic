import hashlib
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

COOKIE_NAME = "grabpic_session"
SESSION_LIFETIME = timedelta(days=7)
password_hasher = PasswordHasher()
# Also perform a password check for unknown and locked accounts.
_dummy_hash = password_hasher.hash("unused authentication timing placeholder")


def password_matches(encoded: str | None, password: str) -> bool:
    try:
        password_hasher.verify(encoded or _dummy_hash, password)
    except (InvalidHashError, VerificationError):
        return False
    return bool(encoded)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def validate_password(password: str) -> None:
    if not 12 <= len(password) <= 128 or not password.strip():
        raise ValueError("Use 12 to 128 characters, including at least one non-space character.")
