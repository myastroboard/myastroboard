"""Tests for object_info.py - pure functions and mocked-network paths."""

import os
from unittest.mock import MagicMock, patch

import pytest
import requests as _req_module

from observation import object_info as oi
from skytonight import skytonight_targets as _st_module  # needed for patching the locally-imported get_lookup_entry
from tests.http_answers import HttpAnswer, answering

JPEG = b'\xff\xd8\xff\xe0 jpeg'

# Captured at import time, before the autouse fixture below mocks these out, so tests
# that need the *real* disk-persistence behaviour can restore them explicitly.
_REAL_LOAD_BACKOFF_STATE = oi._load_backoff_state
_REAL_SAVE_BACKOFF_STATE = oi._save_backoff_state

_get_dss_image_url = oi._get_dss_image_url
_is_wikipedia_candidate = oi._is_wikipedia_candidate
_normalize_wikipedia_term = oi._normalize_wikipedia_term
_sanitize_lang = oi._sanitize_lang
_simbad_identifier_variants = oi._simbad_identifier_variants
_sort_aliases = oi._sort_aliases
_translate_object_type = oi._translate_object_type
build_catalogue_names_from_aliases = oi.build_catalogue_names_from_aliases
get_object_info = oi.get_object_info
is_safe_identifier = oi.is_safe_identifier


@pytest.fixture(autouse=True)
def _reset_object_info_backoff(monkeypatch):
    """Isolate the upstream-backoff state (module-level dict + disk file) between tests.

    Without this, a test that simulates a SIMBAD/Wikipedia/hips2fits failure would
    trip the backoff and silently short-circuit every later test's network call
    for _BACKOFF_TTL seconds.
    """
    oi._backoff_until.clear()
    monkeypatch.setattr(oi, '_load_backoff_state', lambda: {})
    monkeypatch.setattr(oi, '_save_backoff_state', lambda: None)
    yield
    oi._backoff_until.clear()


# ---------------------------------------------------------------------------
# is_safe_identifier
# ---------------------------------------------------------------------------


def test_is_safe_identifier_accepts_simple_names():
    assert is_safe_identifier('NGC 224') is True
    assert is_safe_identifier('M 31') is True
    assert is_safe_identifier('alpha Cen') is True


def test_is_safe_identifier_accepts_special_chars():
    assert is_safe_identifier('C/2023 A3') is True
    assert is_safe_identifier("alpha Cen A'") is True
    assert is_safe_identifier('HD 209458') is True


def test_is_safe_identifier_rejects_empty_string():
    assert is_safe_identifier('') is False


def test_is_safe_identifier_rejects_too_long():
    assert is_safe_identifier('A' * 65) is False
    assert is_safe_identifier('A' * 64) is True


def test_is_safe_identifier_rejects_disallowed_chars():
    assert is_safe_identifier('NGC<224>') is False
    assert is_safe_identifier('M31;DROP') is False
    assert is_safe_identifier('obj\x00null') is False
    assert is_safe_identifier('name&more') is False


# ---------------------------------------------------------------------------
# _sanitize_lang
# ---------------------------------------------------------------------------


def test_sanitize_lang_passes_known_langs():
    for lang in ('en', 'fr', 'de', 'es', 'it', 'pt', 'ca'):
        assert _sanitize_lang(lang) == lang


def test_sanitize_lang_falls_back_to_en_for_unknown():
    assert _sanitize_lang('xx') == 'en'
    assert _sanitize_lang('') == 'en'
    assert _sanitize_lang('zz') == 'en'


def test_sanitize_lang_rejects_injection_attempt():
    assert _sanitize_lang('en; rm -rf /') == 'en'


# ---------------------------------------------------------------------------
# _sort_aliases
# ---------------------------------------------------------------------------


def test_sort_aliases_messier_comes_first():
    aliases = ['NGC 224', 'M 31', 'UGC 454']
    sorted_aliases = _sort_aliases(aliases)
    assert sorted_aliases[0] == 'M 31'


def test_sort_aliases_ngc_before_ugc():
    aliases = ['UGC 2837', 'NGC 1068']
    result = _sort_aliases(aliases)
    assert result[0] == 'NGC 1068'


def test_sort_aliases_survey_identifiers_come_last():
    aliases = ['NGC 4258', 'NVSS J1233+4234', '2MASS J1234+5678']
    result = _sort_aliases(aliases)
    assert result[0] == 'NGC 4258'
    for survey_alias in ('NVSS J1233+4234', '2MASS J1234+5678'):
        assert survey_alias in result[-2:]


def test_sort_aliases_empty_list_returns_empty():
    assert _sort_aliases([]) == []


def test_sort_aliases_preserves_all_entries():
    aliases = ['M 31', 'NGC 224', 'Andromeda Galaxy']
    result = _sort_aliases(aliases)
    assert set(result) == set(aliases)


def test_sort_aliases_name_identifier_comes_first():
    """SIMBAD's "NAME Vega" (proper/common name) outranks every other identifier,
    including Bayer/Flamsteed star designations and catalogue numbers."""
    aliases = ['* alf Lyr', '* 3 Lyr', 'HD 172167', 'HIP 91262', 'NAME Vega']
    result = _sort_aliases(aliases)
    assert result[0] == 'NAME Vega'


def test_sort_aliases_bayer_before_flamsteed():
    """Bayer designation "* alf Lyr" (recognisable as "Alpha Lyrae") should outrank
    the more obscure bare-number Flamsteed designation "* 3 Lyr" for the same star."""
    aliases = ['* 3 Lyr', '* alf Lyr']
    result = _sort_aliases(aliases)
    assert result[0] == '* alf Lyr'


def test_sort_aliases_bayer_before_catalogue_numbers():
    aliases = ['HD 172167', 'HIP 91262', '* alf Lyr']
    result = _sort_aliases(aliases)
    assert result[0] == '* alf Lyr'


# ---------------------------------------------------------------------------
# build_catalogue_names_from_aliases
# ---------------------------------------------------------------------------


def test_build_catalogue_names_includes_messier():
    result = build_catalogue_names_from_aliases('M 31', ['NGC 224'])
    assert result.get('Messier') == 'M 31'


def test_build_catalogue_names_includes_ngc():
    result = build_catalogue_names_from_aliases('NGC 224', ['M 31'])
    assert result.get('OpenNGC') == 'NGC 224'


def test_build_catalogue_names_includes_multiple_catalogues():
    result = build_catalogue_names_from_aliases('M 31', ['NGC 224', 'UGC 454'])
    assert 'Messier' in result
    assert 'OpenNGC' in result
    assert 'UGC' in result


def test_build_catalogue_names_falls_back_to_simbad_for_unknown():
    result = build_catalogue_names_from_aliases('SomeStar XY', [])
    assert result == {'Simbad': 'SomeStar XY'}


def test_build_catalogue_names_no_duplicate_catalogue_keys():
    result = build_catalogue_names_from_aliases('M 31', ['M 31', 'M 31'])
    assert list(result.keys()).count('Messier') == 1


def test_build_catalogue_names_recognises_simbad_name_as_common_name():
    result = build_catalogue_names_from_aliases('Vega', ['NAME Vega', '* alf Lyr', 'HIP 91262'])
    assert result['CommonName'] == 'Vega'
    assert result['HIP'] == 'HIP 91262'
    # The raw "NAME Vega" identifier itself is not stored verbatim as a value.
    assert 'NAME Vega' not in result.values()


def test_build_catalogue_names_common_name_takes_first_occurrence():
    result = build_catalogue_names_from_aliases('NAME Vega', ['NAME Alpha Lyrae'])
    assert result['CommonName'] == 'Vega'


# ---------------------------------------------------------------------------
# _is_wikipedia_candidate
# ---------------------------------------------------------------------------


def test_is_wikipedia_candidate_accepts_normal_names():
    assert _is_wikipedia_candidate('NGC 224') is True
    assert _is_wikipedia_candidate('Andromeda Galaxy') is True
    assert _is_wikipedia_candidate('M 31') is True


def test_is_wikipedia_candidate_rejects_simbad_catalog_style():
    assert _is_wikipedia_candidate('[LB2005] NGC 3031 X1') is False
    assert _is_wikipedia_candidate('[HB89] 0951+699') is False


# ---------------------------------------------------------------------------
# _normalize_wikipedia_term
# ---------------------------------------------------------------------------


def test_normalize_wikipedia_term_collapses_whitespace():
    assert _normalize_wikipedia_term('M  82') == 'M 82'
    assert _normalize_wikipedia_term('  NGC  224  ') == 'NGC 224'


def test_normalize_wikipedia_term_preserves_single_spaces():
    assert _normalize_wikipedia_term('NGC 224') == 'NGC 224'


# ---------------------------------------------------------------------------
# _get_dss_image_url
# ---------------------------------------------------------------------------


def test_get_dss_image_url_contains_ra_dec():
    url = _get_dss_image_url(ra=10.684, dec=41.269)
    assert '10.684000' in url
    assert '41.269000' in url


def test_get_dss_image_url_contains_hips_identifier():
    url = _get_dss_image_url(ra=0.0, dec=0.0)
    assert 'DSS2' in url


def test_get_dss_image_url_accepts_custom_fov():
    url_small = _get_dss_image_url(ra=0.0, dec=0.0, size_deg=0.25)
    url_large = _get_dss_image_url(ra=0.0, dec=0.0, size_deg=1.0)
    assert '0.250' in url_small
    assert '1.000' in url_large


# ---------------------------------------------------------------------------
# get_object_image_proxy_url / parse_object_image_filename / ensure_cached_object_image
# ---------------------------------------------------------------------------


def test_get_object_image_proxy_url_format():
    url = oi.get_object_image_proxy_url(ra=10.684, dec=41.269)
    assert url == '/api/object-image/10.684000_41.269000.jpg'


def test_parse_object_image_filename_round_trips():
    assert oi.parse_object_image_filename('10.684000_41.269000.jpg') == (10.684, 41.269)


def test_parse_object_image_filename_rejects_bad_format():
    assert oi.parse_object_image_filename('not-a-filename.jpg') is None
    assert oi.parse_object_image_filename('../../etc/passwd') is None
    assert oi.parse_object_image_filename('10.684000_41.269000.png') is None


def test_parse_object_image_filename_rejects_out_of_range_coordinates():
    assert oi.parse_object_image_filename('400.000000_0.000000.jpg') is None
    assert oi.parse_object_image_filename('0.000000_100.000000.jpg') is None


def test_parse_object_image_filename_wraps_exact_360_boundary():
    """f'{ra:.6f}' can round a value just under 360 up to the literal '360.000000' -
    that exact boundary artifact should wrap to 0.0 rather than being rejected."""
    assert oi.parse_object_image_filename('360.000000_5.000000.jpg') == (0.0, 5.0)


def test_ensure_cached_object_image_returns_none_on_request_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
    with patch('observation.object_info.requests.get', side_effect=_req_module.RequestException('timeout')):
        result = oi.ensure_cached_object_image(ra=10.684, dec=41.269)
    assert result is None


def test_object_image_cache_is_pruned_every_few_downloads(monkeypatch, tmp_path):
    """A downloaded thumbnail counts towards the cache cap; a failed download does not."""
    monkeypatch.setattr(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
    calls = []
    monkeypatch.setattr(oi, '_pruner', oi.WritePruner(lambda: calls.append(1), 2))
    monkeypatch.setattr(oi, 'download_dss_image', lambda *args, **kwargs: True)
    oi.ensure_cached_object_image(ra=1.0, dec=1.0)
    assert calls == []
    oi.ensure_cached_object_image(ra=2.0, dec=2.0)
    assert calls == [1]

    monkeypatch.setattr(oi, 'download_dss_image', lambda *args, **kwargs: False)
    oi.ensure_cached_object_image(ra=3.0, dec=3.0)
    oi.ensure_cached_object_image(ra=4.0, dec=4.0)
    assert calls == [1]


def test_prune_object_image_cache_trims_the_object_image_directory(monkeypatch, tmp_path):
    """The thumbnail cache keeps its newest files under the cap."""
    monkeypatch.setattr(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
    for index in range(3):
        path = tmp_path / f'{index}.jpg'
        path.write_bytes(b'x' * 100)
        os.utime(path, (1000 + index, 1000 + index))

    assert oi.prune_object_image_cache(max_bytes=250) == 1
    assert sorted(os.listdir(str(tmp_path))) == ['1.jpg', '2.jpg']


def test_ensure_cached_object_image_fetches_and_writes_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.content = JPEG

    with patch('observation.object_info.requests.get', return_value=mock_resp) as mock_get:
        result = oi.ensure_cached_object_image(ra=10.684, dec=41.269)

    expected_path = os.path.join(str(tmp_path), '10.684000_41.269000.jpg')
    assert result == expected_path
    mock_get.assert_called_once()
    assert os.path.isfile(expected_path)
    with open(expected_path, 'rb') as f:
        assert f.read() == JPEG


def test_ensure_cached_object_image_serves_from_disk_without_network(monkeypatch, tmp_path):
    monkeypatch.setattr(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
    expected_path = os.path.join(str(tmp_path), '10.684000_41.269000.jpg')
    os.makedirs(str(tmp_path), exist_ok=True)
    with open(expected_path, 'wb') as f:
        f.write(b'already-cached-bytes')

    with patch('observation.object_info.requests.get') as mock_get:
        result = oi.ensure_cached_object_image(ra=10.684, dec=41.269)

    assert result == expected_path
    mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# get_object_info - unsafe identifier
# ---------------------------------------------------------------------------


def test_get_object_info_rejects_unsafe_identifier():
    result = get_object_info('NGC<224>')
    assert result['error'] == 'invalid_identifier'
    assert result['id'] == ''
    assert result['name'] == ''
    assert result['image'] is None


# ---------------------------------------------------------------------------
# get_object_info - not found (mocked SIMBAD returning None)
# ---------------------------------------------------------------------------


def test_get_object_info_returns_not_found_when_simbad_empty(monkeypatch):
    monkeypatch.setattr(oi, '_resolve_via_simbad', lambda identifier: None)
    monkeypatch.setattr(_st_module, 'get_lookup_entry', lambda *a, **kw: {})

    result = get_object_info('NGC 9999999')

    assert result['error'] == 'not_found'
    assert result['id'] == 'NGC 9999999'
    assert result['image'] is None
    assert result['description'] is None


# ---------------------------------------------------------------------------
# get_object_info - found with coordinates (mocked full pipeline)
# ---------------------------------------------------------------------------


def test_get_object_info_builds_image_url_when_coordinates_present(monkeypatch):
    monkeypatch.setattr(
        oi,
        '_resolve_via_simbad',
        lambda identifier: {
            'id': 'NGC 224',
            'name': 'NGC 224',
            'type': 'Galaxy',
            'ra': 10.684,
            'dec': 41.269,
            'aliases': ['M 31', 'Andromeda Galaxy'],
        },
    )
    monkeypatch.setattr(oi, '_wikipedia_with_fallback', lambda terms, lang: None)
    monkeypatch.setattr(_st_module, 'get_lookup_entry', lambda *a, **kw: None)

    result = get_object_info('NGC 224')

    assert 'error' not in result
    assert result['id'] == 'NGC 224'
    assert result['image'] is not None
    assert '10.684000' in result['image']['url']
    assert result['image']['credit'] == oi.DSS2_IMAGE_CREDIT
    assert result['source'] == 'simbad'
    assert result['description'] is None  # Wikipedia mocked to None


def test_get_object_info_includes_wikipedia_when_found(monkeypatch):
    monkeypatch.setattr(
        oi,
        '_resolve_via_simbad',
        lambda identifier: {
            'id': 'M 31',
            'name': 'M 31',
            'type': 'Galaxy',
            'ra': 10.684,
            'dec': 41.269,
            'aliases': ['NGC 224'],
        },
    )
    monkeypatch.setattr(
        oi,
        '_wikipedia_with_fallback',
        lambda terms, lang: {
            'title': 'Andromeda Galaxy',
            'description': 'spiral galaxy',
            'extract': 'The Andromeda Galaxy is a spiral galaxy.',
        },
    )
    monkeypatch.setattr(_st_module, 'get_lookup_entry', lambda *a, **kw: None)

    result = get_object_info('M 31')

    assert result['description'] == 'The Andromeda Galaxy is a spiral galaxy.'
    assert result['description_title'] == 'Andromeda Galaxy'


# ---------------------------------------------------------------------------
# _simbad_identifier_variants
# ---------------------------------------------------------------------------


def test_simbad_variants_vdb():
    assert _simbad_identifier_variants('vdB 146') == ['VdB 146']
    assert _simbad_identifier_variants('vdB 1') == ['VdB 1']


def test_simbad_variants_sh2():
    assert _simbad_identifier_variants('Sh2-1') == ['Sh 2-1']
    assert _simbad_identifier_variants('Sh2-155') == ['Sh 2-155']


def test_simbad_variants_barnard():
    assert _simbad_identifier_variants('Barnard 33') == ['B  33']
    assert _simbad_identifier_variants('Barnard 1') == ['B  1']


def test_simbad_variants_abell():
    assert _simbad_identifier_variants('Abell 33') == ['PN A66  33', 'ACO  33']
    assert _simbad_identifier_variants('Abell 426') == ['PN A66  426', 'ACO  426']


def test_simbad_variants_unknown_returns_empty():
    assert _simbad_identifier_variants('NGC 224') == []
    assert _simbad_identifier_variants('M 31') == []
    assert _simbad_identifier_variants('IC 1805') == []


# ---------------------------------------------------------------------------
# get_object_info - local dataset fallback when SIMBAD has no record
# ---------------------------------------------------------------------------


def test_get_object_info_local_fallback_when_simbad_fails(monkeypatch):
    monkeypatch.setattr(oi, '_resolve_via_simbad', lambda identifier: None)
    monkeypatch.setattr(
        _st_module,
        'get_lookup_entry',
        lambda *a, **kw: {
            'preferred_name': 'vdB 146',
            'object_type': 'Reflection Nebula',
            'ra_deg': 336.06,
            'dec_deg': 68.15,
        },
    )
    monkeypatch.setattr(oi, '_wikipedia_with_fallback', lambda terms, lang: None)

    result = get_object_info('vdB 146')

    assert 'error' not in result
    assert result['name'] == 'vdB 146'
    assert result['type'] == 'Reflection Nebula'
    assert result['coordinates'] == {'ra': 336.06, 'dec': 68.15}
    assert result['image'] is not None
    assert '336.060000' in result['image']['url']
    # Name, type and coordinates came from the local dataset, not SIMBAD - the modal says so.
    assert result['source'] == 'local'


def test_get_object_info_variant_lookup_succeeds(monkeypatch):
    calls = []

    def mock_resolve(identifier):
        calls.append(identifier)
        if identifier == 'VdB 146':
            return {'id': 'VdB 146', 'name': 'VdB 146', 'type': 'RNe', 'ra': 336.06, 'dec': 68.15, 'aliases': []}
        return None

    monkeypatch.setattr(oi, '_resolve_via_simbad', mock_resolve)
    monkeypatch.setattr(_st_module, 'get_lookup_entry', lambda *a, **kw: {})
    monkeypatch.setattr(oi, '_wikipedia_with_fallback', lambda terms, lang: None)

    result = get_object_info('vdB 146')

    assert 'error' not in result
    assert result['coordinates'] == {'ra': 336.06, 'dec': 68.15}
    assert 'vdB 146' in calls
    assert 'VdB 146' in calls


# ---------------------------------------------------------------------------


def test_get_object_info_no_image_when_coordinates_absent(monkeypatch):
    monkeypatch.setattr(
        oi,
        '_resolve_via_simbad',
        lambda identifier: {
            'id': 'SomeStar',
            'name': 'SomeStar',
            'type': 'Star',
            'ra': None,
            'dec': None,
            'aliases': [],
        },
    )
    monkeypatch.setattr(oi, '_wikipedia_with_fallback', lambda terms, lang: None)
    monkeypatch.setattr(_st_module, 'get_lookup_entry', lambda *a, **kw: None)

    result = get_object_info('SomeStar')

    assert result['image'] is None
    assert result['coordinates'] is None


# ---------------------------------------------------------------------------
# _simbad_query - covers
# ---------------------------------------------------------------------------


class TestSimbadQuery:
    """Direct tests for _simbad_query with mocked HTTP."""

    def test_returns_json_on_success(self):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "data": [["M 31", "Galaxy", 10.68, 41.27]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        mock_resp.raise_for_status.return_value = None

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._simbad_query("SELECT * FROM basic")

        assert result is not None
        assert "data" in result

    def test_returns_none_on_request_exception(self):
        with patch("observation.object_info.requests.get", side_effect=_req_module.RequestException("timeout")):
            result = oi._simbad_query("SELECT * FROM basic")

        assert result is None


# ---------------------------------------------------------------------------
# _resolve_via_simbad - covers
# ---------------------------------------------------------------------------


class TestResolveViaSimbad:
    """Direct tests for _resolve_via_simbad with mocked _simbad_query."""

    def test_returns_none_when_simbad_fails(self):
        with patch("observation.object_info._simbad_query", return_value=None):
            assert oi._resolve_via_simbad("M31") is None

    def test_returns_none_when_data_empty(self):
        with patch("observation.object_info._simbad_query", return_value={"data": [], "metadata": []}):
            assert oi._resolve_via_simbad("M31") is None

    def test_returns_resolved_dict(self):
        main_result = {
            "data": [["M 31", "Galaxy", 10.684, 41.269]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        alias_result = {
            "data": [["M 31"], ["NGC 224"], ["Andromeda Galaxy"]],
            "metadata": [{"name": "id"}],
        }

        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else alias_result

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            result = oi._resolve_via_simbad("M31")

        assert result is not None
        assert result["id"] == "M 31"
        assert result["type"] == "Galaxy"
        assert "NGC 224" in result["aliases"] or "M 31" in result["aliases"]

    def test_alias_matching_identifier_is_excluded(self):
        """The alias identical to the user's search identifier is skipped (it's already
        the modal title) - other aliases, including ones equal to main_id, are kept."""
        main_result = {
            "data": [["NGC 224", "Galaxy", 10.684, 41.269]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        alias_result = {
            "data": [["M 100"], [""], ["NGC 224"], ["Andromeda Galaxy"]],
            "metadata": [{"name": "id"}],
        }
        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else alias_result

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            result = oi._resolve_via_simbad("M 100")

        assert "M 100" not in result["aliases"]
        assert "" not in result["aliases"]
        assert "Andromeda Galaxy" in result["aliases"]

    def test_handles_none_alias_result(self):
        main_result = {
            "data": [["Some Star", "Star", None, None]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else None

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            result = oi._resolve_via_simbad("SomeStar")

        assert result is not None
        assert result["ra"] is None
        assert result["dec"] is None


# ---------------------------------------------------------------------------
# resolve_identifier_for_catalogue_lookup - covers
# ---------------------------------------------------------------------------


class TestResolveIdentifierForCatalogueLookup:
    """Tests for resolve_identifier_for_catalogue_lookup."""

    def test_returns_none_when_simbad_returns_none(self):
        with patch("observation.object_info._simbad_query", return_value=None):
            assert oi.resolve_identifier_for_catalogue_lookup("M31") is None

    def test_returns_none_when_data_empty(self):
        with patch("observation.object_info._simbad_query", return_value={"data": [], "metadata": []}):
            assert oi.resolve_identifier_for_catalogue_lookup("M31") is None

    def test_returns_dict_with_required_keys(self):
        main_result = {
            "data": [["M 31", "Galaxy", 10.684, 41.269]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        alias_result = {
            "data": [["M 31"], ["NGC 224"]],
            "metadata": [{"name": "id"}],
        }
        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else alias_result

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            result = oi.resolve_identifier_for_catalogue_lookup("M31")

        assert result is not None
        assert "object_type" in result
        assert "constellation" in result
        assert "aliases" in result
        assert result["object_type"] == "Galaxy"

    def test_blank_alias_rows_are_excluded(self):
        main_result = {
            "data": [["M 31", "Galaxy", 10.684, 41.269]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        alias_result = {
            "data": [[""], ["   "], ["NGC 224"]],
            "metadata": [{"name": "id"}],
        }
        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else alias_result

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            result = oi.resolve_identifier_for_catalogue_lookup("M31")

        assert result["aliases"] == ["NGC 224"]

    def test_handles_none_coordinates(self):
        main_result = {
            "data": [["Some Obj", "Star", None, None]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        with patch("observation.object_info._simbad_query", return_value=main_result):
            result = oi.resolve_identifier_for_catalogue_lookup("SomeStar")

        assert result is not None
        assert result["constellation"] == ''


# ---------------------------------------------------------------------------
# _get_wikipedia_summary - covers
# ---------------------------------------------------------------------------


class TestGetWikipediaSummary:
    """Tests for _get_wikipedia_summary with mocked HTTP."""

    def test_returns_dict_on_success(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "type": "standard",
            "title": "Andromeda Galaxy",
            "description": "Galaxy in constellation Andromeda",
            "extract": "The Andromeda Galaxy is a large spiral galaxy.",
        }

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._get_wikipedia_summary("Andromeda Galaxy")

        assert result is not None
        assert result["title"] == "Andromeda Galaxy"
        assert "spiral" in result["extract"]

    def test_returns_none_on_404(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 404

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._get_wikipedia_summary("NonExistentObject99999")

        assert result is None

    def test_returns_none_on_403(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 403

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._get_wikipedia_summary("SomeThing")

        assert result is None

    def test_returns_none_for_disambiguation_page(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"type": "disambiguation"}

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._get_wikipedia_summary("Andromeda")

        assert result is None

    def test_returns_none_when_extract_is_empty(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"type": "standard", "extract": "   "}

        with patch("observation.object_info.requests.get", return_value=mock_resp):
            result = oi._get_wikipedia_summary("EmptyPage")

        assert result is None

    def test_returns_none_on_request_exception(self):
        with patch("observation.object_info.requests.get", side_effect=_req_module.RequestException("network err")):
            result = oi._get_wikipedia_summary("M31")

        assert result is None

    def test_uses_requested_language(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "type": "standard",
            "title": "Galaxie d'Andromède",
            "description": "galaxie spirale",
            "extract": "La galaxie d'Andromède est une grande galaxie spirale.",
        }

        with patch("observation.object_info.requests.get", return_value=mock_resp) as mock_get:
            result = oi._get_wikipedia_summary("Andromeda Galaxy", lang="fr")

        assert result is not None
        # Ensure the French Wikipedia URL was called
        call_url = mock_get.call_args[0][0]
        assert "fr.wikipedia" in call_url


# ---------------------------------------------------------------------------
# _wikipedia_with_fallback - covers
# ---------------------------------------------------------------------------


class TestWikipediaWithFallback:
    """Tests for _wikipedia_with_fallback."""

    def test_returns_first_found_result(self):
        found = {"title": "M 31", "description": "Galaxy", "extract": "A galaxy."}
        call_count = [0]

        def mock_summary(term, lang='en'):
            call_count[0] += 1
            if term == "M 31":
                return found
            return None

        with patch("observation.object_info._get_wikipedia_summary", side_effect=mock_summary):
            result = oi._wikipedia_with_fallback(["M 31", "NGC 224"], "en")

        assert result is not None
        assert result["title"] == "M 31"

    def test_falls_back_to_english_when_lang_fails(self):
        en_result = {"title": "M 31", "description": "Galaxy", "extract": "A galaxy."}

        def mock_summary(term, lang='en'):
            if lang == 'fr':
                return None
            return en_result

        with patch("observation.object_info._get_wikipedia_summary", side_effect=mock_summary):
            result = oi._wikipedia_with_fallback(["M 31"], "fr")

        assert result is not None

    def test_returns_none_when_all_fail(self):
        with patch("observation.object_info._get_wikipedia_summary", return_value=None):
            result = oi._wikipedia_with_fallback(["UnknownObj1", "UnknownObj2"], "en")

        assert result is None

    def test_english_fallback_tries_next_term_after_a_miss(self):
        """When the first alias has no English article, the fallback loop moves on to
        the next alias instead of giving up after the first miss."""
        en_result = {"title": "NGC 224", "description": "Galaxy", "extract": "A galaxy."}

        def mock_summary(term, lang='en'):
            if lang == 'fr':
                return None
            if term == "Andromeda I":
                return None  # first English attempt misses
            return en_result  # second English attempt hits

        with patch("observation.object_info._get_wikipedia_summary", side_effect=mock_summary):
            result = oi._wikipedia_with_fallback(["Andromeda I", "NGC 224"], "fr")

        assert result is not None
        assert result["title"] == "NGC 224"


# ---------------------------------------------------------------------------
# _translate_object_type - covers
# ---------------------------------------------------------------------------


def test_translate_object_type_english_passthrough():
    assert _translate_object_type("Galaxy", lang="en") == "Galaxy"


def test_translate_object_type_empty_passthrough():
    assert _translate_object_type("", lang="fr") == ""


def test_translate_object_type_non_english_returns_string():
    result = _translate_object_type("Galaxy", lang="fr")
    assert isinstance(result, str)
    assert len(result) > 0


# ---------------------------------------------------------------------------
# get_object_info - cover  (_local_entry fallback)
# ---------------------------------------------------------------------------


def test_get_object_info_uses_local_type_when_available(monkeypatch):
    """Cover _local_entry found by SIMBAD main_id."""
    monkeypatch.setattr(
        oi,
        '_resolve_via_simbad',
        lambda identifier: {
            'id': 'NGC 224',
            'name': 'NGC 224',
            'type': 'Sb',  # raw SIMBAD type
            'ra': 10.684,
            'dec': 41.269,
            'aliases': ['M 31'],
        },
    )
    monkeypatch.setattr(oi, '_wikipedia_with_fallback', lambda terms, lang: None)

    def local_lookup(kind, name):
        if name in ('NGC 224', 'M 31'):
            return {'preferred_name': 'NGC 224', 'object_type': 'Galaxy', 'ra_deg': 10.684, 'dec_deg': 41.269}
        return None

    monkeypatch.setattr(_st_module, 'get_lookup_entry', local_lookup)

    result = get_object_info('NGC 224')

    assert 'error' not in result
    assert result['type'] == 'Galaxy'


class TestResolveIdentifierSkyCoordException:
    """exception in astropy SkyCoord → constellation stays empty."""

    def test_skycoord_raises_constellation_defaults_to_empty(self):
        main_result = {
            "data": [["M 31", "Galaxy", 10.684, 41.269]],
            "metadata": [{"name": "main_id"}, {"name": "otype_txt"}, {"name": "ra"}, {"name": "dec"}],
        }
        alias_result = {"data": [], "metadata": [{"name": "id"}]}
        call_count = [0]

        def mock_query(q):
            call_count[0] += 1
            return main_result if call_count[0] == 1 else alias_result

        with patch("observation.object_info._simbad_query", side_effect=mock_query):
            with patch("astropy.coordinates.SkyCoord", side_effect=RuntimeError("coords failed")):
                result = oi.resolve_identifier_for_catalogue_lookup("M31")

        assert result is not None
        assert result["constellation"] == ""


class TestWikipediaWithFallbackNonCandidates:
    """SIMBAD-style aliases skipped as non-Wikipedia candidates."""

    def test_simbad_style_alias_skipped_in_first_loop(self):
        """term starting with '[' fails _is_wikipedia_candidate → continue."""
        with patch("observation.object_info._get_wikipedia_summary") as mock_wiki:
            result = oi._wikipedia_with_fallback(["[HB89] 0951+699"], "en")
        assert result is None
        mock_wiki.assert_not_called()

    def test_simbad_style_alias_skipped_in_second_loop(self):
        """term skipped in English fallback loop when lang != 'en'."""
        with patch("observation.object_info._get_wikipedia_summary"):
            result = oi._wikipedia_with_fallback(["[HB89] 0951+699"], "fr")
        assert result is None


# ---------------------------------------------------------------------------
# Upstream backoff - prevents a burst of N object cards, each hitting a down
# service, from stacking into N x REQUEST_TIMEOUT of stalled requests.
# ---------------------------------------------------------------------------


class TestSimbadBackoff:
    def test_failure_triggers_backoff_for_subsequent_calls(self):
        with patch("observation.object_info.requests.get", side_effect=_req_module.RequestException("down")):
            assert oi._simbad_query("SELECT * FROM basic") is None

        # Second call must not touch the network at all - backoff should short-circuit it.
        with patch("observation.object_info.requests.get") as mock_get:
            assert oi._simbad_query("SELECT * FROM basic") is None
        mock_get.assert_not_called()

    def test_success_clears_backoff(self):
        oi._backoff_until['simbad'] = oi.time.time() - 1  # expired entry present
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"data": [], "metadata": []}
        with patch("observation.object_info.requests.get", return_value=mock_resp):
            oi._simbad_query("SELECT * FROM basic")
        assert 'simbad' not in oi._backoff_until

    def test_active_backoff_short_circuits_resolve(self):
        """With CDS and every mirror backed off, resolution makes no request at all."""
        for service, _ in oi.SIMBAD_TAP_ENDPOINTS:
            oi._backoff_until[service] = oi.time.time() + 300
        with patch("observation.object_info.requests.get") as mock_get:
            assert oi._resolve_via_simbad("M31") is None
        mock_get.assert_not_called()


class TestSimbadMirrors:
    """_simbad_query: CDS SIMBAD first, then the IDIA and CfA mirrors."""

    PAYLOAD = {"metadata": [], "data": [["M  31", 10.68, 41.27, "AGN"]]}

    @staticmethod
    def _ok(payload):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        return resp

    def _fake_get(self, failing, bad_json=()):
        urls = []

        def fake_get(url, **kwargs):
            urls.append(url)
            if url in failing:
                raise _req_module.ConnectionError("down")
            if url in bad_json:
                resp = self._ok(None)
                resp.json.side_effect = ValueError("not JSON")
                return resp
            return self._ok(self.PAYLOAD)

        return urls, fake_get

    def test_cds_answers_first(self):
        """While CDS answers, the mirrors are not used."""
        urls, fake_get = self._fake_get(failing=())
        with patch("observation.object_info.requests.get", side_effect=fake_get):
            assert oi._simbad_query("SELECT 1") == self.PAYLOAD
        assert urls == [oi.SIMBAD_TAP_ENDPOINTS[0][1]]

    def test_cds_failure_falls_back_to_first_mirror(self):
        """A CDS failure is backed off and the same query goes to the IDIA mirror."""
        cds, idia = oi.SIMBAD_TAP_ENDPOINTS[0][1], oi.SIMBAD_TAP_ENDPOINTS[1][1]
        urls, fake_get = self._fake_get(failing={cds})
        with patch("observation.object_info.requests.get", side_effect=fake_get):
            assert oi._simbad_query("SELECT 1") == self.PAYLOAD
            assert urls == [cds, idia]
            urls.clear()
            assert oi._simbad_query("SELECT 2") == self.PAYLOAD
        assert urls == [idia]
        assert oi._is_backed_off("simbad")
        assert not oi._is_backed_off("simbad:idia")

    def test_non_json_answer_moves_to_next_mirror(self):
        """A 200 that is not JSON (a maintenance page) counts as a failure of that endpoint."""
        endpoints = [url for _, url in oi.SIMBAD_TAP_ENDPOINTS]
        urls, fake_get = self._fake_get(failing={endpoints[0]}, bad_json={endpoints[1]})
        with patch("observation.object_info.requests.get", side_effect=fake_get):
            assert oi._simbad_query("SELECT 1") == self.PAYLOAD
        assert urls == endpoints
        assert oi._is_backed_off("simbad:idia")

    def test_all_endpoints_failing_returns_none(self):
        """With CDS and both mirrors down the query yields None and all are backed off."""
        endpoints = {url for _, url in oi.SIMBAD_TAP_ENDPOINTS}
        urls, fake_get = self._fake_get(failing=endpoints)
        with patch("observation.object_info.requests.get", side_effect=fake_get):
            assert oi._simbad_query("SELECT 1") is None
        assert set(urls) == endpoints
        assert all(oi._is_backed_off(service) for service, _ in oi.SIMBAD_TAP_ENDPOINTS)

    def test_requests_use_short_connect_timeout(self):
        """Every SIMBAD request uses the short connect timeout, so a dead server is left quickly."""
        with patch("observation.object_info.requests.get", return_value=self._ok(self.PAYLOAD)) as mock_get:
            oi._simbad_query("SELECT 1")
        assert mock_get.call_args.kwargs["timeout"] == (oi.CONNECT_TIMEOUT, oi.REQUEST_TIMEOUT)


class TestWikipediaBackoff:
    def test_failure_triggers_backoff_for_subsequent_calls(self):
        with patch("observation.object_info.requests.get", side_effect=_req_module.RequestException("down")):
            assert oi._get_wikipedia_summary("M 31") is None

        with patch("observation.object_info.requests.get") as mock_get:
            assert oi._get_wikipedia_summary("NGC 224") is None
        mock_get.assert_not_called()

    def test_success_clears_backoff(self):
        oi._backoff_until['wikipedia'] = oi.time.time() - 1
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"type": "standard", "extract": "text"}
        with patch("observation.object_info.requests.get", return_value=mock_resp):
            oi._get_wikipedia_summary("M 31")
        assert 'wikipedia' not in oi._backoff_until


class TestDss2MirrorFallback:
    """download_dss_image: CDS hips2fits first, then each DSS2 HiPS mirror in turn."""

    MIRROR_IDS = [mirror_id for mirror_id, _ in oi.DSS2_HIPS_MIRRORS]

    def _render_recorder(self, failing=()):
        calls = []

        def fake_render(base_url, ra, dec, fov, size, timeout=None):
            calls.append(base_url)
            if base_url in failing:
                raise _req_module.ConnectionError('mirror down')
            return b'mirror-jpeg'

        return calls, fake_render

    def test_hips2fits_success_does_not_touch_mirrors(self, tmp_path):
        """While CDS answers, no mirror is used."""
        calls, fake_render = self._render_recorder()
        with patch.object(oi, 'download_hips2fits_image', return_value=True):
            with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                assert oi.download_dss_image(1.0, 2.0, 0.5, 400, str(tmp_path / 'a.jpg'), 'test') is True
        assert calls == []

    def test_falls_back_to_first_mirror_when_hips2fits_fails(self, tmp_path):
        """A hips2fits failure renders the image from the first mirror and writes it atomically."""
        calls, fake_render = self._render_recorder()
        target = tmp_path / 'sub' / 'a.jpg'
        with patch.object(oi, 'download_hips2fits_image', return_value=False):
            with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                assert oi.download_dss_image(1.0, 2.0, 0.5, 400, str(target), 'test') is True
        assert calls == [oi.DSS2_HIPS_MIRRORS[0][1]]
        assert target.read_bytes() == b'mirror-jpeg'
        assert [p.name for p in target.parent.iterdir()] == ['a.jpg']

    def test_failing_mirror_is_backed_off_and_next_one_used(self, tmp_path):
        """A mirror that fails is backed off on its own, and the next mirror delivers."""
        first, second = oi.DSS2_HIPS_MIRRORS[0][1], oi.DSS2_HIPS_MIRRORS[1][1]
        calls, fake_render = self._render_recorder(failing={first})
        with patch.object(oi, 'download_hips2fits_image', return_value=False):
            with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                assert oi.download_dss_image(1.0, 2.0, 0.5, 400, str(tmp_path / 'a.jpg'), 'test') is True
                assert calls == [first, second]
                assert oi._is_backed_off(f'hips_mirror:{self.MIRROR_IDS[0]}')
                assert not oi._is_backed_off(f'hips_mirror:{self.MIRROR_IDS[1]}')

                calls.clear()
                assert oi.download_dss_image(3.0, 4.0, 0.5, 400, str(tmp_path / 'b.jpg'), 'test') is True
        assert calls == [second]

    def test_all_servers_failing_returns_false(self, tmp_path):
        """With CDS and every mirror down, nothing is written and the call reports failure."""
        bases = {base for _, base in oi.DSS2_HIPS_MIRRORS}
        calls, fake_render = self._render_recorder(failing=bases)
        with patch.object(oi, 'download_hips2fits_image', return_value=False):
            with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                assert oi.download_dss_image(1.0, 2.0, 0.5, 400, str(tmp_path / 'a.jpg'), 'test') is False
        assert sorted(calls) == sorted(bases)
        assert list(tmp_path.iterdir()) == []
        assert all(oi._is_backed_off(f'hips_mirror:{mirror_id}') for mirror_id in self.MIRROR_IDS)

    def test_mirror_success_clears_its_backoff(self, tmp_path):
        """A mirror whose backoff expired and that answers again is no longer backed off."""
        oi._backoff_until[f'hips_mirror:{self.MIRROR_IDS[0]}'] = oi.time.time() - 1
        _, fake_render = self._render_recorder()
        with patch.object(oi, 'download_hips2fits_image', return_value=False):
            with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                oi.download_dss_image(1.0, 2.0, 0.5, 400, str(tmp_path / 'a.jpg'), 'test')
        assert f'hips_mirror:{self.MIRROR_IDS[0]}' not in oi._backoff_until

    def test_object_image_uses_thumbnail_geometry(self, tmp_path):
        """Object thumbnails keep the 0.5 degree, 400 px geometry on the mirror path too."""
        seen = []

        def fake_render(base_url, ra, dec, fov, size, timeout=None):
            seen.append((ra, dec, fov, size))
            return b'jpeg'

        with patch.object(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path)):
            with patch.object(oi, 'download_hips2fits_image', return_value=False):
                with patch('observation.hips_cutout.render_cutout', side_effect=fake_render):
                    assert oi.ensure_cached_object_image(10.684, 41.269) is not None
        assert seen == [(10.684, 41.269, 0.5, 400)]


def test_object_image_hips2fits_request_uses_short_connect_timeout(tmp_path):
    """The hips2fits request gives up connecting quickly, so a dead CDS hands over to the mirrors fast."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.content = JPEG
    with patch.object(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path)):
        with patch('observation.object_info.requests.get', return_value=mock_resp) as mock_get:
            oi.ensure_cached_object_image(10.684, 41.269)
    assert mock_get.call_args.kwargs['timeout'] == (oi.CONNECT_TIMEOUT, oi.REQUEST_TIMEOUT)


class TestHips2fitsBackoff:
    def test_failure_triggers_backoff_for_subsequent_calls(self, tmp_path):
        with patch.object(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path)):
            with patch("observation.object_info.requests.get", side_effect=_req_module.RequestException("down")):
                assert oi.ensure_cached_object_image(10.684, 41.269) is None

            with patch("observation.object_info.requests.get") as mock_get:
                assert oi.ensure_cached_object_image(20.0, 30.0) is None
            mock_get.assert_not_called()

    def test_success_clears_backoff(self, tmp_path):
        oi._backoff_until['hips2fits'] = oi.time.time() - 1
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.content = JPEG
        with patch.object(oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path)):
            with patch("observation.object_info.requests.get", return_value=mock_resp):
                oi.ensure_cached_object_image(10.684, 41.269)
        assert 'hips2fits' not in oi._backoff_until


class TestBackoffStateRealPersistence:
    """Exercises the *real* (unmocked) disk-persistence implementation of the backoff
    state: the cross-worker file lock, the atomic temp-file write, and the mtime-gated
    re-read - all bypassed by the module's autouse mock in every other test here."""

    def _use_real_persistence(self, monkeypatch, tmp_path):
        monkeypatch.setattr(oi, '_load_backoff_state', _REAL_LOAD_BACKOFF_STATE)
        monkeypatch.setattr(oi, '_save_backoff_state', _REAL_SAVE_BACKOFF_STATE)
        monkeypatch.setattr(oi, '_BACKOFF_FILE', str(tmp_path / 'object_info_backoff.json'))
        monkeypatch.setattr(oi, '_BACKOFF_LOCK_FILE', str(tmp_path / 'object_info_backoff.lock'))
        monkeypatch.setattr(oi, '_backoff_state', {'mtime_seen': None})

    def test_load_missing_file_returns_empty_dict(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        assert oi._load_backoff_state() == {}

    def test_load_corrupted_file_returns_empty_dict(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        with open(oi._BACKOFF_FILE, 'w', encoding='utf-8') as fh:
            fh.write('{not valid json')
        assert oi._load_backoff_state() == {}

    def test_load_filters_out_expired_entries(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        import json

        os.makedirs(tmp_path, exist_ok=True)
        with open(oi._BACKOFF_FILE, 'w', encoding='utf-8') as fh:
            json.dump({'simbad': oi.time.time() - 10, 'wikipedia': oi.time.time() + 300}, fh)
        state = oi._load_backoff_state()
        assert 'simbad' not in state
        assert 'wikipedia' in state

    def test_save_then_load_round_trips_through_real_lock_and_atomic_write(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        oi._backoff_until['hips2fits'] = oi.time.time() + 300
        oi._save_backoff_state()
        assert os.path.exists(oi._BACKOFF_FILE)
        reloaded = oi._load_backoff_state()
        assert 'hips2fits' in reloaded

    def test_save_prunes_expired_entries_from_disk(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        oi._backoff_until['simbad'] = oi.time.time() - 10  # already expired
        oi._save_backoff_state()
        import json

        with open(oi._BACKOFF_FILE, encoding='utf-8') as fh:
            on_disk = json.load(fh)
        assert on_disk == {}

    def test_refresh_rereads_only_when_mtime_changes(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        oi._backoff_until['simbad'] = oi.time.time() + 300
        oi._save_backoff_state()

        # First refresh picks up the on-disk state written by another "worker".
        oi._backoff_until.clear()
        oi._refresh_backoff_state_if_changed()
        assert 'simbad' in oi._backoff_until

        # File untouched since -> a second refresh must not wipe in-memory state
        # (it would, if it always re-read rather than checking mtime first).
        oi._backoff_until['local_only'] = oi.time.time() + 300
        oi._refresh_backoff_state_if_changed()
        assert 'local_only' in oi._backoff_until

    def test_is_backed_off_and_trigger_and_clear_round_trip_via_disk(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        assert oi._is_backed_off('simbad') is False

        oi._trigger_backoff('simbad')
        assert oi._is_backed_off('simbad') is True

        oi._clear_backoff('simbad')
        assert oi._is_backed_off('simbad') is False

    def test_is_backed_off_clears_expired_entry_and_persists(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        oi._backoff_until['simbad'] = oi.time.time() - 1  # already expired, still in memory
        assert oi._is_backed_off('simbad') is False
        assert 'simbad' not in oi._backoff_until

    def test_save_failure_is_caught_and_logged(self, monkeypatch, tmp_path):
        self._use_real_persistence(monkeypatch, tmp_path)
        # Lock file's parent directory doesn't exist -> opening it raises, exercising the
        # outer try/except that keeps a persistence failure from ever propagating.
        monkeypatch.setattr(oi, '_BACKOFF_LOCK_FILE', str(tmp_path / 'missing_dir' / 'backoff.lock'))
        oi._backoff_until['simbad'] = oi.time.time() + 300
        oi._save_backoff_state()  # should not raise
        assert not os.path.exists(oi._BACKOFF_FILE)


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestObjectInfoMissingBranches:
    """Cover missed object_info.py branches."""

    def test_alias_equal_to_identifier_skipped(self):
        """alias_val == identifier → skip redundant entry in _resolve_via_simbad."""
        from observation.object_info import _resolve_via_simbad

        identifier = "M31"
        main_result = {
            "data": [["M 31", "Galaxy", 10.68, 41.27]],
            "metadata": [
                {"name": "main_id"},
                {"name": "otype_txt"},
                {"name": "ra"},
                {"name": "dec"},
            ],
        }
        # Alias list includes the identifier itself ("M31") + others
        alias_result = {"data": [["M31"], ["NGC 224"], ["Andromeda Galaxy"]]}

        query_results = [main_result, alias_result]
        call_idx = [0]

        def _mock_query(adql):
            idx = call_idx[0]
            call_idx[0] += 1
            return query_results[idx] if idx < len(query_results) else None

        with patch("observation.object_info._simbad_query", side_effect=_mock_query):
            result = _resolve_via_simbad(identifier)

        assert result is not None
        aliases = result.get("aliases", [])
        # "M31" equals identifier → must NOT appear in the alias list
        assert "M31" not in aliases

    def test_alias_empty_string_skipped(self):
        """alias_val is empty → skip in resolve_identifier_for_catalogue_lookup."""
        from observation.object_info import resolve_identifier_for_catalogue_lookup

        main_result = {
            "data": [["M 31", "Galaxy", None, None]],
            "metadata": [
                {"name": "main_id"},
                {"name": "otype_txt"},
                {"name": "ra"},
                {"name": "dec"},
            ],
        }
        # Alias data includes an empty string (falsy)
        alias_result = {"data": [[""], ["NGC 224"]]}

        query_results = [main_result, alias_result]
        call_idx = [0]

        def _mock_query(adql):
            idx = call_idx[0]
            call_idx[0] += 1
            return query_results[idx] if idx < len(query_results) else None

        with patch("observation.object_info._simbad_query", side_effect=_mock_query):
            result = resolve_identifier_for_catalogue_lookup("M31")

        assert result is not None
        # Empty string should not appear in aliases
        assert "" not in result.get("aliases", [])

    def test_wikipedia_fallback_en_loop_none_result(self):
        """lang != 'en', alias is candidate but wiki returns None → loop continues."""
        from observation.object_info import _wikipedia_with_fallback

        aliases = ["Andromeda Galaxy", "M31"]

        def _no_wiki(term, lang):
            return None  # always return None

        with patch("observation.object_info._get_wikipedia_summary", side_effect=_no_wiki):
            with patch("observation.object_info._is_wikipedia_candidate", return_value=True):
                result = _wikipedia_with_fallback(aliases, lang="fr")

        assert result is None  # all attempts returned None


# ---------------------------------------------------------------------------
# POSIX locking branch of the shared back-off file (flock), driven on any OS
# ---------------------------------------------------------------------------


def test_backoff_file_lock_uses_an_exclusive_flock_on_posix(fake_fcntl, monkeypatch, tmp_path):
    """Writers of the shared back-off state hold LOCK_EX and release it afterwards."""
    monkeypatch.setattr(oi, 'DATA_DIR_CACHE', str(tmp_path))
    monkeypatch.setattr(oi, '_BACKOFF_LOCK_FILE', str(tmp_path / 'backoff.lock'))
    fake = fake_fcntl(oi)

    with oi._backoff_file_lock():
        assert [op for _fd, op in fake.calls] == [fake.LOCK_EX]

    assert [op for _fd, op in fake.calls] == [fake.LOCK_EX, fake.LOCK_UN]


class TestConcurrentImageDownload:
    """Two request threads fetching the same image at once (gthread workers share a pid)."""

    def test_both_downloads_succeed_and_leave_a_whole_file(self, tmp_path, monkeypatch):
        """Each download writes its own temporary file before the atomic replace.

        With a temporary name built from the process id alone, both threads wrote into the
        same file: the bytes interleaved, and the second os.replace found the file gone, which
        failed the request and put hips2fits in backoff for every user.
        """
        import threading

        monkeypatch.setattr(oi, '_is_backed_off', lambda service: False)
        monkeypatch.setattr(oi, '_clear_backoff', lambda service: None)
        backoffs = []
        monkeypatch.setattr(oi, '_trigger_backoff', backoffs.append)
        start = threading.Barrier(2)

        def answer(url, **options):
            start.wait()  # both threads are now about to write at the same time
            return HttpAnswer(JPEG * 500).deliver(url)

        monkeypatch.setattr(oi.requests, 'get', answer)
        # Windows tolerates the shared temporary file that Linux rejects, so also check the names.
        real_replace = os.replace
        sources = []

        def recording_replace(src, dst):
            sources.append(src)
            real_replace(src, dst)

        monkeypatch.setattr(oi.os, 'replace', recording_replace)
        target = tmp_path / 'img' / 'm31.jpg'
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(oi.download_hips2fits_image('u', str(target), 'M 31')))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(set(sources)) == 2
        assert results == [True, True]
        assert backoffs == []
        assert target.read_bytes() == JPEG * 500
        assert [p.name for p in target.parent.iterdir()] == ['m31.jpg']  # no temporary file left

    def test_a_rename_refused_onto_an_image_already_in_place_counts_as_done(self, tmp_path, monkeypatch):
        """Windows refuses a rename onto a file another thread is replacing: the image is there
        all the same, so the download succeeds, its copy is dropped and nothing is backed off."""
        monkeypatch.setattr(oi, '_is_backed_off', lambda service: False)
        monkeypatch.setattr(oi, '_clear_backoff', lambda service: None)
        backoffs = []
        monkeypatch.setattr(oi, '_trigger_backoff', backoffs.append)

        monkeypatch.setattr(oi.requests, 'get', answering(HttpAnswer(JPEG)))
        target = tmp_path / 'm31.jpg'
        target.write_bytes(b'placed by the other thread')

        def refused(src, dst):
            raise PermissionError(5, 'Access is denied')

        monkeypatch.setattr(oi.os, 'replace', refused)

        assert oi.download_hips2fits_image('u', str(target), 'M 31') is True
        assert backoffs == []
        assert [p.name for p in tmp_path.iterdir()] == ['m31.jpg']
        assert target.read_bytes() == b'placed by the other thread'

    def test_a_refused_rename_with_no_image_in_place_still_fails(self, tmp_path, monkeypatch):
        """Without an image in place, a failed rename is a failed download, as before."""
        monkeypatch.setattr(oi, '_is_backed_off', lambda service: False)
        backoffs = []
        monkeypatch.setattr(oi, '_trigger_backoff', backoffs.append)

        monkeypatch.setattr(oi.requests, 'get', answering(HttpAnswer(JPEG)))

        def refused(src, dst):
            raise PermissionError(5, 'Access is denied')

        monkeypatch.setattr(oi.os, 'replace', refused)

        assert oi.download_hips2fits_image('u', str(tmp_path / 'm31.jpg'), 'M 31') is False
        assert backoffs == ['hips2fits']
        assert list(tmp_path.iterdir()) == []


class TestImageAnswers:
    """What hips2fits answers is stored when it is an image, and nothing else is."""

    @pytest.mark.parametrize(
        'answer',
        [
            HttpAnswer(b'<html>maintenance</html>'),
            HttpAnswer(b''),
            HttpAnswer(b'GIF89a'),
            HttpAnswer(JPEG + b'x' * 100),
            HttpAnswer(_req_module.ConnectionError('interrupted')),
        ],
        ids=['page', 'empty', 'another-format', 'too-large', 'interrupted'],
    )
    def test_anything_else_is_a_failure_that_leaves_no_file(self, tmp_path, monkeypatch, answer):
        """The caller then asks the mirrors, and no file is left in the cache."""
        monkeypatch.setattr(oi, '_IMAGE_MAX_BYTES', 100)
        monkeypatch.setattr(oi.requests, 'get', answering(answer))
        assert oi.download_hips2fits_image('https://hips.example/', str(tmp_path / 'm31.jpg'), 'M 31') is False
        assert list(tmp_path.iterdir()) == []
        assert oi._backoff_until['hips2fits'] > oi.time.time()

    def test_a_full_disk_leaves_no_temporary_file(self, tmp_path, monkeypatch):
        """A write that stops halfway is cleaned up."""

        def full_disk(source, target):
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr(oi.requests, 'get', answering(HttpAnswer(JPEG)))
        monkeypatch.setattr(oi, '_install_download', full_disk)
        assert oi.download_hips2fits_image('https://hips.example/', str(tmp_path / 'm31.jpg'), 'M 31') is False
        assert list(tmp_path.iterdir()) == []


def _http_error(status):
    error = _req_module.HTTPError(f'{status}')
    error.response = MagicMock(status_code=status)
    return error


class TestWhatStartsABackoff:
    """A backoff stops the lookups of every user: only a service in trouble starts one."""

    @pytest.mark.parametrize('status', [400, 414])
    def test_a_refused_query_does_not(self, status):
        with patch("observation.object_info.requests.get", side_effect=_http_error(status)):
            assert oi._simbad_query("SELECT * FROM basic") is None
        assert oi._backoff_until == {}

    @pytest.mark.parametrize('status', [403, 404, 410, 429, 500, 503])
    def test_a_service_that_is_down_closed_or_gone_does(self, status):
        """404 included: the address is fixed, and an unknown name is an empty answer, not a 404."""
        with patch("observation.object_info.requests.get", side_effect=_http_error(status)):
            assert oi._simbad_query("SELECT * FROM basic") is None
        assert 'simbad' in oi._backoff_until

    def test_the_sky_image_service_gone_from_its_address_does(self, tmp_path):
        with patch("observation.object_info.requests.get", side_effect=_http_error(404)):
            assert oi.download_hips2fits_image('https://hips.example/', str(tmp_path / 'm31.jpg'), 'M 31') is False
        assert 'hips2fits' in oi._backoff_until

    def test_a_page_wikipedia_does_not_have_does_not(self):
        """There the address holds the name: a 404 answers that name only."""
        with patch("observation.object_info.requests.get", return_value=MagicMock(status_code=404)):
            assert oi._get_wikipedia_summary("No such object") is None
        assert oi._backoff_until == {}

    def test_wikipedia_follows_the_same_rule(self):
        with patch("observation.object_info.requests.get", side_effect=_http_error(400)):
            assert oi._get_wikipedia_summary("M31") is None
        assert 'wikipedia' not in oi._backoff_until


@pytest.mark.parametrize('identifier', ['..', 'M31..', '../M31', 'a/../b'])
def test_identifiers_with_a_parent_folder_are_refused(identifier):
    assert oi.is_safe_identifier(identifier) is False
