"""Stellarium observing list (``.sol``), imported from its Observing lists window.

Written as Stellarium's own export of one list (src/gui/ObsListDialog.cpp, file version
"2.1"): a map of lists keyed by a list id in braces, each list with its name, description,
dates and objects. On import Stellarium looks every object up by its ``designation`` and
falls back to the stored J2000 ``ra`` / ``dec`` when it does not know it; ``name``,
``nameI18n`` and ``objtype`` are refreshed from its own catalogue, so they are written
for reading only.

The list id is derived from the list's title: importing the same list again offers to
replace it instead of piling up copies.
"""

import json
import uuid

from exports.coordinates import dec_dms, ra_hms
from exports.models import KIND_TARGETS, ExportContext, ExportFormat, ExportTarget

FILE_VERSION = '2.1'
SHORT_NAME = 'Observing list for Stellarium'
# Fixed namespace for the list ids, so one title always gives the same id.
_LIST_NAMESPACE = uuid.UUID('6f1d2b5e-3c4a-4f8e-9a1b-7d2e5c8f0a31')


def list_id(title: str) -> str:
    """Stellarium's list id ("OLUD"): a uuid in braces, stable for a given title."""
    return '{' + str(uuid.uuid5(_LIST_NAMESPACE, title or 'MyAstroBoard')) + '}'


def _object(target: ExportTarget) -> dict[str, object]:
    return {
        'designation': target.designation,
        'name': target.common_name or target.designation,
        'nameI18n': target.common_name or target.designation,
        # Stellarium's class for every deep-sky object is "Nebula"; Solar System bodies are "Planet".
        'type': 'Planet' if target.moving else 'Nebula',
        'objtype': target.object_type,
        'ra': ra_hms(target.ra_deg, 'compact') if target.ra_deg is not None else '',
        'dec': dec_dms(target.dec_deg, 'compact') if target.dec_deg is not None else '',
        'magnitude': f'{target.magnitude:.2f}' if target.magnitude is not None else '',
        'constellation': target.constellation,
        'jd': 0,
        'location': '',
        'landscapeID': '',
        'fov': 0,
        'isVisibleMarker': True,
    }


def render(targets: list[ExportTarget], context: ExportContext) -> str:
    title = context.title or 'MyAstroBoard'
    stamp = context.generated_at or ''
    document = {
        'defaultListOlud': '',
        'observingLists': {
            list_id(title): {
                'name': title,
                'description': context.labels.get('description', ''),
                'sorting': '',
                'creation date': stamp,
                'last edit': stamp,
                'objects': [_object(target) for target in targets],
            }
        },
        'shortName': SHORT_NAME,
        'version': FILE_VERSION,
    }
    return json.dumps(document, ensure_ascii=False, indent=4) + '\n'


FORMAT = ExportFormat(key='stellarium', kind=KIND_TARGETS, extension='sol', mimetype='application/json', render=render)
