"""Errors raised by the common foundations. Callers fail closed on all of them."""


class SvetrixError(Exception):
    """Base class for Svetrix errors."""


class HashingError(SvetrixError):
    """A value or path cannot be hashed deterministically."""


class ManifestError(SvetrixError):
    """A run manifest is missing fields, has wrong types, or fails its integrity check."""
