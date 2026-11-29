"""First-administrator provisioning (run ONCE from a trusted machine; never part of the web service).

    python -m app.auth.bootstrap --email you@evolutyz.com --name "Your Name"            # asks for a password (hidden)
    python -m app.auth.bootstrap --email you@evolutyz.com --invite                       # prints a one-time invitation link instead

It connects with the normal runtime credentials (DATABASE_URL = the restricted evolutyz_app role): no owner or migrator access is
needed. It refuses to run when an active administrator already exists (use the admin screen to invite more people), unless
--allow-additional is given. The password is read with getpass: it is never a command-line argument, never echoed, never logged.
"""
import argparse
import asyncio
import getpass
import sys

from app.auth import service
from app.core.auth import Principal, Role
from app.core.config import settings
from app.core.exceptions import EvolutyzBaseException
from app.database.session import AsyncSessionLocal, async_engine


async def _run(args: argparse.Namespace) -> int:
    async with AsyncSessionLocal() as db:
        try:
            if args.invite:
                if not args.allow_additional and await service._active_admin_count(db) > 0:
                    print("An administrator already exists. Use the admin screen (or --allow-additional).", file=sys.stderr)
                    return 2
                tok, raw = await service.create_invite(db, Principal("bootstrap", frozenset({Role.ADMIN})), args.email, args.name, [Role.ADMIN.value])
                base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
                print(f"One-time administrator invitation for {tok.email} (valid {settings.INVITE_TTL_HOURS} hours, works once):")
                print(f"{base}/invite#t={raw}")
                if not base:
                    print("(PUBLIC_BASE_URL is not set: put your site address before '/invite'.)", file=sys.stderr)
                return 0
            password = getpass.getpass("Password (hidden, at least %d characters): " % settings.MIN_PASSWORD_LENGTH)
            if password != getpass.getpass("Repeat password: "):
                print("The passwords do not match.", file=sys.stderr)
                return 2
            user = await service.create_first_admin(db, args.email, password, args.name or args.email, allow_additional=args.allow_additional)
            print(f"Administrator created: {user.email}")
            return 0
        except EvolutyzBaseException as exc:
            print(f"Not created: {exc.message}", file=sys.stderr)
            return 2
        finally:
            await async_engine.dispose()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email", required=True)
    ap.add_argument("--name", default=None)
    ap.add_argument("--invite", action="store_true", help="print a one-time invitation link instead of setting a password here")
    ap.add_argument("--allow-additional", action="store_true", help="allow creating another administrator when one already exists")
    sys.exit(asyncio.run(_run(ap.parse_args())))


if __name__ == "__main__":
    main()
