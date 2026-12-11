"""``homelab-api`` command line: server-side account bootstrap.

The API has no sign-up. Run these on the server (or as a Kubernetes Job) instead::

    homelab-api create-admin --family "Familia Pérez" --username mama --display-name "Mamá"
    homelab-api set-password --username sofia

Passwords are prompted for, or read from stdin with ``--password-stdin``, never taken
as arguments (they would end up in shell history and process lists).
"""

import argparse
import asyncio
import getpass
import sys

from pydantic import TypeAdapter, ValidationError

from homelab_api.core import redis as redis_core
from homelab_api.core.db import SessionLocal, engine
from homelab_api.core.errors import ApiError
from homelab_api.modules.users import service
from homelab_api.modules.users.schemas import Password, Username

_username = TypeAdapter(Username)
_password = TypeAdapter(Password)


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Repeat password: ") != password:
            raise SystemExit("Passwords don't match.")
    try:
        return _password.validate_python(password)
    except ValidationError as exc:
        raise SystemExit(f"Invalid password: {exc.errors()[0]['msg']}") from exc


def _parse_username(value: str) -> str:
    try:
        return _username.validate_python(value)
    except ValidationError as exc:
        raise argparse.ArgumentTypeError(
            "3–32 characters: lowercase letters, digits, '.', '_' or '-'"
        ) from exc


async def _create_admin(args: argparse.Namespace, password: str) -> str:
    async with SessionLocal() as session:
        user = await service.create_family_with_admin(
            session,
            family_name=args.family,
            username=args.username,
            display_name=args.display_name,
            password=password,
        )
    return f"Created family {args.family!r} and ADMIN {user.username!r} ({user.id})."


async def _set_password(args: argparse.Namespace, password: str) -> str:
    async with SessionLocal() as session:
        user = await service.set_password(
            session, redis_core.get_redis(), username=args.username, password=password
        )
    return f"Password changed for {user.username!r}; all their sessions were signed out."


async def _run(args: argparse.Namespace, password: str) -> str:
    try:
        return await args.handler(args, password)
    finally:
        await engine.dispose()
        await redis_core.close()


def main(argv: list[str] | None = None) -> None:
    """Entry point of the ``homelab-api`` command.

    Args:
        argv: Arguments without the program name; defaults to ``sys.argv[1:]``.
    """
    parser = argparse.ArgumentParser(prog="homelab-api", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(required=True, metavar="command")

    create = commands.add_parser("create-admin", help="Create a family and its first ADMIN.")
    create.add_argument("--family", required=True, help="Name of the household.")
    create.add_argument("--username", required=True, type=_parse_username)
    create.add_argument("--display-name", required=True, help="Name shown in the app.")
    create.set_defaults(handler=_create_admin)

    reset = commands.add_parser(
        "set-password", help="Reset a user's password and sign them out everywhere."
    )
    reset.add_argument("--username", required=True, type=_parse_username)
    reset.set_defaults(handler=_set_password)

    for sub in (create, reset):
        sub.add_argument(
            "--password-stdin", action="store_true", help="Read the password from stdin."
        )

    args = parser.parse_args(argv)
    password = _read_password(args.password_stdin)
    try:
        print(asyncio.run(_run(args, password)))
    except ApiError as exc:
        raise SystemExit(f"Error: {exc.detail}") from exc


if __name__ == "__main__":
    main()
