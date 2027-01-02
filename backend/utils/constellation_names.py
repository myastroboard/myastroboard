"""Canonical IAU constellation abbreviation -> full display name expansion.

The SkyTonight dataset stores IAU abbreviations (``"Cyg"``), the frontend's
``constellations`` i18n namespace is keyed on full names (``"Cygnus"``), and records
frozen from a user action (Plan My Night targets, Observation Log entries, Astrodex
items) carry whichever of the two their source happened to hand over.

This module is the single place that bridges the two. It lives in ``utils/`` rather than
in any feature package because three feature/route modules need it and a shared helper
must not create a feature-to-feature import (see ``docs/EXTENDING.md``) - which is
exactly why the table used to exist as separate copies in ``observation/beginner_catalog.py``
and ``blueprints/skytonight_api.py``, each with a comment about dodging a circular import.
"""

import unicodedata
from typing import Any

# The 88 constellations of the International Astronomical Union, in alphabetical order.
IAU_CONSTELLATIONS: dict[str, str] = {
    'And': 'Andromeda',
    'Ant': 'Antlia',
    'Aps': 'Apus',
    'Aqr': 'Aquarius',
    'Aql': 'Aquila',
    'Ara': 'Ara',
    'Ari': 'Aries',
    'Aur': 'Auriga',
    'Boo': 'Bootes',
    'Cae': 'Caelum',
    'Cam': 'Camelopardalis',
    'Cnc': 'Cancer',
    'CVn': 'Canes Venatici',
    'CMa': 'Canis Major',
    'CMi': 'Canis Minor',
    'Cap': 'Capricornus',
    'Car': 'Carina',
    'Cas': 'Cassiopeia',
    'Cen': 'Centaurus',
    'Cep': 'Cepheus',
    'Cet': 'Cetus',
    'Cha': 'Chamaeleon',
    'Cir': 'Circinus',
    'Col': 'Columba',
    'Com': 'Coma Berenices',
    'CrA': 'Corona Australis',
    'CrB': 'Corona Borealis',
    'Crv': 'Corvus',
    'Crt': 'Crater',
    'Cru': 'Crux',
    'Cyg': 'Cygnus',
    'Del': 'Delphinus',
    'Dor': 'Dorado',
    'Dra': 'Draco',
    'Equ': 'Equuleus',
    'Eri': 'Eridanus',
    'For': 'Fornax',
    'Gem': 'Gemini',
    'Gru': 'Grus',
    'Her': 'Hercules',
    'Hor': 'Horologium',
    'Hya': 'Hydra',
    'Hyi': 'Hydrus',
    'Ind': 'Indus',
    'Lac': 'Lacerta',
    'Leo': 'Leo',
    'LMi': 'Leo Minor',
    'Lep': 'Lepus',
    'Lib': 'Libra',
    'Lup': 'Lupus',
    'Lyn': 'Lynx',
    'Lyr': 'Lyra',
    'Men': 'Mensa',
    'Mic': 'Microscopium',
    'Mon': 'Monoceros',
    'Mus': 'Musca',
    'Nor': 'Norma',
    'Oct': 'Octans',
    'Oph': 'Ophiuchus',
    'Ori': 'Orion',
    'Pav': 'Pavo',
    'Peg': 'Pegasus',
    'Per': 'Perseus',
    'Phe': 'Phoenix',
    'Pic': 'Pictor',
    'Psc': 'Pisces',
    'PsA': 'Piscis Austrinus',
    'Pup': 'Puppis',
    'Pyx': 'Pyxis',
    'Ret': 'Reticulum',
    'Sge': 'Sagitta',
    'Sgr': 'Sagittarius',
    'Sco': 'Scorpius',
    'Scl': 'Sculptor',
    'Sct': 'Scutum',
    'Ser': 'Serpens',
    'Sex': 'Sextans',
    'Tau': 'Taurus',
    'Tel': 'Telescopium',
    'Tri': 'Triangulum',
    'TrA': 'Triangulum Australe',
    'Tuc': 'Tucana',
    'UMa': 'Ursa Major',
    'UMi': 'Ursa Minor',
    'Vel': 'Vela',
    'Vir': 'Virgo',
    'Vol': 'Volans',
    'Vul': 'Vulpecula',
}

# Serpens is the one constellation split into two disjoint areas; the dataset distinguishes
# them, the IAU list does not.
ABBREVIATION_TO_NAME: dict[str, str] = {
    **IAU_CONSTELLATIONS,
    'Se1': 'Serpens Caput',
    'Se2': 'Serpens Cauda',
}

# Lowercased full name -> canonical full name, so an already-expanded value in any casing
# ("cygnus", "CYGNUS") normalizes to the exact spelling the i18n keys use.
_NAME_BY_LOWERCASE: dict[str, str] = {value.lower(): value for value in ABBREVIATION_TO_NAME.values()}


def full_constellation_name(value: Any) -> str:
    """Expand *value* to its full IAU constellation name.

    Accepts an abbreviation (``"And"``), an already-expanded name in any casing
    (``"andromeda"``), or an empty/unknown value. Unknown non-empty values are returned
    stripped but otherwise unchanged, so a name this table does not know about still
    displays rather than disappearing.
    """
    text = str(value or '').strip()
    if not text:
        return ''
    expanded = ABBREVIATION_TO_NAME.get(text)
    if expanded:
        return expanded
    # Astropy writes Bootes with a diaeresis, this table without: compare without the accents
    letters = unicodedata.normalize('NFD', text.lower())
    return _NAME_BY_LOWERCASE.get(''.join(char for char in letters if not unicodedata.combining(char)), text)
