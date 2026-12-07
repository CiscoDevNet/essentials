"""Exceptions raised by ess-sentiment."""


class SentimentError(Exception):
    """Base class for ess-sentiment errors."""


class EngineUnavailableError(SentimentError):
    """The requested engine's optional dependencies are not installed."""
