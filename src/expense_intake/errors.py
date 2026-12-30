"""Domain errors. They know nothing about HTTP; `http.py` maps them to responses."""


class DomainError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class UnauthorizedError(DomainError):
    pass


class NotFoundError(DomainError):
    pass


class ConflictError(DomainError):
    pass


class InvalidInputError(DomainError):
    pass


class RateLimitedError(DomainError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("rate_limited", "Demasiadas peticiones. Espera antes de reintentar.")
        self.retry_after_seconds = retry_after_seconds
