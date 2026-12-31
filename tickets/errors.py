"""Problems worth explaining to the person who ran into them."""


class TicketError(Exception):
    """An expected failure. The message is shown to the member or operator."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        # The HTTP status used when the dashboard asked.
        self.status = status
