"""Argon2id password hashing and the password policy.

Hashing is memory-hard, so it runs in a worker thread behind a small semaphore: on a 0.1-CPU / 512 MB host a burst of
sign-ins must neither block the event loop nor allocate many 32 MiB hashing buffers at once. Unknown users are verified
against a dummy hash so the response time does not reveal whether an address has an account."""
from __future__ import annotations

import asyncio
import re
from typing import Optional

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings
from app.core.exceptions import DomainValidationError

_hasher: Optional[PasswordHasher] = None
_dummy: Optional[str] = None
_sem: Optional[asyncio.Semaphore] = None
_sem_loop: Optional[asyncio.AbstractEventLoop] = None

_COMMON = {"password", "passw0rd", "123456789012", "qwertyuiop12", "letmein12345", "administrator", "welcome12345",
           "evolutyz12345", "evolutyz2026", "changeme1234", "iloveyou1234"}


def hasher() -> PasswordHasher:
    global _hasher
    if _hasher is None:
        _hasher = PasswordHasher(time_cost=settings.ARGON2_TIME_COST, memory_cost=settings.ARGON2_MEMORY_KIB,
                                 parallelism=settings.ARGON2_PARALLELISM, type=Type.ID)
    return _hasher


def _semaphore() -> asyncio.Semaphore:
    global _sem, _sem_loop
    loop = asyncio.get_running_loop()
    if _sem is None or _sem_loop is not loop:
        _sem, _sem_loop = asyncio.Semaphore(max(1, settings.ARGON2_MAX_CONCURRENT)), loop
    return _sem


def validate_password(password: str, email: str = "") -> None:
    """Length-based policy (NIST 800-63B style): no composition rules, but a real minimum and a short deny-list."""
    problems = []
    if len(password) < settings.MIN_PASSWORD_LENGTH:
        problems.append(f"at least {settings.MIN_PASSWORD_LENGTH} characters")
    if len(password) > 128:
        problems.append("at most 128 characters")
    low = password.lower()
    local = email.split("@")[0].lower() if email else ""
    if low in _COMMON or (email and low == email.lower()) or (local and len(local) >= 4 and low == local):
        problems.append("not an obvious or common password")
    if re.fullmatch(r"(.)\1+", password or ""):
        problems.append("not one repeated character")
    if problems:
        raise DomainValidationError("Choose a stronger password: " + ", ".join(problems) + ".", {"field": "password"})


async def hash_password(password: str) -> str:
    async with _semaphore():
        return await asyncio.to_thread(hasher().hash, password)


async def verify_password(stored_hash: Optional[str], password: str) -> bool:
    """Constant-work verification: with no stored hash it still performs a real Argon2 verification (dummy) and returns False."""
    global _dummy
    h = stored_hash
    if not h or h.startswith("!"):                    # no password (passwordless account): same work as a wrong password
        if _dummy is None:
            _dummy = await hash_password("not-a-real-password-for-timing-only")
        h = _dummy
    async with _semaphore():
        try:
            ok = await asyncio.to_thread(hasher().verify, h, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
    return bool(ok) and bool(stored_hash) and not stored_hash.startswith("!")


def needs_rehash(stored_hash: str) -> bool:
    try:
        return hasher().check_needs_rehash(stored_hash)
    except Exception:
        return False
