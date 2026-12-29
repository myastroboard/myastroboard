"""Text written in a CSV file that people open in a spreadsheet.

A spreadsheet runs a cell that starts with ``=``, ``+``, ``-`` or ``@`` as a formula. The names in an
export come from catalogues, from the comet service or from what was typed: they are data, and an
apostrophe in front keeps them so. It is what the spreadsheets themselves use to mark a text.
"""

import re
from typing import Any

# Numbers, times and sexagesimal coordinates: a sign in front is part of the value
_NUMBER_RE = re.compile(r'[+-]?[\d.:]+%?')

# Where a cell can start: at the start of the text, and after a character that some spreadsheets
# take for the separator (the semicolon in the countries that write decimals with a comma). Quotes
# there are taken away when the file is read. The full-width forms are read like the plain ones.
_FORMULA_START_RE = re.compile(r'(^|[;\t\r\n])(?=[ "]*[=+\-@\uff1d\uff0b\uff0d\uff20])')


def csv_text(value: Any) -> str:
    """``value`` as a cell that no spreadsheet takes for a formula. Numbers are left as they are."""
    text = '' if value is None else str(value)
    if _NUMBER_RE.fullmatch(text):
        return text
    return _FORMULA_START_RE.sub(r"\1'", text)
