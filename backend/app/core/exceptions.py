from typing import Any, Optional
from fastapi import HTTPException, status


class EvolutyzBaseException(Exception):
    """Base exception for all Evolutyz platform exceptions."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "EVOLUTYZ_ERROR"

    def __init__(self, message: str, details: Optional[Any] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict:
        return {"error": self.message, "code": self.code, "details": self.details}


class DatabaseConnectionError(EvolutyzBaseException):
    """Raised when database connection or health check fails."""
    pass


class RedisConnectionError(EvolutyzBaseException):
    """Raised when Redis connection fails."""
    pass


class HarnessSecurityException(EvolutyzBaseException):
    """Raised when an action violates AI Harness security or permissions."""
    pass



class AuthenticationError(EvolutyzBaseException):
    """Raised when a request carries no valid credentials."""
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "AUTHENTICATION_REQUIRED"


class AuthorizationError(EvolutyzBaseException):
    """Raised when an authenticated principal lacks the required role."""
    status_code = status.HTTP_403_FORBIDDEN
    code = "FORBIDDEN"


class SeparationOfDutiesError(AuthorizationError):
    """Raised when an author tries to review (approve/reject) their own constitution version."""
    code = "SEPARATION_OF_DUTIES"


class NotFoundError(EvolutyzBaseException):
    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"


class ConflictError(EvolutyzBaseException):
    """Raised on an invalid state transition or a uniqueness conflict."""
    status_code = status.HTTP_409_CONFLICT
    code = "CONFLICT"


class DomainValidationError(EvolutyzBaseException):
    """Raised when a request is well-formed but violates domain rules."""
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "VALIDATION_FAILED"


class EvidencePolicyError(DomainValidationError):
    """A retrieval request tried to relax a mandatory governance rule (e.g. external marketing + superseded)."""
    code = "EVIDENCE_POLICY_VIOLATION"


class NoApprovedConstitutionError(NotFoundError):
    """No approved, active Brand Constitution exists for the requested scope.

    Callers must treat this as a hard stop: brand rules are never invented or substituted.
    """
    code = "NO_APPROVED_CONSTITUTION"


class PayloadTooLargeError(EvolutyzBaseException):
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    code = "FILE_TOO_LARGE"


class UnsupportedFileError(EvolutyzBaseException):
    """Unsupported or mismatching file type / extension / content."""
    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    code = "UNSUPPORTED_FILE"


class CrawlNotPermittedError(EvolutyzBaseException):
    """The source may not be crawled (unapproved, approved-access-only, or restricted domain)."""
    status_code = status.HTTP_403_FORBIDDEN
    code = "CRAWL_NOT_PERMITTED"


class InsufficientEvidenceError(DomainValidationError):
    """No governed, externally usable evidence matched the request. Agents must stop; they never write from memory."""
    code = "INSUFFICIENT_EVIDENCE"


class LLMUnavailableError(EvolutyzBaseException):
    """The language model is not configured or did not return a usable answer."""
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "LLM_UNAVAILABLE"


class DraftRejectedError(DomainValidationError):
    """The generated draft violated a brand rule that blocks saving (banned phrase, prohibited claim, no grounding)."""
    code = "DRAFT_VIOLATES_BRAND_RULES"
