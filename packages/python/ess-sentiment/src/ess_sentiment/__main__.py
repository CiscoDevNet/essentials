"""Entry point for ``python -m ess_sentiment``."""

from ess_sentiment.cli import cli


def main() -> None:
    cli()  # pylint: disable=no-value-for-parameter


if __name__ == "__main__":
    main()
