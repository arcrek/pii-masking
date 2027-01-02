"""Authentication and password hashing utilities (BE-01).

Implements:
- Argon2id password hashing with bcrypt fallback
- Constant-time password verification
"""

from __future__ import annotations

# Prefer Argon2id per System Architecture (system-architecture.md §6 & R2.3)
try:
    from argon2 import PasswordHasher
    from argon2.exceptions import VerifyMismatchError
    _ARGON2_HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
except ImportError:
    _ARGON2_HASHER = None
    VerifyMismatchError = Exception  # type: ignore[assignment, misc]

# Optionalize bcrypt import consistently
try:
    import bcrypt
except ImportError:
    bcrypt = None


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id if available, falling back to bcrypt."""
    if not password:
        raise ValueError("Password cannot be empty.")
    encoded = password.encode("utf-8")
    if len(encoded) > 1024:
        raise ValueError("Password exceeds maximum allowed length.")

    if _ARGON2_HASHER is not None:
        return _ARGON2_HASHER.hash(password)

    if bcrypt is None:
        raise RuntimeError("No secure password hashing library available (argon2-cffi or bcrypt required).")

    if len(encoded) > 72:
        raise ValueError("Password exceeds maximum bcrypt length of 72 bytes.")
    salt = bcrypt.gensalt(rounds=12)
    hashed = bcrypt.hashpw(encoded, salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id or bcrypt hash."""
    if not plain_password or not hashed_password:
        return False

    is_argon2 = hashed_password.startswith("$argon2id$") or hashed_password.startswith("$argon2i$")

    if is_argon2:
        if _ARGON2_HASHER is None:
            raise RuntimeError("argon2-cffi is required to verify Argon2 password hashes.")
        try:
            return _ARGON2_HASHER.verify(hashed_password, plain_password)
        except VerifyMismatchError:
            return False
        except (ValueError, TypeError):
            return False

    # Otherwise assume bcrypt hash
    if bcrypt is None:
        raise RuntimeError("bcrypt is required to verify bcrypt password hashes.")
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False
