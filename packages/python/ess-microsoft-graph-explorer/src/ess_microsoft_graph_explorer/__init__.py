"""Get a Microsoft Graph access token from Graph Explorer's browser session."""

from .exceptions import GraphExplorerError, SignInRequiredError
from .token import GRAPH_EXPLORER_URL, GraphExplorerToken, get_token, token_expiry

__version__ = "0.1.0"

__all__ = [
    "GRAPH_EXPLORER_URL",
    "GraphExplorerError",
    "GraphExplorerToken",
    "SignInRequiredError",
    "get_token",
    "token_expiry",
]
