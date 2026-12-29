"""API tests for Astrodex catalogue alias switching."""

import io
import os
import sys
import tempfile
import types
import uuid

import pytest

from observation import astrodex
from skytonight import skytonight_targets
from utils.auth import user_manager

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from blueprints import astrodex as astrodex_bp_module
from tests.session_helpers import fill_session
from tests.utils.picture_files import png_announcing


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        user = user_manager.get_user_by_username('admin')
        assert user is not None
        with client.session_transaction() as session:
            fill_session(session, user)
        yield client


def _fake_alias_entry(catalogue: str, object_name: str) -> dict:
    entry = {'group_id': 'OBJ000001', 'aliases': {'GaryImm': 'M81', 'OpenNGC': 'NGC 3031'}}

    if catalogue == 'GaryImm' and object_name == 'M81':
        return entry
    if catalogue == 'OpenNGC' and object_name == 'NGC 3031':
        return entry
    return {}


def test_switch_catalogue_name_api(client, monkeypatch):
    """Test switching displayed name via API endpoint."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(skytonight_targets, 'get_lookup_entry', _fake_alias_entry)

        user = user_manager.get_user_by_username('admin')
        item = astrodex.create_astrodex_item(
            user.user_id, {'name': 'M81', 'type': 'Galaxy', 'catalogue': 'GaryImm'}, username=user.username
        )
        assert item is not None

        response = client.post(f"/api/astrodex/items/{item['id']}/catalogue-name", json={'catalogue': 'OpenNGC'})

        assert response.status_code == 200
        payload = response.get_json()
        assert payload['status'] == 'success'
        assert payload['item']['name'] == 'NGC 3031'
        assert payload['item']['catalogue'] == 'OpenNGC'


def test_switch_catalogue_name_api_missing_catalogue(client):
    """Test missing catalogue field is rejected."""
    response = client.post('/api/astrodex/items/bad-id/catalogue-name', json={})
    assert response.status_code == 400
    payload = response.get_json()
    assert payload['error'] == 'Target catalogue is required'


def test_get_astrodex_public_mode_includes_other_users_items(client, monkeypatch):
    """Public mode should expose shared view with non-owned items."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'private': False}})

        admin_user = user_manager.get_user_by_username('admin')
        assert admin_user is not None

        other_username = f"user_{uuid.uuid4().hex[:8]}"
        other_user = user_manager.create_user(other_username, 'test123', 'user')

        admin_item = astrodex.create_astrodex_item(
            admin_user.user_id, {'name': 'M31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
        )
        assert admin_item is not None

        other_item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert other_item is not None

        response = client.get('/api/astrodex')
        assert response.status_code == 200
        payload = response.get_json()

        assert payload['private_mode'] is False
        items = payload['items']
        assert len(items) >= 2
        assert any(item.get('is_owned_by_current_user') is True for item in items)
        assert any(item.get('is_owned_by_current_user') is False for item in items)


def test_get_astrodex_private_mode_hides_other_users_items(client, monkeypatch):
    """Private mode should return only current user astrodex."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'private': True}})

        admin_user = user_manager.get_user_by_username('admin')
        assert admin_user is not None

        other_username = f"user_{uuid.uuid4().hex[:8]}"
        other_user = user_manager.create_user(other_username, 'test123', 'user')

        admin_item = astrodex.create_astrodex_item(
            admin_user.user_id, {'name': 'M31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
        )
        assert admin_item is not None

        other_item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert other_item is not None

        response = client.get('/api/astrodex')
        assert response.status_code == 200
        payload = response.get_json()

        assert payload['private_mode'] is True
        items = payload['items']
        assert len(items) == 1
        assert items[0].get('is_owned_by_current_user') is True


def test_get_astrodex_map_shared_mode_includes_other_users_coordinates(client, monkeypatch):
    """map_private=False should expose every user's geotagged pictures with real coordinates."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'map_private': False}})

        admin_user = user_manager.get_user_by_username('admin')
        assert admin_user is not None

        other_username = f"user_{uuid.uuid4().hex[:8]}"
        other_user = user_manager.create_user(other_username, 'test123', 'user')

        admin_item = astrodex.create_astrodex_item(
            admin_user.user_id, {'name': 'M31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
        )
        assert admin_item is not None
        astrodex.add_picture_to_item(
            admin_user.user_id,
            admin_item['id'],
            {
                'filename': 'admin_pic.jpg',
                'latitude': 45.1,
                'longitude': 5.2,
            },
        )

        other_item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert other_item is not None
        astrodex.add_picture_to_item(
            other_user.user_id,
            other_item['id'],
            {
                'filename': 'other_pic.jpg',
                'latitude': 48.8,
                'longitude': 2.3,
            },
        )

        response = client.get('/api/astrodex/map')
        assert response.status_code == 200
        payload = response.get_json()

        assert payload['map_private'] is False
        points = payload['points']
        assert len(points) == 2
        by_owner = {p['owner_username']: p for p in points}
        assert by_owner[admin_user.username]['latitude'] == 45.1
        assert by_owner[other_user.username]['latitude'] == 48.8
        assert by_owner[other_user.username]['is_owned_by_current_user'] is False


def test_get_astrodex_map_private_mode_hides_other_users_points(client, monkeypatch):
    """map_private=True should return only the current user's own geotagged pictures."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'map_private': True}})

        admin_user = user_manager.get_user_by_username('admin')
        assert admin_user is not None

        other_username = f"user_{uuid.uuid4().hex[:8]}"
        other_user = user_manager.create_user(other_username, 'test123', 'user')

        admin_item = astrodex.create_astrodex_item(
            admin_user.user_id, {'name': 'M31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
        )
        assert admin_item is not None
        astrodex.add_picture_to_item(
            admin_user.user_id,
            admin_item['id'],
            {
                'filename': 'admin_pic.jpg',
                'latitude': 45.1,
                'longitude': 5.2,
            },
        )

        other_item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert other_item is not None
        astrodex.add_picture_to_item(
            other_user.user_id,
            other_item['id'],
            {
                'filename': 'other_pic.jpg',
                'latitude': 48.8,
                'longitude': 2.3,
            },
        )

        response = client.get('/api/astrodex/map')
        assert response.status_code == 200
        payload = response.get_json()

        assert payload['map_private'] is True
        points = payload['points']
        assert len(points) == 1
        assert points[0]['owner_username'] == admin_user.username


def test_get_astrodex_map_internal_error_returns_500(client, monkeypatch):
    """An unexpected exception building the map payload is caught and returns a generic 500."""

    def _raise(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(astrodex_bp_module.astrodex, 'get_astrodex_map_points', _raise)

    response = client.get('/api/astrodex/map')
    assert response.status_code == 500
    assert response.get_json()['error'] == 'Internal server error'


def test_add_astrodex_item_duplicate_returns_409_with_existing_item(client, monkeypatch):
    """Adding a duplicate object returns 409 with the existing item's id and name."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')

        user = user_manager.get_user_by_username('admin')
        existing = astrodex.create_astrodex_item(
            user.user_id,
            {'name': 'M42', 'type': 'Nebula', 'catalogue': ''},
            username=user.username,
        )
        assert existing is not None

        response = client.post(
            '/api/astrodex/items',
            json={'name': 'M42', 'type': 'Nebula', 'catalogue': ''},
        )
        assert response.status_code == 409
        payload = response.get_json()
        assert payload['error'] == 'duplicate'
        assert payload['existing_item']['id'] == existing['id']
        assert payload['existing_item']['name'] == 'M42'


def test_get_astrodex_image_private_mode_blocks_other_user_images(client, monkeypatch):
    """In private mode, image endpoint must reject images not owned by current user."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        astrodex.ensure_astrodex_directories()
        monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'private': True}})

        admin_user = user_manager.get_user_by_username('admin')
        assert admin_user is not None

        other_username = f"user_{uuid.uuid4().hex[:8]}"
        other_user = user_manager.create_user(other_username, 'test123', 'user')

        admin_item = astrodex.create_astrodex_item(
            admin_user.user_id, {'name': 'M31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
        )
        assert admin_item is not None

        other_item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert other_item is not None

        astrodex.add_picture_to_item(admin_user.user_id, admin_item['id'], {'filename': 'own.jpg'})
        astrodex.add_picture_to_item(other_user.user_id, other_item['id'], {'filename': 'other.jpg'})

        own_image = os.path.join(astrodex.ASTRODEX_IMAGES_DIR, 'own.jpg')
        other_image = os.path.join(astrodex.ASTRODEX_IMAGES_DIR, 'other.jpg')
        with open(own_image, 'wb') as file_obj:
            file_obj.write(b'img')
        with open(other_image, 'wb') as file_obj:
            file_obj.write(b'img')

        own_response = client.get('/api/astrodex/images/own.jpg')
        own_response.get_data()
        own_response.close()
        assert own_response.status_code == 200

        other_response = client.get('/api/astrodex/images/other.jpg')
        other_response.get_data()
        other_response.close()
        assert other_response.status_code == 403


@pytest.fixture
def picture_store(tmp_path, monkeypatch):
    """Isolated Astrodex directories; returns the images directory."""
    monkeypatch.setattr(astrodex, 'ASTRODEX_DIR', str(tmp_path / 'astrodex'))
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path / 'astrodex' / 'images'))
    astrodex.ensure_astrodex_directories()
    return tmp_path / 'astrodex' / 'images'


def _png_bytes():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (20, 10), 'blue').save(buffer, 'PNG')
    buffer.seek(0)
    return buffer


def test_uploaded_picture_can_be_added_viewed_and_deleted(client, picture_store):
    """The normal flow: upload a file, add it to an item, view it, delete the picture and its file."""
    admin = user_manager.get_user_by_username('admin')
    item = astrodex.create_astrodex_item(admin.user_id, {'name': f'Flow {uuid.uuid4().hex[:6]}'})

    upload = client.post('/api/astrodex/upload', data={'file': (_png_bytes(), 'My photo.PNG')})
    assert upload.status_code == 200
    filename = upload.get_json()['filename']

    added = client.post(f"/api/astrodex/items/{item['id']}/pictures", json={'filename': filename})
    assert added.status_code == 200
    picture = added.get_json()['picture']
    assert picture['filename'] == filename

    viewed = client.get(f'/api/astrodex/images/{filename}')
    viewed.close()
    assert viewed.status_code == 200

    assert client.delete(f"/api/astrodex/items/{item['id']}/pictures/{picture['id']}").status_code == 200
    assert os.listdir(picture_store) == []


def test_add_picture_rejects_a_file_the_user_did_not_upload(client, picture_store):
    """The file of another member, a made-up name or a value that is not text is a 400, and adds nothing."""
    admin = user_manager.get_user_by_username('admin')
    other = user_manager.create_user(f'user_{uuid.uuid4().hex[:8]}', 'test123', 'user')
    foreign = f'{other.user_id}_{uuid.uuid4()}.jpg'
    (picture_store / foreign).write_bytes(b'jpeg')
    item = astrodex.create_astrodex_item(admin.user_id, {'name': f'Own {uuid.uuid4().hex[:6]}'})

    for filename in (foreign, f'../images/{foreign}', '../../backup/download?', 'photo.jpg', ['a.jpg'], 12):
        response = client.post(f"/api/astrodex/items/{item['id']}/pictures", json={'filename': filename})
        assert response.status_code == 400, filename

    assert astrodex.get_astrodex_item(admin.user_id, item['id'])['pictures'] == []
    assert (picture_store / foreign).exists()


def _own_picture(monkeypatch, tmpdir, filename, content, private=False):
    """Store *content* as a picture of the admin's Astrodex, in a temporary images directory."""
    monkeypatch.setenv('DATA_DIR', tmpdir)
    monkeypatch.setattr(astrodex, 'ASTRODEX_DIR', os.path.join(tmpdir, 'astrodex'))
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', os.path.join(tmpdir, 'astrodex', 'images'))
    astrodex.ensure_astrodex_directories()
    monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'astrodex': {'private': private}})
    admin_user = user_manager.get_user_by_username('admin')
    assert admin_user is not None
    item = astrodex.create_astrodex_item(
        admin_user.user_id, {'name': 'M33', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=admin_user.username
    )
    assert item is not None
    astrodex.add_picture_to_item(admin_user.user_id, item['id'], {'filename': filename})
    with open(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, filename), 'wb') as file_obj:
        file_obj.write(content)


def test_get_astrodex_image_thumb_serves_a_small_webp_preview(client, monkeypatch):
    """``?size=thumb`` serves a WebP preview no larger than the preview size, cacheable privately."""
    import io

    from PIL import Image

    from utils import image_thumbnails

    image_thumbnails.clear_cache()
    buffer = io.BytesIO()
    Image.new('RGB', (2000, 1000), (30, 60, 90)).save(buffer, format='JPEG')
    filename = f'thumb_{uuid.uuid4().hex[:8]}.jpg'
    with tempfile.TemporaryDirectory() as tmpdir:
        _own_picture(monkeypatch, tmpdir, filename, buffer.getvalue())

        response = client.get(f'/api/astrodex/images/{filename}?size=thumb')
        data = response.get_data()
        response.close()

        assert response.status_code == 200
        assert response.mimetype == 'image/webp'
        assert 'private' in response.headers['Cache-Control']
        preview = Image.open(io.BytesIO(data))
        assert max(preview.size) == image_thumbnails.THUMBNAIL_MAX_SIDE

        original = client.get(f'/api/astrodex/images/{filename}')
        original_data = original.get_data()
        original.close()
        assert original.mimetype == 'image/jpeg'
        assert original_data == buffer.getvalue()


def test_get_astrodex_image_medium_and_unknown_sizes(client, monkeypatch):
    """``?size=medium`` serves a 1080 px preview; an unknown size serves the original."""
    import io

    from PIL import Image

    from utils import image_thumbnails

    image_thumbnails.clear_cache()
    buffer = io.BytesIO()
    Image.new('RGB', (3000, 2000), (30, 60, 90)).save(buffer, format='JPEG')
    filename = f'medium_{uuid.uuid4().hex[:8]}.jpg'
    with tempfile.TemporaryDirectory() as tmpdir:
        _own_picture(monkeypatch, tmpdir, filename, buffer.getvalue())

        medium = client.get(f'/api/astrodex/images/{filename}?size=medium')
        medium_data = medium.get_data()
        medium.close()
        assert medium.mimetype == 'image/webp'
        assert max(Image.open(io.BytesIO(medium_data)).size) == image_thumbnails.MEDIUM_MAX_SIDE

        unknown = client.get(f'/api/astrodex/images/{filename}?size=huge')
        unknown_data = unknown.get_data()
        unknown.close()
        assert unknown.mimetype == 'image/jpeg'
        assert unknown_data == buffer.getvalue()


def test_preview_of_a_name_leaving_the_pictures_directory_is_refused(monkeypatch, tmp_path):
    """A file name that resolves outside the Astrodex pictures directory gets no preview."""
    images_dir = tmp_path / 'images'
    images_dir.mkdir()
    (tmp_path / 'outside.jpg').write_bytes(b'not served')
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(images_dir))
    rendered = []
    monkeypatch.setattr(astrodex_bp_module, 'thumbnail_bytes', lambda *args: rendered.append(args))

    assert astrodex_bp_module._astrodex_image_preview('../outside.jpg', 320) is None
    assert rendered == []


def test_get_astrodex_image_thumb_falls_back_to_the_original_file(client, monkeypatch):
    """A file Pillow cannot read is served as is rather than failing."""
    filename = f'raw_{uuid.uuid4().hex[:8]}.jpg'
    with tempfile.TemporaryDirectory() as tmpdir:
        _own_picture(monkeypatch, tmpdir, filename, b'not a picture')

        response = client.get(f'/api/astrodex/images/{filename}?size=thumb')
        data = response.get_data()
        response.close()

        assert response.status_code == 200
        assert data == b'not a picture'


def test_get_astrodex_image_thumb_keeps_the_access_check(client, monkeypatch):
    """The preview of a picture the user may not see is refused like the original."""
    other_user = user_manager.create_user(f"user_{uuid.uuid4().hex[:8]}", 'test123', 'user')
    filename = f'hidden_{uuid.uuid4().hex[:8]}.jpg'
    with tempfile.TemporaryDirectory() as tmpdir:
        _own_picture(monkeypatch, tmpdir, 'mine.jpg', b'img', private=True)
        item = astrodex.create_astrodex_item(
            other_user.user_id, {'name': 'M42', 'type': 'Nebula', 'catalogue': 'Messier'}, username=other_user.username
        )
        assert item is not None
        astrodex.add_picture_to_item(other_user.user_id, item['id'], {'filename': filename})
        with open(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, filename), 'wb') as file_obj:
            file_obj.write(b'img')

        response = client.get(f'/api/astrodex/images/{filename}?size=thumb')
        response.get_data()
        response.close()

        assert response.status_code == 403


def test_resolve_picture_location_snapshot_falls_through_on_lookup_miss(monkeypatch):
    """Defensive branch: location_id resolves as accessible but a direct lookup
    still misses (e.g. a race with a concurrent delete) - must fall through to
    the custom-label/empty path rather than crash."""
    fake_user = types.SimpleNamespace(user_id='u1')
    monkeypatch.setattr(astrodex_bp_module, 'load_config', lambda: {'locations': []})
    monkeypatch.setattr(astrodex_bp_module, 'get_locations_for_user', lambda config, user: [{'id': 'loc-1'}])
    monkeypatch.setattr(astrodex_bp_module, 'get_location_by_id', lambda config, loc_id: None)

    result = astrodex_bp_module._resolve_picture_location_snapshot('loc-1', fake_user)

    assert result == astrodex_bp_module._EMPTY_PICTURE_LOCATION


def _fake_collection_dataset(*_args, **_kwargs):
    """Two Messier objects plus one body, in the dataclass shape the real dataset uses."""
    from skytonight.skytonight_models import SkyTonightTarget

    return {
        'targets': [
            SkyTonightTarget.from_dict(
                {
                    'target_id': 'dso-m31',
                    'category': 'deep_sky',
                    'object_type': 'Galaxy',
                    'preferred_name': 'Andromeda Galaxy',
                    'catalogue_names': {'Messier': 'M 31'},
                    'aliases': ['M 31', 'Andromeda Galaxy'],
                    'constellation': 'And',
                    'magnitude': 3.4,
                    'coordinates': {'ra_hours': 0.712, 'dec_degrees': 41.269},
                }
            ),
            SkyTonightTarget.from_dict(
                {
                    'target_id': 'dso-m42',
                    'category': 'deep_sky',
                    'object_type': 'Nebula',
                    'preferred_name': 'Orion Nebula',
                    'catalogue_names': {'Messier': 'M 42'},
                    'aliases': ['M 42', 'Orion Nebula'],
                    'constellation': 'Ori',
                    'magnitude': 4.0,
                    'coordinates': {'ra_hours': 5.588, 'dec_degrees': -5.391},
                }
            ),
            SkyTonightTarget.from_dict(
                {
                    'target_id': 'body-mars',
                    'category': 'bodies',
                    'object_type': 'Planet',
                    'preferred_name': 'Mars',
                    'catalogue_names': {'Bodies': 'Mars'},
                    'coordinates': None,
                }
            ),
        ]
    }


def test_collection_catalogues_api(client, monkeypatch):
    """The catalogue picker lists browsable catalogues with their captured counts."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(skytonight_targets, 'load_targets_dataset', _fake_collection_dataset)

        user = user_manager.get_user_by_username('admin')
        astrodex.create_astrodex_item(
            user.user_id, {'name': 'M 31', 'type': 'Galaxy', 'catalogue': 'Messier'}, username=user.username
        )

        response = client.get('/api/astrodex/collection/catalogues')
        assert response.status_code == 200

        catalogues = {entry['id']: entry for entry in response.get_json()['catalogues']}
        assert catalogues['Messier'] == {'id': 'Messier', 'total': 2, 'caught': 1}
        # One dataset body (Mars) plus the synthetic Sun entry.
        assert catalogues['Bodies']['total'] == 2


def test_collection_page_api(client, monkeypatch):
    """A collection page returns cards annotated with their captured state."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(skytonight_targets, 'load_targets_dataset', _fake_collection_dataset)

        user = user_manager.get_user_by_username('admin')
        item = astrodex.create_astrodex_item(
            user.user_id,
            {'name': 'M31 - Andromeda Galaxy', 'type': 'Galaxy', 'catalogue': 'Messier'},
            username=user.username,
        )
        astrodex.add_picture_to_item(user.user_id, item['id'], {'filename': 'andromeda.jpg', 'is_main': True})

        response = client.get('/api/astrodex/collection?catalogue=Messier&sort=catalogue_id')
        assert response.status_code == 200

        payload = response.get_json()
        assert payload['total'] == 2
        assert payload['caught'] == 1

        cards = {card['catalogue_id']: card for card in payload['items']}
        assert cards['M 31']['caught'] is True
        assert cards['M 31']['image_url'] == '/api/astrodex/images/andromeda.jpg?size=thumb'
        assert cards['M 42']['caught'] is False
        assert cards['M 42']['image_source'] == 'dss2'

        # Constellations are expanded from the dataset's IAU abbreviations so the
        # frontend's `constellations.*` translations resolve.
        assert cards['M 31']['constellation'] == 'Andromeda'
        assert cards['M 42']['constellation'] == 'Orion'
        assert cards['M 31']['difficulty'] in ('beginner', 'intermediate', 'advanced')


def test_collection_page_api_filters_by_difficulty(client, monkeypatch):
    """The difficulty filter narrows the page and is reflected in filtered_total."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, 'astrodex')
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, 'images')
        monkeypatch.setattr(skytonight_targets, 'load_targets_dataset', _fake_collection_dataset)

        response = client.get('/api/astrodex/collection?catalogue=Messier&difficulty=beginner')
        assert response.status_code == 200

        payload = response.get_json()
        assert payload['total'] == 2
        assert payload['items'], 'expected at least one beginner target'
        assert all(card['difficulty'] == 'beginner' for card in payload['items'])
        assert payload['filtered_total'] == len(payload['items'])


def test_collection_page_api_requires_a_catalogue(client):
    """Without a catalogue there is nothing to page through - reject rather than guess."""
    response = client.get('/api/astrodex/collection')
    assert response.status_code == 400


def test_collection_catalogues_api_internal_error_returns_500(client, monkeypatch):
    """An unexpected exception building the catalogue list is caught and returns a generic 500."""

    def _raise(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(astrodex_bp_module.catalogue_collection, 'list_catalogues', _raise)

    response = client.get('/api/astrodex/collection/catalogues')
    assert response.status_code == 500
    assert response.get_json()['error'] == 'Internal server error'


def test_collection_page_api_internal_error_returns_500(client, monkeypatch):
    """An unexpected exception building a collection page is caught and returns a generic 500."""

    def _raise(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(astrodex_bp_module.catalogue_collection, 'get_collection_page', _raise)

    response = client.get('/api/astrodex/collection?catalogue=Messier')
    assert response.status_code == 500
    assert response.get_json()['error'] == 'Internal server error'


class TestFieldChecks:
    """What the write routes accept: plain texts and plausible figures, 400 otherwise."""

    @pytest.fixture
    def item(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(astrodex, 'ASTRODEX_DIR', str(tmp_path / 'astrodex'))
        monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path / 'astrodex' / 'images'))
        user = user_manager.get_user_by_username('admin')
        created = astrodex.create_astrodex_item(user.user_id, {'name': f'Target {uuid.uuid4().hex[:6]}'})
        filename = f'{user.user_id}_{uuid.uuid4()}.jpg'
        picture = astrodex.add_picture_to_item(user.user_id, created['id'], {'filename': filename})
        yield {'user_id': user.user_id, 'item_id': created['id'], 'picture_id': picture['id']}
        astrodex.delete_astrodex_item(user.user_id, created['id'])

    @pytest.mark.parametrize('body', [['M 31'], 'M 31', 5, None])
    def test_a_body_that_is_no_object_is_refused(self, client, item, body):
        base = f"/api/astrodex/items/{item['item_id']}"
        assert client.post('/api/astrodex/items', json=body).status_code == 400
        assert client.put(base, json=body).status_code == 400
        assert client.post(f'{base}/pictures', json=body).status_code == 400
        assert client.put(f"{base}/pictures/{item['picture_id']}", json=body).status_code == 400

    @pytest.mark.parametrize('field', ['name', 'type', 'catalogue', 'constellation', 'notes'])
    def test_item_texts_are_texts(self, client, item, field):
        body = {'name': 'M 31', field: ['x']}
        response = client.post('/api/astrodex/items', json=body)
        assert response.status_code == 400
        assert field in response.get_json()['error']

    @pytest.mark.parametrize(
        'updates',
        [
            {'date': ['2026-01-01']},
            {'filters': {'Ha': 1}},
            {'location_name': 'x' * 5000},
            {'rating': 1e300},
            {'frames': 10**12},
            {'exposition_time': 10**12},
            {'integration_minutes': 1e300},
            {'integration_minutes': 'nan'},
        ],
    )
    def test_picture_updates_that_are_refused(self, client, item, updates):
        url = f"/api/astrodex/items/{item['item_id']}/pictures/{item['picture_id']}"
        before = astrodex.get_astrodex_item(item['user_id'], item['item_id'])
        assert client.put(url, json=updates).status_code == 400
        assert astrodex.get_astrodex_item(item['user_id'], item['item_id']) == before

    def test_usual_picture_updates_are_stored(self, client, item):
        url = f"/api/astrodex/items/{item['item_id']}/pictures/{item['picture_id']}"
        updates = {
            'date': '2026-01-01',
            'filters': 'Ha, OIII',
            'iso': 800,
            'rating': 4.5,
            'frames': 120,
            'exposition_time': 300,
            'integration_minutes': 600,
        }
        assert client.put(url, json=updates).status_code == 200
        picture = astrodex.get_astrodex_item(item['user_id'], item['item_id'])['pictures'][0]
        assert {field: picture[field] for field in updates} == updates


def test_upload_says_why_a_picture_is_refused(client, picture_store, monkeypatch):
    """Too many pixels, too large a file and no picture at all each have their own answer; nothing stays."""
    from utils import uploads

    def _send(data):
        return client.post('/api/astrodex/upload', data={'file': (io.BytesIO(data), 'photo.png')})

    costly = _send(png_announcing(20_000, 20_000))
    assert (costly.status_code, costly.get_json()['error_key']) == (413, 'upload.error_picture_too_large')
    other = _send(b'not a picture')
    assert (other.status_code, other.get_json()['error_key']) == (400, 'upload.error_picture_invalid')
    monkeypatch.setattr(uploads, 'MAX_UPLOAD_BYTES', 10)
    large = _send(_png_bytes().getvalue())
    assert (large.status_code, large.get_json()['error_key']) == (413, 'upload.error_file_too_large')
    assert os.listdir(picture_store) == []


def test_a_stored_picture_too_costly_to_preview_is_served_whole(client, picture_store):
    """One uploaded before the limit existed stays visible: the original file takes the preview's place."""
    admin = user_manager.get_user_by_username('admin')
    item = astrodex.create_astrodex_item(admin.user_id, {'name': f'Old {uuid.uuid4().hex[:6]}'})
    filename = client.post('/api/astrodex/upload', data={'file': (_png_bytes(), 'old.png')}).get_json()['filename']
    assert client.post(f"/api/astrodex/items/{item['id']}/pictures", json={'filename': filename}).status_code == 200
    costly = png_announcing(20_000, 20_000)
    with open(os.path.join(picture_store, filename), 'wb') as handle:
        handle.write(costly)
    shown = client.get(f'/api/astrodex/images/{filename}?size=thumb')
    assert (shown.status_code, shown.data) == (200, costly)
    shown.close()
