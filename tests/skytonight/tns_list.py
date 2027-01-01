"""Lists in the format of the Transient Name Server, for the tests: same lines, columns and quotes."""

import csv
import io
import zipfile

COLUMNS = (
    'objid,name_prefix,name,ra,declination,redshift,typeid,type,reporting_groupid,reporting_group,source_groupid,'
    'source_group,discoverydate,discoverymag,discmagfilter,filter,reporters,time_received,internal_names,'
    'Discovery_ADS_bibcode,Class_ADS_bibcodes,creationdate,lastmodified'
).split(',')


def row(name='2026abc', **cells):
    """One line of the list: an unclassified object of magnitude 15 found on 20 December 2026."""
    return {
        'objid': '1',
        'name_prefix': 'AT',
        'name': name,
        'ra': '150.0',
        'declination': '2.5',
        'discoverydate': '2026-12-20 01:02:03.000',
        'discoverymag': '15.0',
        'filter': 'G-Gaia',
        'reporters': 'A. Nonymous (Somewhere), B. Body (Elsewhere)',
        'internal_names': 'ZTF26abcdefg, Gaia26abc',
        'creationdate': '2026-12-20 12:00:00',
        'lastmodified': '2026-12-20 12:00:00',
        **{key: str(value) for key, value in cells.items()},
    }


def text(rows, day='2026-12-31', columns=COLUMNS):
    """The CSV itself: the time it covers, the names of the columns, then the objects."""
    out = io.StringIO()
    if day:
        out.write(f'{day} 00:00:00 - 23:59:59\n')
    writer = csv.DictWriter(out, columns, quoting=csv.QUOTE_ALL, restval='', extrasaction='ignore', lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def packed(content, name='tns_public_objects.csv', compression=zipfile.ZIP_DEFLATED, extra=()):
    """The archive the TNS sends."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression) as archive:
        archive.writestr(name, content)
        for other in extra:
            archive.writestr(other, 'x')
    return out.getvalue()


def file(rows, day='2026-12-31', **options):
    """A downloaded list holding ``rows``."""
    return packed(text(rows, day), **options)
