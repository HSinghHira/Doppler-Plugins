class AlertError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class SourceError(AlertError):
    """A platform gave no usable answer.

    `kind` is "missing" when the account does not exist, "key" when the key is
    absent or refused, and "temporary" when trying again later can help.
    """

    def __init__(self, message: str, kind: str = "temporary", retry_after: int = 0):
        super().__init__(message, 502 if kind == "temporary" else 400)
        self.kind = kind
        self.retry_after = retry_after
