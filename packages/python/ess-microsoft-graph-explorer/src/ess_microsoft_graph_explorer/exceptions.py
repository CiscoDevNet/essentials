"""Errors raised while getting a token from Graph Explorer."""


class GraphExplorerError(Exception):
    """Graph Explorer did not hand over an access token."""


class SignInRequiredError(GraphExplorerError):
    """The saved browser session is signed out; a visible sign-in is needed."""
