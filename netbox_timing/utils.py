"""Small helpers that several parts of netbox-timing share."""


def format_hex(value: int | None, digits: int) -> str:
    """Return a number as ``0x`` and at least ``digits`` upper-case digits, or an empty text for None."""
    return "" if value is None else f"0x{value:0{digits}X}"
