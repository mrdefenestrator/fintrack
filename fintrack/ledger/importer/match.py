"""Pick the account a statement file belongs to (#145).

Signals, strongest first:

1. **Account number** — an OFX file's hashed institution + account number
   (`imports.account_key`) seen on an earlier import: that import's account.
2. **CSV format** — the institution config that parses the file names a bank;
   if exactly one importable holding is at that bank, it's the one.
3. **File name pattern** — the name with its dates and " (1)" copy suffixes
   wildcarded (`Chase0886_Activity_20261110.QFX` → `chase0886_activity_*.qfx`)
   matches earlier imports that all went to one account.
4. **Clues** for a first import, scored per holding: the bank's name or an
   alias in the file name (or the OFX <ORG>), the last 4 digits (from the OFX
   or the file name) in the holding's name, and the holding's name in the file
   name. The single top scorer wins.

No single clear winner returns no match, and callers keep whatever account
was already chosen. Everything here is local; nothing goes to the Claude API.
"""

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

import yaml
from sqlalchemy import Connection

from fintrack.core.config import INSTITUTION_ALIASES_CONFIG, INSTITUTIONS_DIR
from fintrack.core.types import AccountMeta
from fintrack.ledger.importer.csv_parser import detect_institution_config
from fintrack.ledger.importer.ofx import extract_ofx_metadata
from fintrack.ledger.repository.accounts import list_accounts
from fintrack.ledger.repository.imports import get_import_history

# Holdings an OFX statement kind can belong to: card statements go to cards,
# bank statements to cash accounts. CSVs and unknown kinds aren't narrowed.
_GROUP_FOR_OFX_TYPE = {
    "credit_card": "credit_card",
    "checking": "cash",
    "savings": "cash",
}

# Shortest name or alias that counts as found in a file name; shorter ones
# turn up inside unrelated words.
_MIN_NAME_LEN = 3

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Applied in order; each replaces a date (or timestamp) with a wildcard.
_DATE_PATTERNS = [
    # 2026-11-10T19_47_02.607Z
    r"\d{4}-\d{2}-\d{2}t[\d_:.]+z?",
    # 2026-11-10, 2026_11_10 (one separator throughout, so "4332_10-10-2026"
    # keeps its account digits)
    r"(?<!\d)\d{4}([-_./])\d{1,2}\1\d{1,2}(?!\d)",
    # 10-10-2026, 11/14/26
    r"(?<!\d)\d{1,2}([-_./])\d{1,2}\1\d{2,4}(?!\d)",
    # Oct 10 2026, Nov_2026, October 10, 2026
    rf"(?<![a-z]){_MONTH}[\s_.,-]*(?:\d{{1,2}}[\s_.,-]+)?\d{{4}}(?!\d)",
    # 20261110 (yyyymmdd)
    r"(?<!\d)(?:19|20)\d{6}(?!\d)",
    # 111026 (mmddyy)
    r"(?<!\d)\d{6}(?!\d)",
]
_COPY_SUFFIX = re.compile(r"\s*\(\d+\)(?=\.[^.]*$|$)")


class FileFacts(TypedDict):
    """What a statement file says about its account."""

    filename: str
    kind: str  # "ofx" | "csv" | "other"
    # OFX metadata (also the prefill for a new account), else None.
    meta: AccountMeta | None
    # The bank whose CSV format parsed the file (its config's `institution`).
    csv_institution: str | None


@dataclass(frozen=True)
class Match:
    account_id: int | None
    # How it matched: account_number | csv_format | filename_pattern | clues
    how: str | None = None
    # Shown to the user, e.g. "same account number as your last import".
    reason: str | None = None


NO_MATCH = Match(None)


def inspect_file(
    path: str | Path, filename: str | None = None, configs_dir: str | None = None
) -> FileFacts:
    """Read what a statement file says about its account. Never raises on a
    malformed file: the import itself reports those."""
    path = Path(path)
    name = filename or path.name
    suffix = Path(name).suffix.lower() or path.suffix.lower()
    facts = FileFacts(filename=name, kind="other", meta=None, csv_institution=None)
    if suffix in (".ofx", ".qfx"):
        facts["kind"] = "ofx"
        facts["meta"] = extract_ofx_metadata(path)
    elif suffix == ".csv":
        facts["kind"] = "csv"
        try:
            config_path = detect_institution_config(
                path, configs_dir or str(INSTITUTIONS_DIR)
            )
            if config_path:
                with open(config_path) as f:
                    config = yaml.safe_load(f) or {}
                facts["csv_institution"] = config.get("institution") or config.get(
                    "name"
                )
        except (OSError, UnicodeDecodeError, csv.Error, yaml.YAMLError):
            pass
    return facts


def load_aliases(path: str | Path | None = None) -> list[set[str]]:
    """Alias groups from configs/institution_aliases.yaml, each a set of
    normalized names for one bank."""
    path = Path(path) if path else INSTITUTION_ALIASES_CONFIG
    if not path.exists():
        return []
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    groups = []
    for name, aliases in data.items():
        names = {_norm(name)} | {_norm(a) for a in aliases or []}
        groups.append({n for n in names if len(n) >= _MIN_NAME_LEN})
    return groups


def _norm(text: str | None) -> str:
    """Lowercase letters and digits only: "U.S. Bank" -> "usbank"."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _bank_names(institution: str | None, aliases: list[set[str]]) -> set[str]:
    own = _norm(institution)
    if len(own) < _MIN_NAME_LEN:
        return set()
    names = {own}
    for group in aliases:
        if own in group:
            names |= group
    return names


def filename_pattern(filename: str) -> str:
    """The file name with dates and copy suffixes wildcarded, lowercased."""
    s = _COPY_SUFFIX.sub("", filename.strip().lower())
    for pattern in _DATE_PATTERNS:
        s = re.sub(pattern, "*", s)
    return re.sub(r"\s+", " ", s)


def _informative(pattern: str) -> bool:
    """A pattern worth learning keeps some letters besides the extension:
    `*.qfx` (a timestamp-only name) would match every download."""
    stem = pattern.rsplit(".", 1)[0]
    return len(re.sub(r"[^a-z]", "", stem)) >= _MIN_NAME_LEN


def _filename_digits(filename: str) -> set[str]:
    """Standalone 4-digit runs in a file name once its dates are gone,
    e.g. "0886" in "Chase0886_Activity_20261110.QFX"."""
    stem = filename_pattern(filename)
    return set(re.findall(r"(?<!\d)\d{4}(?!\d)", stem))


def _name_has_digits(name: str | None, digits: str) -> bool:
    return bool(re.search(rf"(?<!\d){re.escape(digits)}(?!\d)", name or ""))


def _name_words(name: str | None) -> str:
    """A holding name without its digits: "Sapphire Card [0886]" -> "sapphirecard"."""
    return _norm(re.sub(r"\d", "", name or ""))


def match_account(
    facts: FileFacts,
    accounts: list[dict],
    history: list[dict],
    aliases: list[set[str]] | None = None,
) -> Match:
    """The account a file belongs to, or NO_MATCH without a single clear one.

    `accounts` are the snapshot's importable holdings (`list_accounts`);
    `history` its past imports, newest first (`get_import_history`).
    """
    aliases = load_aliases() if aliases is None else aliases
    by_id = {a["id"]: a for a in accounts}
    meta = facts.get("meta") or {}

    # 1. Remembered account number.
    key = meta.get("account_key")
    if key:
        for h in history:
            if h.get("account_key") == key and h["account_id"] in by_id:
                return Match(
                    h["account_id"],
                    "account_number",
                    "same account number as your last import from it",
                )

    # 2. CSV format: the only holding at that bank.
    csv_bank = facts.get("csv_institution")
    if csv_bank:
        names = _bank_names(csv_bank, aliases)
        at_bank = [
            a for a in accounts if names & _bank_names(a.get("institution"), aliases)
        ]
        if len(at_bank) == 1:
            return Match(
                at_bank[0]["id"],
                "csv_format",
                f"{csv_bank} file format, and it's your only {csv_bank} account",
            )

    # 3. Learned file name pattern.
    pattern = filename_pattern(facts["filename"])
    if _informative(pattern):
        used = [
            h
            for h in history
            if h["account_id"] in by_id and filename_pattern(h["filename"]) == pattern
        ]
        if used and len({h["account_id"] for h in used}) == 1:
            return Match(
                used[0]["account_id"],
                "filename_pattern",
                f"named like {used[0]['filename']}, which went to this account",
            )

    # 4. Clues, for files nothing above recognizes.
    return _match_by_clues(facts, accounts, aliases)


def _match_by_clues(
    facts: FileFacts, accounts: list[dict], aliases: list[set[str]]
) -> Match:
    meta = facts.get("meta") or {}
    group = _GROUP_FOR_OFX_TYPE.get(meta.get("account_type") or "")
    candidates = [a for a in accounts if group is None or a.get("group_key") == group]
    fname = _norm(facts["filename"])
    org = _norm(meta.get("institution"))
    digits = _filename_digits(facts["filename"])
    if meta.get("last4"):
        digits.add(meta["last4"])

    scored = []
    for a in candidates:
        clues = []
        banks = _bank_names(a.get("institution"), aliases)
        if any(b in fname for b in banks) or (org and org in banks):
            clues.append("bank name")
        hits = sorted(d for d in digits if _name_has_digits(a.get("name"), d))
        if hits:
            clues.append(f"last 4 digits {hits[0]}")
        words = _name_words(a.get("name"))
        if len(words) >= 4 and words in fname:
            clues.append("account name")
        if clues:
            scored.append((len(clues), a, clues))
    if not scored:
        return NO_MATCH
    scored.sort(key=lambda s: s[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return NO_MATCH
    _, best, clues = scored[0]
    return Match(best["id"], "clues", ", ".join(clues))


def match_files(
    conn: Connection,
    snapshot_id: int,
    files: list[tuple[str | Path, str]],
    configs_dir: str | None = None,
) -> list[tuple[FileFacts, Match]]:
    """Inspect and match each (path, filename) against the snapshot's
    importable holdings and import history."""
    accounts = list_accounts(conn, snapshot_id)
    history = get_import_history(conn, snapshot_id)
    aliases = load_aliases()
    out = []
    for path, name in files:
        facts = inspect_file(path, name, configs_dir)
        out.append((facts, match_account(facts, accounts, history, aliases)))
    return out
