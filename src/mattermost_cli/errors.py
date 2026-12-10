class CLIError(Exception):
    """A safe, user-facing error; never include credentials or HTTP bodies."""

    def __init__(self, code, message, details=None):
        self.code = code
        self.details = details
        super().__init__(message)
