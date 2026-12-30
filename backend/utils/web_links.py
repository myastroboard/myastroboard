"""Addresses received from an external service, shown to people as links."""

from typing import Any

_WEB_SCHEMES = ('https://', 'http://')


def web_link(value: Any) -> str | None:
    """``value`` when it is the address of a web page, else None (no link is shown).

    An address may also run a script or open a local file or another program: only the web is let
    through. The beginning is compared as text, so nothing depends on how a browser reads the rest.
    """
    if not isinstance(value, str):
        return None
    link = value.strip()
    return link if link.lower().startswith(_WEB_SCHEMES) else None
