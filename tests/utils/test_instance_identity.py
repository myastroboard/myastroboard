"""The instance's own name, logo and description (utils/instance_identity.py)."""

import io
import os
import threading

import pytest
from PIL import Image

from tests.utils.picture_files import encoded, png_announcing
from tests.utils.test_backup_files import picture_with_position
from utils import app_settings, instance_identity
from utils.instance_identity import IdentityError

RIGHT_TO_LEFT_OVERRIDE = chr(0x202E)


@pytest.fixture
def instance_dir(tmp_path, monkeypatch):
    """Where this test keeps the logo."""
    directory = tmp_path / 'instance'
    monkeypatch.setattr(instance_identity, 'INSTANCE_DIR', str(directory))
    return directory


def _store(**values):
    """Put values straight in the settings, as a restored backup does."""
    app_settings.save_app_settings({**app_settings.get_app_settings(), **values})


def _logo(width=300, height=200, colour=(200, 30, 30, 255)):
    return encoded(Image.new('RGBA', (width, height), colour), 'PNG')


class TestText:
    def test_nothing_set_is_myastroboard(self, instance_dir):
        """An instance that sets nothing keeps the name, and no address of a logo is given."""
        identity = instance_identity.get_identity()
        assert identity.name == 'MyAstroBoard'
        assert identity.description == ''
        assert identity.logo_path() is None
        assert not identity.is_custom
        assert identity.version == ''

    @pytest.mark.parametrize('value', [None, '', '   '])
    def test_an_empty_name_is_unset(self, value):
        assert instance_identity.normalize_name(value) == ''

    def test_a_name_is_trimmed_and_keeps_its_accents(self):
        name = f'  Club {chr(0xC9)}toile  '
        assert instance_identity.normalize_name(name) == f'Club {chr(0xC9)}toile'

    def test_a_name_is_one_line(self):
        assert instance_identity.normalize_name('Club\nOrion') == 'Club Orion'

    @pytest.mark.parametrize(
        ('value', 'key'),
        [
            ('x' * 41, 'settings.instance_name_too_long'),
            ('bell\x07', 'settings.instance_name_invalid'),
            (f'Club{RIGHT_TO_LEFT_OVERRIDE}', 'settings.instance_name_invalid'),
            (42, 'settings.instance_name_invalid'),
            ({'name': 'x'}, 'settings.instance_name_invalid'),
        ],
    )
    def test_a_name_that_cannot_be_shown_is_refused(self, value, key):
        with pytest.raises(IdentityError) as caught:
            instance_identity.normalize_name(value)
        assert caught.value.key == key

    def test_the_longest_name_is_accepted(self):
        assert instance_identity.normalize_name('x' * instance_identity.NAME_MAX_LENGTH) == 'x' * 40

    def test_a_description_keeps_its_line_breaks(self):
        assert instance_identity.normalize_description(' First\r\nSecond ') == 'First\nSecond'

    @pytest.mark.parametrize('value', ['x' * 281, 12, ['a']])
    def test_a_description_that_does_not_fit_is_refused(self, value):
        with pytest.raises(IdentityError) as caught:
            instance_identity.normalize_description(value)
        assert caught.value.key == 'settings.instance_description_too_long'

    def test_stored_values_that_are_not_valid_count_as_unset(self, instance_dir):
        """A restored backup is written as it is: what it holds is checked again when it is read."""
        _store(instance_name='x' * 500, instance_description=['not', 'text'], instance_logo='../../secret')
        assert instance_identity.get_identity() == instance_identity.InstanceIdentity()


class TestLogo:
    def test_pictures_have_their_sizes_and_format(self):
        pictures = instance_identity.process_logo(_logo(1200, 300))
        assert set(pictures) == set(instance_identity.LOGO_VARIANTS)
        sizes = {}
        for variant, content in pictures.items():
            with Image.open(io.BytesIO(content)) as picture:
                assert picture.format == 'PNG'
                sizes[variant] = picture.size
        assert sizes == {
            'logo': (512, 128),
            'icon-32': (32, 32),
            'icon-192': (192, 192),
            'icon-512': (512, 512),
            'icon-apple': (180, 180),
            'icon-maskable': (512, 512),
        }

    def test_a_wide_logo_is_centred_and_not_stretched(self):
        """The square icons keep the proportions: the logo in the middle, nothing above or below."""
        pictures = instance_identity.process_logo(_logo(400, 100))
        with Image.open(io.BytesIO(pictures['icon-192'])) as icon:
            assert icon.getpixel((96, 96)) == (200, 30, 30, 255)
            assert icon.getpixel((96, 10))[3] == 0
            assert icon.getpixel((96, 181))[3] == 0

    @pytest.mark.parametrize('variant', ['icon-apple', 'icon-maskable'])
    def test_phone_icons_are_opaque(self, variant):
        """Phones paint transparent parts black, so these icons have a background."""
        picture = Image.open(io.BytesIO(instance_identity.process_logo(_logo())[variant]))
        assert picture.mode == 'RGB'
        assert picture.getpixel((0, 0)) == (0x0B, 0x12, 0x20)

    def test_the_position_of_a_photo_is_gone(self):
        """A photo sent as a logo carries the position it was taken at, which would be public."""
        for content in instance_identity.process_logo(picture_with_position()).values():
            assert b'SERIAL-12345' not in content
            with Image.open(io.BytesIO(content)) as picture:
                assert not dict(picture.getexif())
                assert not picture.info.get('exif')

    @pytest.mark.parametrize(
        ('data', 'key'),
        [
            (b'', 'settings.instance_logo_invalid'),
            (b'plain text', 'settings.instance_logo_invalid'),
            (
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                'settings.instance_logo_invalid',
            ),
            (b'GIF89a' + b'\x00' * 40, 'settings.instance_logo_invalid'),
            (png_announcing(60000, 60000), 'settings.instance_logo_too_large'),
            (b'\x00' * (instance_identity.LOGO_MAX_UPLOAD_BYTES + 1), 'settings.instance_logo_too_large'),
        ],
    )
    def test_anything_but_a_reasonable_picture_is_refused(self, instance_dir, data, key):
        with pytest.raises(IdentityError) as caught:
            instance_identity.set_logo(data)
        assert caught.value.key == key
        assert not instance_dir.exists() or not os.listdir(instance_dir)

    def test_content_after_the_picture_is_not_kept(self):
        """A file that is a picture and something else at once is served as a picture only."""
        pictures = instance_identity.process_logo(_logo() + b'<script>alert(1)</script>')
        assert all(b'<script>' not in content for content in pictures.values())

    def test_replacing_removes_the_previous_files(self, instance_dir):
        first = instance_identity.set_logo(_logo())
        second = instance_identity.set_logo(_logo(50, 50))
        assert first != second
        assert instance_identity.get_identity().logo == second
        assert sorted(os.listdir(instance_dir)) == sorted(
            f'{second}_{variant}.png' for variant in instance_identity.LOGO_VARIANTS
        )

    def test_removing_goes_back_to_the_default(self, instance_dir):
        instance_identity.set_logo(_logo())
        instance_identity.remove_logo()
        assert os.listdir(instance_dir) == []
        assert instance_identity.get_identity().logo == ''
        instance_identity.remove_logo()

    def test_a_logo_that_cannot_be_recorded_leaves_no_file(self, instance_dir, monkeypatch):
        current = instance_identity.set_logo(_logo())

        def _fail(_version):
            raise OSError('disk full')

        monkeypatch.setattr(instance_identity, '_replace_logo_setting', _fail)
        with pytest.raises(OSError, match='disk full'):
            instance_identity.set_logo(_logo())
        assert {name.split('_')[0] for name in os.listdir(instance_dir)} == {current}

    def test_a_logo_without_its_file_counts_as_unset(self, instance_dir):
        _store(instance_logo='0123456789abcdef')
        assert instance_identity.get_identity().logo == ''

    @pytest.mark.parametrize(
        ('version', 'variant'),
        [
            ('..', 'logo'),
            ('0123456789abcdef', '../../secret'),
            ('0123456789abcdef/..', 'logo'),
            ('0123456789ABCDEF', 'logo'),
            ('', 'logo'),
            ('0123456789abcdef\n', 'logo'),
        ],
    )
    def test_no_other_file_can_be_named(self, instance_dir, version, variant):
        instance_dir.mkdir()
        (instance_dir.parent / 'secret.png').write_bytes(b'x')
        assert instance_identity.logo_file(version, variant) is None

    def test_changing_the_logo_keeps_the_other_settings(self, instance_dir):
        _store(instance_name='Club', log_retention_days=12)
        instance_identity.set_logo(_logo())
        settings = app_settings.get_app_settings()
        assert settings['instance_name'] == 'Club'
        assert settings['log_retention_days'] == 12

    def test_two_uploads_at_once_leave_one_logo(self, instance_dir):
        """Whichever is recorded last wins; the files of the other are removed."""
        barrier = threading.Barrier(4)
        errors = []

        def _upload():
            try:
                barrier.wait()
                instance_identity.set_logo(_logo(60, 60))
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=_upload) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        current = instance_identity.get_identity().logo
        assert {name.split('_')[0] for name in os.listdir(instance_dir)} == {current}


class TestManifestAndNotifications:
    MANIFEST = {'name': 'MyAstroBoard', 'short_name': 'MyAstroBoard', 'id': '/', 'icons': [{'src': '/static/a.png'}]}

    def test_a_name_alone_keeps_the_icons(self):
        identity = instance_identity.InstanceIdentity(name='Club')
        manifest = instance_identity.personalize_manifest(self.MANIFEST, identity)
        assert manifest == {**self.MANIFEST, 'name': 'Club', 'short_name': 'Club'}
        assert self.MANIFEST['name'] == 'MyAstroBoard'

    def test_a_logo_replaces_the_icons(self):
        identity = instance_identity.InstanceIdentity(logo='0123456789abcdef')
        icons = instance_identity.personalize_manifest(self.MANIFEST, identity)['icons']
        assert [(icon['sizes'], icon['purpose']) for icon in icons] == [
            ('192x192', 'any'),
            ('512x512', 'any'),
            ('512x512', 'maskable'),
        ]
        assert all(icon['src'].startswith('/instance/') for icon in icons)

    def test_the_version_follows_the_name_and_the_logo_only(self):
        """The manifest is fetched again when it changes, not for a new description."""
        base = instance_identity.InstanceIdentity(name='Club')
        assert base.version == instance_identity.InstanceIdentity(name='Club', description='New').version
        assert base.version != instance_identity.InstanceIdentity(name='Club 2').version
        assert base.version != instance_identity.InstanceIdentity(name='Club', logo='0123456789abcdef').version

    def test_notifications_carry_the_logo(self, instance_dir):
        assert instance_identity.notification_icon() == '/static/ico/android/launchericon-192x192.png'
        version = instance_identity.set_logo(_logo())
        assert instance_identity.notification_icon() == f'/instance/icon-192.png?v={version}'
