"""Local administrator command to activate a pre-authentication account once."""
import argparse
from getpass import getpass

from sqlalchemy import update

from app.core.auth import password_hasher, validate_password
from app.db.database import SessionLocal
from app.db.models import User


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Email of the old placeholder account")
    args = parser.parse_args()
    password = getpass("New password (12 to 128 characters): ")
    try:
        validate_password(password)
    except ValueError as exc:
        parser.error(str(exc))
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    with SessionLocal.begin() as db:
        activated = db.scalar(
            update(User)
            .where(User.email == args.email.strip().lower(), User.password_hash.is_(None))
            .values(password_hash=password_hasher.hash(password))
            .returning(User.id)
        )
        if activated is None:
            parser.error("No matching passwordless account. Nothing was changed.")
    print("Password set. You can now sign in to the existing account.")


if __name__ == "__main__":
    main()
