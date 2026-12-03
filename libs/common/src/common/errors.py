"""One error model for every service.

Code raises an `AppError` subclass with a message written for the end user. Each
edge (MCP tool, A2A wrapper, BFF route) translates it once into its own wire
format. Anything else becomes `internal_error` with a reference id that is also
logged, so a user can quote it and an operator can find the stack trace.
"""

import logging
import uuid
from collections.abc import Callable


class AppError(Exception):
    """A failure the user may see. `user_message` is safe to show; `detail` is for logs only."""

    status: int = 500
    code: str = "internal_error"
    default_message: str = "Something went wrong. Please try again."

    def __init__(self, user_message: str | None = None, *, detail: str | None = None, code: str | None = None):
        self.user_message = user_message or self.default_message
        self.detail = detail
        if code:
            self.code = code
        super().__init__(f"{self.code}: {self.user_message}" + (f" ({detail})" if detail else ""))

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.user_message}


class InvalidInput(AppError):
    status, code, default_message = 400, "invalid_input", "The request is not valid."


class NotFound(AppError):
    status, code, default_message = 404, "not_found", "That item does not exist."


class Conflict(AppError):
    status, code, default_message = 409, "conflict", "That action conflicts with the current state. Please retry."


class UpstreamError(AppError):
    status, code, default_message = 502, "upstream_error", "A service we depend on failed. Please try again."


class Unavailable(AppError):
    status, code, default_message = 503, "unavailable", "The service is not available right now. Try again shortly."


Classifier = Callable[[BaseException], AppError | None]


def as_app_error(exc: BaseException, log: logging.Logger, classify: Classifier | None = None) -> AppError:
    """Turn any exception into an AppError, logging it once.

    `classify` maps known third-party exceptions (e.g. httpx or model errors) to an
    AppError; unknown ones become `internal_error` with a reference id.
    """
    error = exc if isinstance(exc, AppError) else (classify(exc) if classify else None)
    if error is not None:
        log.warning("error code=%s message=%r detail=%r", error.code, error.user_message, error.detail or repr(exc))
        return error
    ref = uuid.uuid4().hex[:8]
    log.error("unexpected error ref=%s", ref, exc_info=exc)
    return AppError(f"Something went wrong (reference {ref}). Please try again.", detail=repr(exc))
