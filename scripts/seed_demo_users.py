#!/usr/bin/env python3
"""CLI seeder script to populate demo accounts with securely hashed passwords (BE-01).

Passwords are read from environment variables or randomly generated at runtime.
No plaintext credentials are hardcoded or committed to version control.
Plaintext passwords are never echoed to stdout (preventing CI/Docker log leaks).

Usage:
  python3 scripts/seed_demo_users.py [--json] [--show-generated] [--apply-db]
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

# Add repo root to sys.path
repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from app.security.auth import hash_password  # noqa: E402

DEFAULT_USER_SPECS = [
    {
        "id": "u-admin-001",
        "username": "admin",
        "env_var": "DEMO_ADMIN_PASSWORD",
        "role": "admin",
    },
    {
        "id": "u-reviewer-001",
        "username": "reviewer",
        "env_var": "DEMO_REVIEWER_PASSWORD",
        "role": "reviewer",
    },
    {
        "id": "u-demo-001",
        "username": "demo_user",
        "env_var": "DEMO_USER_PASSWORD",
        "role": "viewer",
    },
]


def generate_seed_data() -> tuple[list[dict], dict[str, str], dict[str, bool]]:
    """Generate user seed objects with hashed passwords.

    Returns:
        (records, plain_passwords, is_generated_flags)
    """
    seeded_records = []
    plain_passwords = {}
    is_generated = {}

    for spec in DEFAULT_USER_SPECS:
        env_val = os.environ.get(spec["env_var"])
        if env_val:
            plain = env_val
            was_gen = False
        else:
            plain = secrets.token_urlsafe(16)
            was_gen = True

        pw_hash = hash_password(plain)
        seeded_records.append({
            "id": spec["id"],
            "username": spec["username"],
            "password_hash": pw_hash,
            "role": spec["role"],
            "is_active": True,
        })
        plain_passwords[spec["username"]] = plain
        is_generated[spec["username"]] = was_gen

    return seeded_records, plain_passwords, is_generated


def seed_users_to_db(seed_records: list[dict[str, Any]], database_url: str) -> int:
    """Upsert seeded demo users into PostgreSQL/SQLite using UserORM."""
    from sqlalchemy import select

    from app.db.models import UserORM
    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(database_url)
    session_factory = create_session_factory(engine)
    upserted = 0
    try:
        with session_factory() as db:
            for rec in seed_records:
                existing = db.execute(
                    select(UserORM).where(UserORM.username == rec["username"])
                ).scalar_one_or_none()
                if existing is None:
                    db.add(
                        UserORM(
                            id=rec["id"],
                            username=rec["username"],
                            password_hash=rec["password_hash"],
                            role=rec["role"],
                            is_active=rec["is_active"],
                        )
                    )
                else:
                    existing.password_hash = rec["password_hash"]
                    existing.role = rec["role"]
                    existing.is_active = rec["is_active"]
                upserted += 1
            db.commit()
    finally:
        engine.dispose()
    return upserted


def main() -> None:
    seed_records, plain_passwords, is_generated = generate_seed_data()

    if "--apply-db" in sys.argv:
        from config.system_config import get_config

        cfg = get_config()
        if not cfg.database_url.strip():
            sys.stderr.write("ERROR: DATABASE_URL must be configured when using --apply-db.\n")
            sys.exit(1)
        count = seed_users_to_db(seed_records, cfg.database_url)
        print(f"Upserted {count} demo user(s) into database.")

    if "--json" in sys.argv:
        # Structured JSON containing only safe hash records
        print(json.dumps(seed_records, indent=2))
    else:
        # Safe stdout output: never print plain passwords to stdout
        print("Generated demo users with secure password hashes:")
        for r in seed_records:
            u = r["username"]
            src = "env" if not is_generated[u] else "generated"
            print(f" - [{r['role'].upper()}] {u} (ID: {r['id']}, source: {src})")
            print(f"   Hash: {r['password_hash'][:24]}...")

    # Display generated passwords only on explicit request to stderr (never stdout)
    if "--show-generated" in sys.argv:
        generated_users = [u for u, was_gen in is_generated.items() if was_gen]
        if generated_users:
            sys.stderr.write("\nGenerated random credentials (keep safe!):\n")
            for u in generated_users:
                sys.stderr.write(f" - {u}: {plain_passwords[u]}\n")


if __name__ == "__main__":
    main()
