"""Unified deterministic CLI entrypoint for AuMo."""

from __future__ import annotations

import typer

from aumo.cli.account_cmd import account_app, profile_app
from aumo.cli.admob_cmd import admob_app
from aumo.cli.domain_cmds import app_cmd, mediation_app, placement_app, tools_app
from aumo.cli.monety_cmd import monety_app
from aumo.cli.run_cmd import run_app
from aumo.cli.sys_cmd import cmd_restart, cmd_start, cmd_status, cmd_stop, sys_app
from aumo.cli.template_cmd import template_app

app = typer.Typer(
    name="aumo",
    help="AuMo clean-room monetization automation CLI.",
    no_args_is_help=True,
)
app.add_typer(sys_app, name="sys")
app.add_typer(account_app, name="account")
app.add_typer(profile_app, name="profile")
app.add_typer(template_app, name="template")
app.add_typer(app_cmd, name="app")
app.add_typer(placement_app, name="placement")
app.add_typer(mediation_app, name="mediation")
app.add_typer(tools_app, name="tools")
app.add_typer(admob_app, name="admob")
app.add_typer(run_app, name="run")
app.add_typer(monety_app, name="monety")
app.command("start")(cmd_start)
app.command("stop")(cmd_stop)
app.command("restart")(cmd_restart)
app.command("status")(cmd_status)


if __name__ == "__main__":
    app()
