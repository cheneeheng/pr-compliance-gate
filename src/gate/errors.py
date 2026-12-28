"""Domain exception hierarchy. The API layer maps these to HTTP status codes."""

from __future__ import annotations


class GateError(Exception):
    """Base class for all domain errors."""


class FixtureError(GateError):
    """A sample-PR fixture is missing or malformed. Maps to HTTP 422."""


class ReviewNotFoundError(GateError):
    """No review exists for the given thread_id. Maps to HTTP 404."""


class NoPendingDecisionError(GateError):
    """The thread is not interrupted at the human gate. Maps to HTTP 409."""


class InvalidPRRefError(GateError):
    """A pull-request reference could not be parsed. Maps to HTTP 422."""


class SourceNotFoundError(GateError):
    """The repository or pull request does not exist, or the token cannot see it. HTTP 404."""


class SourceForbiddenError(GateError):
    """GitHub rejected the token, or it lacks the scope to read this pull request. HTTP 403."""


class SourceUnavailableError(GateError):
    """GitHub could not be reached, is rate limiting, or failed to answer. HTTP 503."""


class MissingKeyError(GateError):
    """No key for the Anthropic API is set. HTTP 503."""

    def __init__(self, then: str = "") -> None:
        super().__init__(
            "ANTHROPIC_API_KEY is not set. Set it in the environment or in a .env file in the "
            f"working folder{then}"
        )


class IncompleteAnswerError(GateError):
    """A model stopped before its answer was complete. A specialist's rules become undecided."""


class ReviewError(GateError):
    """``review_pull_request`` could not review the pull request. The message is the cause."""


class PolicyIndexError(GateError):
    """The policy index or corpus is missing, malformed, or has an unlabelled heading.

    Raised at startup by ``validate_policy_index``, so it fails the process rather than a review.
    """


class StateVersionError(GateError):
    """The checkpoint database was written by an incompatible ``GATE_STATE_VERSION``."""
