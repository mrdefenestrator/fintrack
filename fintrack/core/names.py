"""Name matching shared across features: one rule for when two spellings of
an institution are the same bank."""


def name_key(text: str | None) -> str:
    """Letters and digits only, case-folded, in any script:
    "U.S. Bank" -> "usbank", "招商银行" stays "招商银行"."""
    return "".join(c for c in (text or "").casefold() if c.isalnum())
