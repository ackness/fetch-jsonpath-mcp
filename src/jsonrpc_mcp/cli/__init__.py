"""Command-line interface for fetch-jsonpath-mcp."""

from .app import main
from .errors import ExitCode

__all__ = ["ExitCode", "main"]
