"""Build backend/catalogues/lunar_features.json from the IAU lunar nomenclature.

Downloads the Gazetteer of Planetary Nomenclature point file of the Moon, maintained by the
USGS Astrogeology Science Center for the IAU Working Group for Planetary System Nomenclature
(public domain, https://planetarynames.wr.usgs.gov/GIS_Downloads), and keeps the near-side
features the "Moon tonight" panel can point at:

- adopted names only;
- centre within 90 deg of the mean central meridian;
- craters of at least 40 km, and every named mountain (mons, montes), scarp (rupes),
  valley (vallis), cape (promontorium) and bay (sinus).

Longitudes are written east-positive in [-180, 180). The gazetteer changes rarely (a few new
names a year, mostly on the far side); run again to pick them up:

    python scripts/build_lunar_features.py
"""

from __future__ import annotations

import io
import json
import os
import struct
import sys
import zipfile
from datetime import UTC, datetime
from typing import Any

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_FILE = os.path.join(ROOT_DIR, 'backend', 'catalogues', 'lunar_features.json')
SOURCE_URL = 'https://planetarynames.wr.usgs.gov/shapefiles/MOON_nomenclature_center_pts.zip'
DBF_NAME = 'MOON_nomenclature_center_pts.dbf'
USER_AGENT = 'MyAstroBoard catalogue builder (+https://github.com/myastroboard/myastroboard)'

MIN_CRATER_DIAMETER_KM = 40.0
MAX_ABS_LONGITUDE_DEG = 90.0
# Gazetteer feature code -> type written in the JSON (crater kept apart: it has a size cut).
FEATURE_TYPES = {
    'AA': 'crater',
    'MO': 'mountain',
    'RU': 'scarp',
    'VA': 'valley',
    'PR': 'cape',
    'SI': 'bay',
}


def read_dbf(data: bytes) -> list[dict[str, str]]:
    """Rows of a dBase III table, every value as a stripped string."""
    count = struct.unpack('<I', data[4:8])[0]
    header_length, record_length = struct.unpack('<HH', data[8:12])
    fields: list[tuple[str, int]] = []
    offset = 32
    while data[offset] != 0x0D:
        descriptor = data[offset : offset + 32]
        fields.append((descriptor[:11].split(b'\0')[0].decode('ascii'), descriptor[16]))
        offset += 32
    rows: list[dict[str, str]] = []
    for index in range(count):
        record = data[header_length + index * record_length : header_length + (index + 1) * record_length]
        position = 1  # deletion flag
        row: dict[str, str] = {}
        for name, size in fields:
            row[name] = record[position : position + size].decode('utf-8', 'replace').strip()
            position += size
        rows.append(row)
    return rows


def select_features(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The near-side features kept for the panel, largest first."""
    features: list[dict[str, Any]] = []
    for row in rows:
        kind = FEATURE_TYPES.get(row.get('code', ''))
        if kind is None or not row.get('approval', '').startswith('Adopted'):
            continue
        try:
            lon = float(row['center_lon'])
            lat = float(row['center_lat'])
            diameter = float(row['diameter'] or 0)
        except KeyError, ValueError:
            continue
        lon = (lon + 180.0) % 360.0 - 180.0
        if abs(lon) > MAX_ABS_LONGITUDE_DEG:
            continue
        if kind == 'crater' and diameter < MIN_CRATER_DIAMETER_KM:
            continue
        features.append(
            {
                'name': row['clean_name'] or row['name'],
                'type': kind,
                'lat': round(lat, 3),
                'lon': round(lon, 3),
                'diameter_km': round(diameter, 1),
            }
        )
    features.sort(key=lambda feature: (-feature['diameter_km'], feature['name']))
    return features


def main() -> int:
    response = requests.get(SOURCE_URL, headers={'User-Agent': USER_AGENT}, timeout=120)
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        rows = read_dbf(archive.read(DBF_NAME))
    features = select_features(rows)
    payload = {
        'source': 'IAU Gazetteer of Planetary Nomenclature (USGS Astrogeology), ' + SOURCE_URL,
        'retrieved': datetime.now(UTC).date().isoformat(),
        'longitude': 'east-positive, degrees in [-180, 180)',
        'features': features,
    }
    with open(OUTPUT_FILE, 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
        handle.write('\n')
    print(f'{len(features)} features written to {OUTPUT_FILE}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
