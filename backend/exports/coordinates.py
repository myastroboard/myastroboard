"""Sexagesimal writing of J2000 coordinates, in the styles the export formats need.

Every writer rounds the seconds first and carries into minutes and hours/degrees, so a value
never prints as "59m60.0s".
"""

DEGREE_SIGN = chr(0xB0)


def split_sexagesimal(value: float, decimals: int) -> tuple[int, int, float]:
    """``value`` (hours or degrees, >= 0) as (whole, minutes, seconds), seconds rounded."""
    total_seconds = round(abs(value) * 3600.0, decimals)
    whole = int(total_seconds // 3600)
    minutes = int((total_seconds - whole * 3600) // 60)
    seconds = round(total_seconds - whole * 3600 - minutes * 60, decimals)
    return whole, minutes, seconds


def ra_hours(ra_deg: float) -> float:
    """A right ascension in degrees as hours in [0, 24)."""
    return (ra_deg % 360.0) / 15.0


def ra_hms(ra_deg: float, style: str = 'colon') -> str:
    """Right ascension: ``colon`` "05:35:17.3", ``spaced`` "05h 35m 17.3s",
    ``compact`` "5h35m17.3s" (Stellarium's own writing)."""
    hours, minutes, seconds = split_sexagesimal(ra_hours(ra_deg), 1)
    hours %= 24
    if style == 'spaced':
        return f'{hours:02d}h {minutes:02d}m {seconds:04.1f}s'
    if style == 'compact':
        return f'{hours}h{minutes:02d}m{seconds:04.1f}s'
    return f'{hours:02d}:{minutes:02d}:{seconds:04.1f}'


def dec_dms(dec_deg: float, style: str = 'colon') -> str:
    """Declination, sign always written: ``colon`` "-05:23:28", ``spaced`` -05 deg 23' 28.0"
    with a degree sign, ``compact`` -5 deg 23'28" likewise (Stellarium's own writing)."""
    sign = '-' if dec_deg < 0 else '+'
    if style == 'spaced':
        degrees, minutes, seconds = split_sexagesimal(dec_deg, 1)
        return f'{sign}{degrees:02d}{DEGREE_SIGN} {minutes:02d}\' {seconds:04.1f}"'
    degrees, minutes, whole_seconds = split_sexagesimal(dec_deg, 0)
    if style == 'compact':
        return f'{sign}{degrees}{DEGREE_SIGN}{minutes:02d}\'{int(whole_seconds):02d}"'
    return f'{sign}{degrees:02d}:{minutes:02d}:{int(whole_seconds):02d}'
