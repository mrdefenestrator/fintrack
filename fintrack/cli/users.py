"""`fintrack user`: the accounts that can sign in to the web UI (#175).

The CLI works on the database file directly, so it needs no sign-in — which
also makes it the way back in after a forgotten password.
"""

import sys

import click

from fintrack.auth import AuthError, UserStore
from fintrack.cli.helpers import echo_table, pass_cli
from fintrack.core.models import auth_schema


def _store(cli) -> UserStore:
    return UserStore(cli.engine, auth_schema)


def _read_password(password_stdin: bool) -> str:
    if password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    return click.prompt("Password", hide_input=True, confirmation_prompt=True)


_password_stdin = click.option(
    "--password-stdin",
    is_flag=True,
    help="Read the password from the first line of stdin (for scripts)",
)


@click.group()
def user():
    """Manage who can sign in to the web UI."""


@user.command("list")
@pass_cli
def user_list(cli):
    users = _store(cli).list_users()
    if not users:
        click.echo("No users. Add one with `fintrack user add <name>`.")
        return
    rows = [
        (
            u["username"],
            u["created_at"].strftime("%Y-%m-%d") if u["created_at"] else "-",
            u["last_login_at"].strftime("%Y-%m-%d %H:%M")
            if u["last_login_at"]
            else "-",
        )
        for u in users
    ]
    echo_table(rows, ("User", "Created", "Last sign-in (UTC)"), ("left",) * 3)


@user.command("add")
@click.argument("username")
@_password_stdin
@pass_cli
def user_add(cli, username, password_stdin):
    """Add a user who can sign in."""
    try:
        created = _store(cli).add_user(username, _read_password(password_stdin))
    except AuthError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Added user: {created['username']}")


@user.command("passwd")
@click.argument("username")
@_password_stdin
@pass_cli
def user_passwd(cli, username, password_stdin):
    """Set a user's password; signs them out everywhere."""
    try:
        _store(cli).set_password(username, _read_password(password_stdin))
    except AuthError as e:
        raise click.ClickException(str(e)) from None
    click.echo(
        f"Password changed for {username.strip().lower()}; other sessions are signed out."
    )


@user.command("remove")
@click.argument("username")
@click.confirmation_option(prompt="Remove this user? They can no longer sign in.")
@pass_cli
def user_remove(cli, username):
    try:
        _store(cli).remove_user(username)
    except AuthError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Removed user: {username.strip().lower()}")
