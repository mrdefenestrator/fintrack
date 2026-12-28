"""Which snapshots the signed-in user may open (#175).

Every web lookup of an existing snapshot goes through these two functions.
For now each signed-in user sees every snapshot; per-user assignment (a
user_snapshots table, owner/member roles) is a follow-up that changes only
this module. Checks that a *new* name is free stay global — names are unique
across all snapshots.
"""

from fintrack.snapshots.repository import get_snapshot_id, list_snapshots


def allowed_snapshots(conn) -> list[str]:
    """Names of the snapshots the current user may open."""
    return list_snapshots(conn)


def allowed_snapshot_id(conn, name: str) -> int | None:
    """The id of snapshot ``name`` if the current user may open it."""
    return get_snapshot_id(conn, name)
