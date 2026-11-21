"""Operational commands.

    python -m app.cli generate-secrets
    python -m app.cli create-admin --email admin@example.com   (prompts for password)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import os
import secrets
import sys


def generate_secrets() -> None:
    print(f"DV_MASTER_KEY={base64.b64encode(os.urandom(32)).decode()}")
    print(f"DV_API_KEY_PEPPER={secrets.token_urlsafe(48)}")
    print(f"DV_SESSION_SECRET={secrets.token_urlsafe(48)}")


async def _create_admin(email: str, password: str) -> None:
    from app.core.config import get_settings
    from app.core.kv import MemoryKV
    from app.infrastructure.db.session import build_engine, build_sessionmaker
    from app.services.admin_auth import AdminAuthService

    settings = get_settings()
    engine = build_engine(settings.database_url)
    try:
        async with build_sessionmaker(engine)() as session:
            admin = await AdminAuthService(session, MemoryKV(), settings).create_admin(email,
                                                                                    password)
            await session.commit()
            print(f"Created admin {admin.email} ({admin.id})")
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate-secrets", help="Print fresh secrets for .env")
    ca = sub.add_parser("create-admin", help="Create an admin user")
    ca.add_argument("--email", required=True)
    ca.add_argument("--password-env", help="Read the password from this env var (for automation)")
    args = parser.parse_args(argv)

    if args.cmd == "generate-secrets":
        generate_secrets()
        return 0
    if args.cmd == "create-admin":
        if args.password_env:
            password = os.environ.get(args.password_env, "")
        else:
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Repeat password: "):
                print("Passwords do not match", file=sys.stderr)
                return 1
        try:
            asyncio.run(_create_admin(args.email, password))
        except Exception as exc:  # surface validation errors plainly
            print(f"Error: {getattr(exc, 'message', exc)}", file=sys.stderr)
            return 1
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
