"""Command-line interface: score texts given as arguments or on stdin."""

from __future__ import annotations

import click
from ess_cli import (
    CliError,
    OutputMode,
    configure_output,
    emit_plain,
    emit_record,
    exit_codes_epilog,
    output_mode,
    output_options,
    read_target_records,
)

from . import EngineName, EngineUnavailableError, get_engine

_PREVIEW_CHARS = 60


def _human_line(label: str, compound: float, text: str) -> str:
    preview = " ".join(text.split())
    if len(preview) > _PREVIEW_CHARS:
        preview = preview[: _PREVIEW_CHARS - 3] + "..."
    return f"{label:<9} {compound:+.3f}  {preview}"


@click.command(epilog=exit_codes_epilog())
@click.version_option(package_name="ess-sentiment")
@output_options
@click.argument("texts", nargs=-1, required=True)
@click.option(
    "--engine",
    type=click.Choice([str(name) for name in EngineName]),
    default=str(EngineName.VADER),
    show_default=True,
    help="Scoring backend. 'transformer' needs the 'transformer' extra.",
)
@click.option(
    "--field",
    default="text",
    show_default=True,
    help="Key holding the text when a stdin line is a JSON record.",
)
@click.pass_context
def cli(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    as_json: bool,
    plain: bool,
    texts: tuple[str, ...],
    engine: str,
    field: str,
) -> None:
    """Score the sentiment of each TEXT, or of each stdin line when TEXT is -.

    Prints one record per text: label (positive, neutral, negative), compound
    score from -1 to 1, the positive/neutral/negative shares, and the engine.
    A JSON input record's "id" is carried through, so results join back to
    their source.

    \b
    Examples:
      ess-sentiment "Thanks, this is great!"
      ess-sentiment "Love it" "This is broken again"
      printf '%s\\n' "ship it" "blocked again" | ess-sentiment -
      some-tool list | ess-sentiment - --field body \\
        | jq -c 'select(.label == "negative")'
    """
    configure_output(ctx, as_json=as_json, plain=plain)
    try:
        scorer = get_engine(engine)
    except EngineUnavailableError as exc:
        raise CliError(
            str(exc),
            code="engine_unavailable",
            hint="ess-sentiment --engine vader -",
            allowed=[str(EngineName.VADER)],
        ) from exc

    mode = output_mode()
    for text, record in read_target_records(texts, field):
        result = scorer.analyze(text)
        if mode is OutputMode.JSON:
            emit_record(
                {
                    "id": None if record is None else record.get("id"),
                    "text": text,
                    **result.to_dict(),
                }
            )
        elif mode is OutputMode.PLAIN:
            emit_plain(result.label, f"{result.compound:.4f}", text)
        else:
            click.echo(_human_line(result.label, result.compound, text))
