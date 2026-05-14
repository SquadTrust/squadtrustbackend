"""Squad API exception types."""

from __future__ import annotations


class SquadAPIError(Exception):
    """Raised when Squad returns a non-2xx response or a network error occurs."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: dict | str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body

    def __repr__(self) -> str:
        return (
            f"SquadAPIError(status_code={self.status_code!r}, "
            f"message={str(self)!r})"
        )
