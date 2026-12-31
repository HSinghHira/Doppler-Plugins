"""The one error whose text is meant for people."""


class VerifierError(Exception):
    """Something the person who asked can understand and act on."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status
