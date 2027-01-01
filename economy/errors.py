class ShopError(Exception):
    """Something the member or staff can act on. The message is shown to them."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status
