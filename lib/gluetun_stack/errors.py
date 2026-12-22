"""Exception types the helper dispatcher maps to exit statuses."""

from __future__ import annotations


class UsageError(ValueError):
    """The command line itself is wrong, so the command's help is the way on."""


class CatalogError(Exception):
    """The Gluetun server catalog is missing or unusable."""


class CommandTimeout(Exception):
    """A bounded subprocess exceeded its deadline; timeout holds the seconds."""
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        super().__init__(f"command exceeded its {timeout:g}s deadline")
