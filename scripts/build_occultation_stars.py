"""Build backend/catalogues/occultation_stars.json: the bright stars the Moon can hide.

Queries SIMBAD (CDS, Strasbourg) for the stars of V magnitude 3.0 or brighter that lie close enough
to the ecliptic for the Moon to pass in front of them from somewhere on Earth, with their position,
proper motion and parallax. SIMBAD takes them from Hipparcos (van Leeuwen 2007) or from Gaia, named
in ``reference``. The names are the ones approved by the IAU Working Group on Star Names.

Positions are ICRS, epoch J2000.0: the application applies the proper motion, so the file does not
go out of date. Run again only to change the limits below:

    python scripts/build_occultation_stars.py
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import UTC, datetime
from typing import Any

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_FILE = os.path.join(ROOT_DIR, 'backend', 'catalogues', 'occultation_stars.json')
# CDS itself, then the mirrors it lists at https://cds.unistra.fr/
SIMBAD_TAP_URLS = (
    'https://simbad.cds.unistra.fr/simbad/sim-tap/sync',
    'https://simbad.idia.ac.za/simbad/sim-tap/sync',
    'https://simbad.cfa.harvard.edu/simbad/sim-tap/sync',
)
USER_AGENT = 'MyAstroBoard catalogue builder (+https://github.com/myastroboard/myastroboard)'

MAX_MAGNITUDE = 3.0
# Highest ecliptic latitude of the Moon (5.3 deg), its parallax (1.0 deg) and its radius (0.28 deg).
MAX_ECLIPTIC_LATITUDE_DEG = 6.6
OBLIQUITY_J2000_DEG = 23.4392911

QUERY = f"""SELECT b.main_id, h.id AS hip, b.ra, b.dec, b.pmra, b.pmdec, b.plx_value, b.coo_bibcode, f.flux AS v
FROM basic AS b JOIN flux AS f ON f.oidref = b.oid JOIN ident AS h ON h.oidref = b.oid
WHERE f.filter = 'V' AND f.flux <= {MAX_MAGNITUDE} AND h.id LIKE 'HIP %' ORDER BY v"""

# Hipparcos number -> IAU approved name.
IAU_NAMES = {
    21421: 'Aldebaran',
    80763: 'Antares',
    65474: 'Spica',
    49669: 'Regulus',
    25428: 'Elnath',
    92855: 'Nunki',
    78401: 'Dschubba',
    78820: 'Acrab',
    89931: 'Kaus Media',
    61941: 'Porrima',
    72622: 'Zubenelgenubi',
    90496: 'Kaus Borealis',
    81266: 'Paikauhale',
    107556: 'Deneb Algedi',
    30343: 'Tejat',
    17702: 'Alcyone',
    94141: 'Albaldah',
    80112: 'Alniyat',
    78265: 'Fang',
    32246: 'Mebsuta',
}


def ecliptic_latitude(ra_deg: float, dec_deg: float) -> float:
    """Ecliptic latitude (deg, J2000) of an ICRS position."""
    ra, dec, tilt = (math.radians(value) for value in (ra_deg, dec_deg, OBLIQUITY_J2000_DEG))
    return math.degrees(math.asin(math.sin(dec) * math.cos(tilt) - math.cos(dec) * math.sin(tilt) * math.sin(ra)))


def select_stars(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The stars kept, brightest first. Raises KeyError for a star without a name in ``IAU_NAMES``."""
    stars: list[dict[str, Any]] = []
    for row in rows:
        if abs(ecliptic_latitude(row['ra'], row['dec'])) > MAX_ECLIPTIC_LATITUDE_DEG:
            continue
        hip = int(str(row['hip']).split()[-1])
        stars.append(
            {
                'name': IAU_NAMES[hip],
                'hip': hip,
                'magnitude': round(row['v'], 2),
                'ra_deg': round(row['ra'], 7),
                'dec_deg': round(row['dec'], 7),
                # Proper motion in RA already multiplied by cos(dec), as SIMBAD gives it
                'pm_ra_mas_yr': round(row['pmra'], 2),
                'pm_dec_mas_yr': round(row['pmdec'], 2),
                'reference': row['coo_bibcode'],
            }
        )
    return stars


def fetch_rows() -> list[dict[str, Any]]:
    """Rows of ``QUERY`` from the first SIMBAD server that answers."""
    for url in SIMBAD_TAP_URLS:
        try:
            response = requests.post(
                url,
                data={'request': 'doQuery', 'lang': 'ADQL', 'format': 'json', 'query': QUERY},
                headers={'User-Agent': USER_AGENT},
                timeout=60,
            )
            response.raise_for_status()
            answer = response.json()
        except requests.RequestException as error:
            print(f'{url}: {error}')
            continue
        columns = [column['name'] for column in answer['metadata']]
        return [dict(zip(columns, row, strict=True)) for row in answer['data']]
    raise RuntimeError('No SIMBAD server answered')


def main() -> int:
    stars = select_stars(fetch_rows())
    payload = {
        'source': 'SIMBAD, CDS, Strasbourg, France (https://simbad.cds.unistra.fr/); names: IAU WGSN',
        'retrieved': datetime.now(UTC).date().isoformat(),
        'frame': 'ICRS, epoch J2000.0',
        'stars': stars,
    }
    with open(OUTPUT_FILE, 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
        handle.write('\n')
    print(f'{len(stars)} stars written to {OUTPUT_FILE}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
