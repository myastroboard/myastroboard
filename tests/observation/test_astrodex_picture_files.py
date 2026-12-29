"""Tests for the ownership of Astrodex picture files.

A picture record names a file of the shared images directory. These tests check that a
record only ever gives access to files of the account that holds it: when the record is
created, when the file is read, and when it is deleted.
"""

import os
import uuid

import pytest
from PIL import Image

from connectors import mqtt_payloads
from connectors.mqtt_connector import MqttConnector
from db import documents
from observation import astrodex, astrodex_stream, catalogue_collection, myastroshine_integration
from utils import user_data

ALICE = '11111111-1111-4111-8111-111111111111'
BOB = '22222222-2222-4222-8222-222222222222'


@pytest.fixture
def images_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(astrodex, 'ASTRODEX_DIR', str(tmp_path / 'astrodex'))
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path / 'astrodex' / 'images'))
    astrodex.ensure_astrodex_directories()
    return tmp_path / 'astrodex' / 'images'


def _store(images_dir, name):
    """Write a small real picture under *name* and return the name."""
    Image.new('RGB', (40, 30), color='red').save(images_dir / name, 'JPEG')
    return name


def _upload(images_dir, user_id):
    """A picture stored the way the upload route stores it."""
    return _store(images_dir, f'{user_id}_{uuid.uuid4()}.jpg')


def _record(user_id, filename):
    """Store an Astrodex with one picture record naming *filename*, whoever owns the file.

    Goes straight to the database, like a record written before names were checked or one
    that came back with a restored backup.
    """
    picture = {'id': f'pic-{user_id}', 'filename': filename, 'is_main': True, 'date': '2026-09-20'}
    item = {'id': f'item-{user_id}', 'name': 'M 31', 'pictures': [picture]}
    documents.put_document(user_id, 'astrodex', {'username': 'member', 'items': [item]})
    return f'item-{user_id}', f'pic-{user_id}'


class TestIsOwnUpload:
    """astrodex.is_own_upload: what a client may name when it adds a picture."""

    def test_accepts_a_picture_the_user_uploaded(self, images_dir):
        assert astrodex.is_own_upload(ALICE, _upload(images_dir, ALICE)) is True

    def test_rejects_the_upload_of_another_user(self, images_dir):
        assert astrodex.is_own_upload(ALICE, _upload(images_dir, BOB)) is False

    def test_rejects_an_upload_name_without_a_file(self, images_dir):
        assert astrodex.is_own_upload(ALICE, f'{ALICE}_{uuid.uuid4()}.jpg') is False

    @pytest.mark.parametrize('user_id', ['', None])
    def test_rejects_an_empty_user_id(self, images_dir, user_id):
        name = _store(images_dir, f'_{uuid.uuid4()}.jpg')
        assert astrodex.is_own_upload(user_id, name) is False

    @pytest.mark.parametrize(
        'template',
        [
            '',
            'photo.jpg',
            '../../backup/download?',
            '{own}/../{foreign}',
            './{foreign}',
            '{own}\n',
            '{own}?size=thumb',
            '{user}_photo.jpg',
            '{user}_{uuid}.svg',
            '{user}_{uuid}',
        ],
    )
    def test_rejects_any_other_name(self, images_dir, template):
        name = template.format(
            own=_upload(images_dir, ALICE), foreign=_upload(images_dir, BOB), user=ALICE, uuid=uuid.uuid4()
        )
        assert astrodex.is_own_upload(ALICE, name) is False

    @pytest.mark.parametrize('value', [None, 12, ['a.jpg'], {'name': 'a.jpg'}, True])
    def test_rejects_a_value_that_is_not_text(self, images_dir, value):
        assert astrodex.is_own_upload(ALICE, value) is False


class TestOwnsPictureFile:
    """astrodex.owns_picture_file: who a file named by a stored record belongs to."""

    def test_prefixed_name_belongs_to_the_account_of_its_prefix(self):
        name = f'{BOB}_{uuid.uuid4()}.jpg'
        assert astrodex.owns_picture_file(BOB, name) is True
        assert astrodex.owns_picture_file(ALICE, name) is False

    def test_prefix_of_another_account_is_recognised_in_any_case(self):
        account = 'abcdefab-cdef-4bcd-8fab-cdefabcdefab'
        assert astrodex.owns_picture_file(ALICE, f'{account.upper()}_photo.jpg') is False

    def test_older_name_belongs_to_the_only_account_that_records_it(self):
        _record(ALICE, 'alice_m31.jpg')
        assert astrodex.owns_picture_file(ALICE, 'alice_m31.jpg') is True

    def test_older_name_recorded_by_two_accounts_belongs_to_neither(self):
        _record(ALICE, 'alice_m31.jpg')
        _record(BOB, 'alice_m31.jpg')
        assert astrodex.owns_picture_file(ALICE, 'alice_m31.jpg') is False
        assert astrodex.owns_picture_file(BOB, 'alice_m31.jpg') is False

    @pytest.mark.parametrize('name', [None, '', 7, './{name}', 'x/../{name}', 'x\\..\\{name}'])
    def test_a_name_that_is_not_a_plain_file_name_belongs_to_nobody(self, name):
        if isinstance(name, str):
            name = name.format(name=f'{ALICE}_{uuid.uuid4()}.jpg')
        assert astrodex.owns_picture_file(ALICE, name) is False


class TestAddPicture:
    def test_add_picture_refuses_the_file_of_another_user(self, images_dir):
        name = _upload(images_dir, BOB)
        item = astrodex.create_astrodex_item(ALICE, {'name': 'M 31'})
        assert astrodex.add_picture_to_item(ALICE, item['id'], {'filename': name}) is None
        assert astrodex.get_astrodex_item(ALICE, item['id'])['pictures'] == []

    def test_add_picture_refuses_an_older_file_recorded_by_another_user(self, images_dir):
        _record(BOB, _store(images_dir, 'bob_m31.jpg'))
        item = astrodex.create_astrodex_item(ALICE, {'name': 'M 31'})
        assert astrodex.add_picture_to_item(ALICE, item['id'], {'filename': 'bob_m31.jpg'}) is None

    def test_add_picture_accepts_an_own_upload(self, images_dir):
        name = _upload(images_dir, ALICE)
        item = astrodex.create_astrodex_item(ALICE, {'name': 'M 31'})
        assert astrodex.add_picture_to_item(ALICE, item['id'], {'filename': name})['filename'] == name


class TestDelete:
    """Deleting a picture or an item removes the files of its owner, and no other."""

    def test_delete_picture_keeps_the_file_of_another_user(self, images_dir):
        name = _upload(images_dir, BOB)
        item_id, picture_id = _record(ALICE, name)
        assert astrodex.delete_picture(ALICE, item_id, picture_id) is True
        assert astrodex.get_astrodex_item(ALICE, item_id)['pictures'] == []
        assert (images_dir / name).exists()

    def test_delete_item_keeps_the_file_of_another_user(self, images_dir):
        name = _upload(images_dir, BOB)
        item_id, _picture_id = _record(ALICE, name)
        assert astrodex.delete_astrodex_item(ALICE, item_id) is True
        assert astrodex.get_astrodex_item(ALICE, item_id) is None
        assert (images_dir / name).exists()

    def test_delete_picture_keeps_an_older_file_another_user_also_records(self, images_dir):
        name = _store(images_dir, 'bob_m31.jpg')
        _record(BOB, name)
        item_id, picture_id = _record(ALICE, name)
        assert astrodex.delete_picture(ALICE, item_id, picture_id) is True
        assert (images_dir / name).exists()

    @pytest.mark.parametrize('older_name', [False, True])
    def test_delete_picture_removes_the_own_file(self, images_dir, older_name):
        name = _store(images_dir, 'alice_m31.jpg') if older_name else _upload(images_dir, ALICE)
        item_id, picture_id = _record(ALICE, name)
        assert astrodex.delete_picture(ALICE, item_id, picture_id) is True
        assert not (images_dir / name).exists()

    @pytest.mark.parametrize('older_name', [False, True])
    def test_delete_item_removes_the_own_file(self, images_dir, older_name):
        name = _store(images_dir, 'alice_m31.jpg') if older_name else _upload(images_dir, ALICE)
        item_id, _picture_id = _record(ALICE, name)
        assert astrodex.delete_astrodex_item(ALICE, item_id) is True
        assert not (images_dir / name).exists()


class TestRead:
    """Every reader of a picture file applies the same ownership rule."""

    def test_private_mode_hides_a_file_of_another_user(self, images_dir):
        name = _upload(images_dir, BOB)
        _record(BOB, name)
        _record(ALICE, name)
        assert astrodex.can_user_view_image(ALICE, name, private_mode=True) is False
        assert astrodex.can_user_view_image(BOB, name, private_mode=True) is True
        assert astrodex.can_user_view_image(ALICE, name, private_mode=False) is True

    def test_private_mode_shows_an_own_older_file(self, images_dir):
        _record(ALICE, _store(images_dir, 'alice_m31.jpg'))
        assert astrodex.can_user_view_image(ALICE, 'alice_m31.jpg', private_mode=True) is True

    def test_picture_file_path(self, images_dir):
        own, foreign = _upload(images_dir, ALICE), _upload(images_dir, BOB)
        assert astrodex.picture_file_path(ALICE, own) == os.path.realpath(images_dir / own)
        assert astrodex.picture_file_path(ALICE, foreign) is None

    def test_personal_stream_leaves_out_a_file_of_another_user(self, images_dir):
        _record(ALICE, _upload(images_dir, BOB))
        assert astrodex_stream._eligible_pictures_personal(ALICE) == []
        own = _upload(images_dir, ALICE)
        _record(ALICE, own)
        assert [picture['filename'] for picture in astrodex_stream._eligible_pictures_personal(ALICE)] == [own]

    def test_shared_stream_shows_a_file_under_its_owner_only(self, images_dir):
        name = _upload(images_dir, BOB)
        _record(BOB, name)
        _record(ALICE, name)
        assert [picture['filename'] for picture in astrodex_stream._eligible_pictures_shared()] == [name]

    def test_myastroshine_source_leaves_out_a_file_of_another_user(self, images_dir):
        item_id, picture_id = str(uuid.uuid4()), str(uuid.uuid4())
        claims = {'user_id': ALICE, 'item_id': item_id, 'picture_id': picture_id}

        def record(filename):
            picture = {'id': picture_id, 'filename': filename}
            documents.put_document(
                ALICE, 'astrodex', {'items': [{'id': item_id, 'name': 'M 31', 'pictures': [picture]}]}
            )

        record(_upload(images_dir, BOB))
        assert myastroshine_integration.resolve_source_image_path(claims) is None
        own = _upload(images_dir, ALICE)
        record(own)
        assert myastroshine_integration.resolve_source_image_path(claims) == os.path.realpath(images_dir / own)

    def test_mqtt_picture_leaves_out_a_file_of_another_user(self, images_dir, monkeypatch):
        monkeypatch.setattr(mqtt_payloads, 'encode_thumbnail', lambda path, *_limits: os.path.basename(path).encode())
        connector = MqttConnector({})
        own, foreign = _upload(images_dir, ALICE), _upload(images_dir, BOB)
        assert mqtt_payloads._image_loader(connector, ALICE, {'filename': own})() == own.encode()
        assert mqtt_payloads._image_loader(connector, ALICE, {'filename': foreign})() is None

    def test_personal_export_leaves_out_a_file_of_another_user(self, images_dir):
        _record(ALICE, _upload(images_dir, BOB))
        assert user_data._legacy_astrodex_pictures(ALICE) == []
        _record(ALICE, _store(images_dir, 'alice_m31.jpg'))
        assert [name for name, _path in user_data._legacy_astrodex_pictures(ALICE)] == ['alice_m31.jpg']


def test_collection_card_encodes_the_file_name_in_its_url(monkeypatch):
    """A file name is one path segment of the image URL, whatever characters it holds."""
    item = {'id': 'i', 'name': 'M 31', 'pictures': [{'id': 'p', 'filename': '../x y?z.jpg', 'is_main': True}]}
    fields = ('preferred_name', 'object_type', 'constellation', 'magnitude', 'size_arcmin', 'difficulty')
    entry = {'target_id': 'dso-1', 'catalogue_id': 'M 31', **dict.fromkeys(fields)}
    monkeypatch.setattr(catalogue_collection, '_target_key_candidates', lambda _entry: {'m31'})
    card = catalogue_collection._annotate(entry, {'m31': item})
    assert card['image_url'] == '/api/astrodex/images/..%2Fx%20y%3Fz.jpg?size=thumb'
