"""Spreadsheet-safety helpers shared by CSV/XLSX exports."""


def neutralize_cell(value):
    """Neutralize spreadsheet formula injection: Excel/Sheets/LibreOffice treat
    a text cell that starts with =, +, -, @, tab or CR as a formula. Prefixing
    such text with a single quote renders it as literal text. Non-strings pass
    through unchanged (numbers/dates are never interpreted as formulas)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value
