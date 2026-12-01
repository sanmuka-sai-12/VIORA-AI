"""Trusted operator command for recording independently verified email ownership."""

import argparse
import os
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr

from ..config import Settings
from ..db import Database
from .provision import verify_invited_email


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mark a pending invited account's email verified after an independent check."
    )
    parser.add_argument("--user-id", type=UUID, required=True)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument(
        "--token-file",
        type=Path,
        required=True,
        help="New file used to transfer the rotated activation secret to the verified user",
    )
    args = parser.parse_args(argv)
    owner_url = os.environ.get("MIGRATION_DATABASE_URL")
    if not owner_url:
        parser.error("MIGRATION_DATABASE_URL with schema-owner credentials is required")
    settings = Settings(database_url=SecretStr(owner_url))
    db = Database(settings)
    try:
        token = verify_invited_email(
            db.sessions,
            tenant_id=args.tenant_id,
            user_id=args.user_id,
            email=args.email,
        ).get_secret_value()
        token_path: Path = args.token_file.resolve()
        with token_path.open("x", encoding="utf-8") as output:
            output.write(token)
            output.write("\n")
        os.chmod(token_path, 0o600)
        print(
            f"Verified invited account {args.user_id}; activation secret file created"
        )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
