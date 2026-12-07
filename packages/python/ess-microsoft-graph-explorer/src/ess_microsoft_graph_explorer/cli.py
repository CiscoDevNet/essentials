"""Command-line interface for ess-microsoft-graph-explorer."""

from __future__ import annotations

import shlex
from pathlib import Path

import click
from ess_browser import profile_dir_display
from ess_cli import (
    CliError,
    ExitCode,
    OutputMode,
    configure_output,
    emit_record,
    exit_codes_epilog,
    output_mode,
    output_options,
    utc_timestamp,
)

from .exceptions import GraphExplorerError, SignInRequiredError
from .token import TOOL_NAME, get_token


def _sign_in_hint(profile_dir: Path | None) -> str:
    hint = f"{TOOL_NAME} token --headed"
    if profile_dir is not None:
        hint += f" --profile-dir {shlex.quote(str(profile_dir))}"
    return hint


@click.group(epilog=exit_codes_epilog(ExitCode.AUTH))
@click.version_option(package_name=TOOL_NAME)
@output_options
@click.pass_context
def cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    """Get a Microsoft Graph access token from Graph Explorer.

    Drives Graph Explorer in a saved Chrome profile and reads the token it
    sends to Microsoft Graph. Sign in once with --headed; later runs are
    headless.

    \b
    Examples:
      ess-microsoft-graph-explorer token --headed
      ess-microsoft-graph-explorer token | jq -r .expires_at
    """
    configure_output(ctx, as_json=as_json, plain=plain)


@cli.command()
@click.option(
    "--headed",
    is_flag=True,
    help="Show the browser window and sign in if the session is signed out.",
)
@click.option(
    "--profile-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=f"Browser profile directory. Default: {profile_dir_display(TOOL_NAME)}",
)
def token(headed: bool, profile_dir: Path | None) -> None:
    """Print a Microsoft Graph access token.

    Piped, prints one JSON object with access_token and expires_at. On a
    terminal, or with --plain, prints only the token. Exits 4 when the saved
    session is signed out; rerun with --headed to sign in.

    \b
    Examples:
      ess-microsoft-graph-explorer token --headed
      ess-microsoft-graph-explorer token | jq -r .expires_at
      TOKEN="$(ess-microsoft-graph-explorer --plain token)"
      GRAPH_TOKEN_COMMAND="ess-microsoft-graph-explorer --json token" ess-outlook list
    """
    click.echo("Getting a token from Graph Explorer...", err=True)
    try:
        result = get_token(headed=headed, profile_dir=profile_dir)
    except SignInRequiredError as exc:
        raise CliError(
            str(exc),
            code="sign_in_required",
            hint=_sign_in_hint(profile_dir),
            exit_code=ExitCode.AUTH,
        ) from exc
    except GraphExplorerError as exc:
        raise CliError(str(exc), code="token_unavailable") from exc

    if output_mode() is OutputMode.JSON:
        emit_record(
            {
                "access_token": result.access_token,
                "expires_at": utc_timestamp(result.expires_at),
            }
        )
        return
    click.echo(result.access_token)
    if output_mode() is OutputMode.HUMAN:
        click.echo(f"Expires at {utc_timestamp(result.expires_at)}", err=True)
