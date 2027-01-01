"""The error that reaches the person who caused it."""


class BirthdayError(Exception):
    """Something expected went wrong. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status
