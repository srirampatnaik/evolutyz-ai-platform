#!/usr/bin/env python3
"""Derive the connection strings you need from the ONE string Neon shows you, without ever printing a password.

    python scripts/hosted/neon_urls.py save            # reads NEON_OWNER_DIRECT_URL from ~/.config/evolutyz/hosted.env, writes the derived URLs into the same file (re-run after any password change)
    python scripts/hosted/neon_urls.py app | pbcopy    # puts the HOSTED service's DATABASE_URL (pooled, evolutyz_app) on the clipboard: paste it into Render

Neon pooled host = the direct host with "-pooler" after the endpoint id (ep-xxx.region... -> ep-xxx-pooler.region...).
Nothing secret is written to the terminal; the file is mode 600 and lives outside the repository.
"""
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

F = Path.home() / ".config" / "evolutyz" / "hosted.env"


def load() -> dict:
    env = {}
    for line in F.read_text().splitlines():
        m = re.match(r"export (\w+)='(.*)'$", line.strip())
        if m:
            env[m.group(1)] = m.group(2)
    return env


def write_exports(path: Path, values: dict) -> None:
    """Replace (never duplicate) the named export lines, whatever the file's final newline looks like; atomic, mode 600."""
    kept = [ln for ln in path.read_text().splitlines() if not any(ln.strip().startswith(f"export {k}=") for k in values)]
    tmp = path.with_name(path.name + ".tmp")
    tmp.touch(mode=0o600)
    tmp.chmod(0o600)
    tmp.write_text("\n".join(kept + [f"export {k}='{v}'" for k, v in values.items()]) + "\n")
    tmp.replace(path)


def build(env: dict, role: str, password: str, pooled: bool) -> str:
    u = urlsplit(env["NEON_OWNER_DIRECT_URL"])
    host = u.hostname or ""
    if pooled and "-pooler" not in host:
        host = re.sub(r"^(ep-[a-z0-9-]+?)(\.)", r"\1-pooler\2", host, count=1)
    db = u.path.lstrip("/") or "neondb"
    return f"postgresql://{role}:{quote(password, safe='')}@{host}/{db}?sslmode=require"


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("save", "app", "migrator"):
        sys.exit(__doc__)
    env = load()
    for k in ("NEON_OWNER_DIRECT_URL", "EVOLUTYZ_APP_PASSWORD", "EVOLUTYZ_MIGRATOR_PASSWORD"):
        if not env.get(k):
            sys.exit(f"{k} is missing from {F}")
    app = build(env, "evolutyz_app", env["EVOLUTYZ_APP_PASSWORD"], pooled=True)
    mig = build(env, "evolutyz_migrator", env["EVOLUTYZ_MIGRATOR_PASSWORD"], pooled=False)
    if sys.argv[1] == "app":
        print(app, end="")
    elif sys.argv[1] == "migrator":
        print(mig, end="")
    else:
        write_exports(F, {"MIGRATION_DATABASE_URL": mig, "MIGRATION_ROLE": "evolutyz_owner", "HOSTED_DATABASE_URL": app})
        print("Saved MIGRATION_DATABASE_URL (direct, migrator), MIGRATION_ROLE and HOSTED_DATABASE_URL (pooled, runtime) to", F)
        print("pooled host looks right:", "-pooler" in app.split("@")[1])


if __name__ == "__main__":
    main()
