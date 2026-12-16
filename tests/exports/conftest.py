"""A three-object SkyTonight dataset for the export tests, in place of the real one.

The aliases mirror the real dataset's: every catalogue name, with and without its space.
"""

import pytest

from skytonight import skytonight_targets
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget

TARGETS = [
    SkyTonightTarget(
        target_id='dso-openngc-ngc1976',
        category='dso',
        object_type='Star cluster + Nebula',
        preferred_name='Great Orion Nebula',
        catalogue_names={'Messier': 'M 42', 'OpenNGC': 'NGC 1976', 'CommonName': 'Great Orion Nebula'},
        aliases=['Great Orion Nebula', 'M 42', 'NGC 1976', 'NGC1976', 'Orion Nebula'],
        constellation='Ori',
        magnitude=4.0,
        size_arcmin=90.0,
        coordinates=SkyTonightCoordinates(ra_hours=5.588, dec_degrees=-5.3897),
    ),
    SkyTonightTarget(
        target_id='dso-openngc-ngc7000',
        category='dso',
        object_type='HII Ionized region',
        preferred_name='North America Nebula',
        catalogue_names={'OpenNGC': 'NGC 7000', 'CommonName': 'North America Nebula', 'Caldwell': 'C 20'},
        aliases=['C 20', 'NGC 7000', 'NGC7000', 'North America Nebula'],
        constellation='Cyg',
        magnitude=4.0,
        size_arcmin=120.0,
        coordinates=SkyTonightCoordinates(ra_hours=20.988, dec_degrees=44.5288),
    ),
    SkyTonightTarget(
        target_id='dso-openngc-ngc0224',
        category='dso',
        object_type='Galaxy',
        preferred_name='Andromeda Galaxy',
        catalogue_names={'Messier': 'M 31', 'OpenNGC': 'NGC 0224', 'CommonName': 'Andromeda Galaxy'},
        aliases=['Andromeda Galaxy', 'M 31', 'NGC 224', 'NGC0224'],
        constellation='And',
        magnitude=3.44,
        size_arcmin=177.83,
        coordinates=SkyTonightCoordinates(ra_hours=0.7123, dec_degrees=41.2689),
    ),
]


@pytest.fixture
def fake_dataset(monkeypatch):
    """Serve TARGETS as the SkyTonight dataset to every lookup."""
    dataset = {
        'loaded': True,
        'targets': list(TARGETS),
        'lookup': skytonight_targets.build_lookup_from_targets(list(TARGETS)),
    }
    monkeypatch.setattr(skytonight_targets, 'load_targets_dataset', lambda *args, **kwargs: dataset)
    return dataset
