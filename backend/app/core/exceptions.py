from typing import Any, Optional
from fastapi import HTTPException, status


class EvolutyzBaseException(Exception):
    """Base exception for all Evolutyz platform exceptions."""

    def __init__(self, message: str, details: Optional[Any] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class DatabaseConnectionError(EvolutyzBaseException):
    """Raised when database connection or health check fails."""
    pass


class RedisConnectionError(EvolutyzBaseException):
    """Raised when Redis connection fails."""
    pass


class HarnessSecurityException(EvolutyzBaseException):
    """Raised when an action violates AI Harness security or permissions."""
    pass

