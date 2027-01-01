class GamesError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class SourceError(GamesError):
    """A website gave no usable answer. Trying again later can help."""

    def __init__(self, message: str):
        super().__init__(message, 502)
