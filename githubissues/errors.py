class IssueError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class GitHubError(IssueError):
    """GitHub did not do what it was asked.

    `unclear` means that it may have done it all the same, `refused` that the
    same text will not be accepted later either, and `wait` is how many seconds
    GitHub wants to be left alone.
    """

    def __init__(self, message: str, *, unclear: bool = False, refused: bool = False, wait: int = 0):
        super().__init__(message, 502)
        self.unclear, self.refused, self.wait = unclear, refused, wait
