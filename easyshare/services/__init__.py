class PermissionDenied(Exception):
    """The actor is not allowed to perform the operation."""


class ValidationError(Exception):
    """Input was rejected. `key` is a translation key."""

    def __init__(self, key: str, **params):
        super().__init__(key)
        self.key = key
        self.params = params
