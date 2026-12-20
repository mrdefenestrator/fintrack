"""Institution portal links (issue #155): one sign-in URL per institution.

A link belongs to the institution, not a holding, so every holding at that
bank shows it. Institutions are matched by name with case, spaces and
punctuation ignored ("U.S. Bank" = "US Bank"): `name_key`, the same rule
statement matching uses. Links are snapshot-scoped, like the holdings that
name them.
"""

from typing import TypedDict
from urllib.parse import urlsplit

from sqlalchemy import Connection, delete, func, select
from sqlalchemy.dialects.sqlite import insert

from fintrack.core.models import holdings, institution_portals
from fintrack.core.names import name_key

_URL_HINT = "Enter a web address, like https://www.chase.com"


class Portal(TypedDict):
    institution: str
    url: str
    holdings: int  # how many holdings name this institution


def normalize_url(raw: str | None) -> str | None:
    """A portal URL as stored: trimmed, https:// added to a bare domain.

    None for blank (clears the link). Raises ValueError for anything that
    isn't a plain http(s) address with a real host, so a stored link is
    always safe to put in an href, and its label (the host) is where it
    goes: no user:password@ part, and no backslash, which browsers read as
    "/" but urlsplit doesn't."""
    text = (raw or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    host = parts.hostname or ""
    labels = host.split(".")
    if (
        parts.scheme.lower() not in ("http", "https")
        or any(c.isspace() or not c.isprintable() or c == "\\" for c in text)
        or "@" in parts.netloc
        or not (host == "localhost" or (len(labels) > 1 and all(labels)))
    ):
        raise ValueError(_URL_HINT)
    try:
        parts.port  # noqa: B018 - raises on a malformed port
    except ValueError:
        raise ValueError(_URL_HINT) from None
    return text


def portal_label(url: str) -> str:
    """Short text for a link: its host without a leading www."""
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.")


def get_portal_urls(conn: Connection, snapshot_id: int) -> dict[str, str]:
    """institution_key -> URL for the snapshot."""
    rows = conn.execute(
        select(institution_portals.c.institution_key, institution_portals.c.url).where(
            institution_portals.c.snapshot_id == snapshot_id
        )
    )
    return {key: url for key, url in rows}


def portal_url(urls: dict[str, str], institution: str | None) -> str | None:
    """The link for an institution from get_portal_urls(), if any."""
    key = name_key(institution)
    return urls.get(key) if key else None


def set_portal(
    conn: Connection, snapshot_id: int, institution: str, url: str | None
) -> None:
    """Set (or, with a blank url, clear) an institution's link.

    The url goes through normalize_url (ValueError when it isn't one); a
    blank institution name is a ValueError too."""
    key = name_key(institution)
    if not key:
        raise ValueError("Institution is required")
    url = normalize_url(url)
    if url is None:
        conn.execute(
            delete(institution_portals).where(
                institution_portals.c.snapshot_id == snapshot_id,
                institution_portals.c.institution_key == key,
            )
        )
    else:
        stmt = insert(institution_portals).values(
            snapshot_id=snapshot_id,
            institution_key=key,
            institution=institution.strip(),
            url=url,
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["snapshot_id", "institution_key"],
                set_={"institution": stmt.excluded.institution, "url": url},
            )
        )
    conn.commit()


def list_portals(conn: Connection, snapshot_id: int) -> list[Portal]:
    """Every institution the snapshot knows — named on a holding or given a
    link — with its link ("" when none) and how many holdings name it,
    sorted by name."""
    named: dict[str, tuple[str, int]] = {}
    for name, count in conn.execute(
        select(holdings.c.institution, func.count())
        .where(holdings.c.snapshot_id == snapshot_id)
        .where(holdings.c.institution.is_not(None))
        .group_by(holdings.c.institution)
        .order_by(holdings.c.institution)
    ):
        key = name_key(name)
        if not key:
            continue
        first, total = named.get(key, (name, 0))
        named[key] = (first, total + count)
    links = {
        r.institution_key: r
        for r in conn.execute(
            select(institution_portals).where(
                institution_portals.c.snapshot_id == snapshot_id
            )
        )
    }
    out: list[Portal] = []
    for key in named.keys() | links.keys():
        link = links.get(key)
        name, count = named.get(key) or (link.institution, 0)
        out.append(
            Portal(institution=name, url=link.url if link else "", holdings=count)
        )
    return sorted(out, key=lambda p: p["institution"].lower())
