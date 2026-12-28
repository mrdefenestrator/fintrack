"""`fintrack institutions`: the institutions holdings name, and their portal
(sign-in) links (issue #155) — the CLI side of Holdings' Portal column."""

import click

from fintrack.accounts.portals import (
    get_portal_urls,
    list_portals,
    portal_url,
    set_portal,
)
from fintrack.cli.helpers import echo_table, pass_cli
from fintrack.core.names import name_key


@click.group(invoke_without_command=True)
@click.pass_context
def institutions(ctx):
    """Institutions and their portal links.

    One link per institution, shared by every holding there (matched by
    name, ignoring case, spaces and punctuation). With no subcommand, lists
    them.
    """
    if ctx.invoked_subcommand is None:
        ctx.invoke(institutions_list)


@institutions.command("list")
@pass_cli
def institutions_list(cli):
    """List institutions, how many holdings name each, and their links."""
    with cli.connect() as conn:
        portals = list_portals(conn, cli.snapshot_id(conn))
    if not portals:
        click.echo("No institutions yet.")
        return
    rows = [[p["institution"], p["holdings"], p["url"] or "-"] for p in portals]
    echo_table(rows, ["Institution", "Holdings", "Portal"], ("left", "right", "left"))


@institutions.command("set")
@click.argument("institution")
@click.argument("url")
@pass_cli
def institutions_set(cli, institution, url):
    """Set INSTITUTION's portal link to URL (https:// is added if missing)."""
    with cli.connect() as conn:
        snapshot_id = cli.snapshot_id(conn)
        try:
            set_portal(conn, snapshot_id, institution, url)
        except ValueError as e:
            raise click.ClickException(str(e)) from e
        holdings_by_key = {
            name_key(p["institution"]): p["holdings"]
            for p in list_portals(conn, snapshot_id)
        }
        saved = portal_url(get_portal_urls(conn, snapshot_id), institution)
    click.echo(f"{institution}: {saved}")
    if not holdings_by_key.get(name_key(institution)):
        click.echo(f"No holding names {institution} yet; the link shows once one does.")


@institutions.command("clear")
@click.argument("institution")
@pass_cli
def institutions_clear(cli, institution):
    """Remove INSTITUTION's portal link."""
    with cli.connect() as conn:
        snapshot_id = cli.snapshot_id(conn)
        if not portal_url(get_portal_urls(conn, snapshot_id), institution):
            raise click.ClickException(f"{institution} has no portal link.")
        set_portal(conn, snapshot_id, institution, None)
    click.echo(f"Cleared {institution}'s portal link.")


@institutions.command("open")
@click.argument("institution")
@pass_cli
def institutions_open(cli, institution):
    """Open INSTITUTION's portal in the web browser."""
    with cli.connect() as conn:
        url = portal_url(get_portal_urls(conn, cli.snapshot_id(conn)), institution)
    if not url:
        raise click.ClickException(
            f"{institution} has no portal link; add one with "
            f"`fintrack institutions set {institution!r} URL`."
        )
    click.echo(url)
    click.launch(url)
