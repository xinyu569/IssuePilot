from __future__ import annotations

import typer

from issuepilot.core.runner import main as legacy_main

app = typer.Typer(help="IssuePilot issue-to-patch workflows.", no_args_is_help=True)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def legacy(ctx: typer.Context) -> None:
    """Run the legacy state-machine CLI."""
    raise typer.Exit(legacy_main(list(ctx.args)))
