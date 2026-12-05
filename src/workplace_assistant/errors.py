"""Domain exceptions, mapped to HTTP status codes by the API layer."""


class AppError(Exception):
    status_code = 400


class NotFoundError(AppError):
    status_code = 404


class InvalidActionError(AppError):
    """A proposed or approved action failed deterministic validation, or is in the wrong state."""

    status_code = 409

    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


class LLMUnavailableError(AppError):
    """The model server could not be reached or timed out."""

    status_code = 503


class LLMOutputError(AppError):
    """The model returned output that failed validation after all retries."""

    status_code = 502
