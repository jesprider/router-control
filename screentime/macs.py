import re

_HEX = re.compile(r"[0-9A-F]{12}")


def normalize_mac(raw: str) -> str:
    """Return a MAC as AA-BB-CC-DD-EE-FF (the router's format) or raise ValueError."""
    cleaned = re.sub(r"[\s:.\-]", "", (raw or "").upper())
    if not _HEX.fullmatch(cleaned):
        raise ValueError(f"not a MAC address: {raw!r}")
    return "-".join(cleaned[i:i + 2] for i in range(0, 12, 2))
