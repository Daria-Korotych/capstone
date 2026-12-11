class ApiError(Exception):
    """Mapped by the coordinator to {"error", "detail"?, **extra}; backends may raise it too."""

    def __init__(
        self, status: int, error: str, detail: str | None = None, *, cause: str = "", **extra
    ) -> None:
        self.status = status
        self.cause = cause  # logged, never sent: why a 5xx happened upstream
        self.body = {"error": error, **({"detail": detail} if detail else {}), **extra}
