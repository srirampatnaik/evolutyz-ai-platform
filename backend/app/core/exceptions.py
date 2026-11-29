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


class BadOriginError(AuthorizationError):
    """A state-changing request whose Origin header is not this site."""
    code = "BAD_ORIGIN"


class CsrfError(AuthorizationError):
    """A state-changing session request without a valid CSRF token."""
    code = "CSRF_FAILED"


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


class LLMNotConfiguredError(LLMUnavailableError):
    """The selected text provider has no API key / is not configured. Nothing is sent anywhere."""
    code = "LLM_NOT_CONFIGURED"


class LLMAuthError(LLMUnavailableError):
    """The provider rejected the API key or the account may not use the model."""
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "LLM_AUTH_FAILED"


class LLMRateLimitedError(LLMUnavailableError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "LLM_RATE_LIMITED"


class LLMTimeoutError(LLMUnavailableError):
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    code = "LLM_TIMEOUT"


class LLMProviderError(LLMUnavailableError):
    """The provider failed (5xx, overloaded) or rejected the request (unknown model, invalid request)."""
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "LLM_PROVIDER_ERROR"


class LLMBadResponseError(LLMUnavailableError):
    """The provider answered, but not with usable, valid, complete JSON of the required shape."""
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "LLM_BAD_RESPONSE"


class LLMRefusedError(LLMUnavailableError):
    """The model declined the request (safety refusal). Nothing is retried on another model."""
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "LLM_REFUSED"


class DraftRejectedError(DomainValidationError):
    """The generated draft violated a brand rule that blocks saving (banned phrase, prohibited claim, no grounding)."""
    code = "DRAFT_VIOLATES_BRAND_RULES"


class DuplicateGenerationError(ConflictError):
    """The same person just asked for the same draft (double click, page reload, retry). Nothing new is generated."""
    code = "DUPLICATE_REQUEST"


class GenerationInProgressError(ConflictError):
    code = "GENERATION_IN_PROGRESS"


class QuotaExceededError(EvolutyzBaseException):
    """A per-user or global usage limit was reached BEFORE any paid call was made (nothing was spent)."""
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "QUOTA_EXCEEDED"
