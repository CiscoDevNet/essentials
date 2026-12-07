"""Entry point for ``python -m ess_microsoft_graph_explorer``."""

from ess_microsoft_graph_explorer.cli import cli


def main() -> None:
    cli()  # pylint: disable=no-value-for-parameter


if __name__ == "__main__":
    main()
