"""The pictures and attachments of a restored backup: complete before an old file goes."""

import io
import os
import zipfile

import pytest
from PIL import Image

from tests.utils.picture_files import encoded
from utils import backup_files, image_decode

GPS_IFD = 0x8825


def picture_with_position(colour=(10, 120, 200)):
    """A JPEG as a phone takes it: position and serial number inside."""
    exif = Image.Exif()
    exif[0xA431] = 'SERIAL-12345'
    exif.get_ifd(GPS_IFD)[2] = (48.0, 51.0, 24.0)
    return encoded(Image.new('RGB', (32, 24), colour), 'JPEG', exif=exif)


def clean_picture(colour=(10, 120, 200)):
    return encoded(Image.new('RGB', (32, 24), colour), 'JPEG')


def archive_of(files, **options):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', **options) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


@pytest.fixture
def folder(tmp_path):
    directory = tmp_path / 'images'
    directory.mkdir()
    return directory


def restore_of(archive, folder):
    return backup_files.FileRestore({str(folder): [(info, info.filename) for info in archive.infolist()]})


def restore(archive, folder):
    with restore_of(archive, folder) as files:
        files.unpack(archive)
        files.publish()
        files.remove_others()
    return files


def test_the_files_of_the_backup_replace_the_others(folder):
    (folder / 'old.jpg').write_bytes(b'old')
    files = restore(archive_of({'new.jpg': clean_picture(), 'notes.pdf': b'%PDF'}), folder)

    assert sorted(os.listdir(folder)) == ['new.jpg', 'notes.pdf']
    assert (folder / 'notes.pdf').read_bytes() == b'%PDF'
    assert files.restored == 2


def test_two_names_for_one_file_do_not_stop_the_restore(folder):
    """Names are made safe on the way, which can turn two of them into the same: the last one stays."""
    archive = archive_of({'notes 1.pdf': b'%PDF first', 'notes_1.pdf': b'%PDF last'})
    members = [(info, 'notes_1.pdf') for info in archive.infolist()]
    with backup_files.FileRestore({str(folder): members}) as files:
        files.unpack(archive)
        files.publish()
        files.remove_others()
    assert os.listdir(folder) == ['notes_1.pdf']
    assert (folder / 'notes_1.pdf').read_bytes() == b'%PDF last'


def test_nothing_changes_in_the_folder_before_the_files_are_published(folder):
    (folder / 'old.jpg').write_bytes(b'old')
    archive = archive_of({'old.jpg': clean_picture(), 'new.jpg': clean_picture()})
    with restore_of(archive, folder) as files:
        files.unpack(archive)
        assert sorted(os.listdir(folder)) == [backup_files.WORKING_DIR, 'old.jpg']
        assert (folder / 'old.jpg').read_bytes() == b'old'
    assert os.listdir(folder) == ['old.jpg']


@pytest.mark.parametrize('extension', ['jpg', 'JPEG', 'gif'])
def test_a_restored_picture_loses_its_position(folder, extension):
    """Whatever its extension, like an upload; the pixels are the same."""
    original = picture_with_position()
    files = restore(archive_of({f'garden.{extension}': original}), folder)

    stored = (folder / f'garden.{extension}').read_bytes()
    assert b'SERIAL-12345' not in stored
    with Image.open(io.BytesIO(stored)) as cleaned, Image.open(io.BytesIO(original)) as before:
        assert not cleaned.getexif().get_ifd(GPS_IFD)
        assert cleaned.tobytes() == before.tobytes()
    assert files.not_cleaned == 0


def test_a_damaged_picture_is_kept_and_counted(folder):
    """It belongs to a member: it comes back as it was, and the administrator is told."""
    files = restore(archive_of({'torn.jpg': b'\xff\xd8\xff torn'}), folder)
    assert (folder / 'torn.jpg').read_bytes() == b'\xff\xd8\xff torn'
    assert files.not_cleaned == 1


def test_a_picture_too_large_to_be_held_in_memory_is_copied(folder, monkeypatch):
    monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 100)
    original = picture_with_position()
    files = restore(archive_of({'huge.jpg': original}), folder)
    assert (folder / 'huge.jpg').read_bytes() == original
    assert files.not_cleaned == 1


def test_a_picture_already_there_is_not_written_again(folder):
    """Restoring on the instance the backup comes from needs little room."""
    (folder / 'm31.jpg').write_bytes(clean_picture())
    (folder / 'm42.jpg').write_bytes(clean_picture((0, 0, 0)))
    written = os.stat(folder / 'm31.jpg').st_mtime_ns
    archive = archive_of({'m31.jpg': clean_picture(), 'm42.jpg': clean_picture()})
    with restore_of(archive, folder) as files:
        files.unpack(archive)
        assert os.listdir(folder / backup_files.WORKING_DIR) == ['m42.jpg']
        files.publish()
        files.remove_others()
    assert os.stat(folder / 'm31.jpg').st_mtime_ns == written
    assert (folder / 'm42.jpg').read_bytes() == clean_picture()


def test_a_damaged_archive_leaves_the_folder_as_it_was(folder):
    (folder / 'old.jpg').write_bytes(b'old')
    archive = archive_of({'one.jpg': clean_picture(), 'two.pdf': b'%PDF' * 1000})
    content = bytearray(archive.fp.getvalue())
    position = content.index(b'%PDF')
    content[position : position + 4] = b'xxxx'  # the stored content no longer matches its checksum
    archive = zipfile.ZipFile(io.BytesIO(bytes(content)))

    with pytest.raises(backup_files.FilesNotRestoredError, match='two.pdf cannot be read'):
        restore(archive, folder)
    assert os.listdir(folder) == ['old.jpg']
    assert (folder / 'old.jpg').read_bytes() == b'old'


@pytest.mark.parametrize('name', ['picture.jpg', 'notes.pdf'])
def test_a_full_disk_is_noticed_before_it_is_filled(folder, monkeypatch, name):
    (folder / 'old.jpg').write_bytes(b'old')
    usage = type('Usage', (), {'free': backup_files._FREE_SPACE_MARGIN_BYTES})
    monkeypatch.setattr(backup_files.shutil, 'disk_usage', lambda _path: usage)
    with pytest.raises(backup_files.FilesNotRestoredError, match='Not enough free disk space'):
        restore(archive_of({name: clean_picture()}), folder)
    assert os.listdir(folder) == ['old.jpg']


def test_a_failure_after_the_files_are_published_removes_the_added_ones(folder):
    """The database was not written: a file it does not know must not stay."""
    (folder / 'old.jpg').write_bytes(b'old')
    archive = archive_of({'new.jpg': clean_picture()})
    with pytest.raises(OSError, match='database'):
        with restore_of(archive, folder) as files:
            files.unpack(archive)
            files.publish()
            raise OSError('database')
    assert os.listdir(folder) == ['old.jpg']


def test_a_failure_once_the_database_is_written_keeps_the_new_files(folder):
    archive = archive_of({'new.jpg': clean_picture()})
    with pytest.raises(KeyboardInterrupt):
        with restore_of(archive, folder) as files:
            files.unpack(archive)
            files.publish()
            files.remove_others()
            raise KeyboardInterrupt
    assert os.listdir(folder) == ['new.jpg']


def test_a_picture_sent_during_the_restore_does_not_stop_it(folder):
    """It arrives between two steps: one that was there when the files were published goes, a later
    one stays."""
    (folder / 'old.jpg').write_bytes(b'old')
    archive = archive_of({'new.jpg': clean_picture()})
    with restore_of(archive, folder) as files:
        files.unpack(archive)
        (folder / 'during.jpg').write_bytes(b'during')
        files.publish()
        (folder / 'after.jpg').write_bytes(b'after')
        files.remove_others()
    assert sorted(os.listdir(folder)) == ['after.jpg', 'new.jpg']


def test_working_files_are_no_user_files(folder):
    """An upload being received and the working folder of a restore are not part of a backup."""
    for name in ('m31.jpg', 'm31.jpg.part', 'm42.png.tmp'):
        (folder / name).write_bytes(b'x')
    (folder / backup_files.WORKING_DIR).mkdir()
    (folder / backup_files.WORKING_DIR / 'half.jpg').write_bytes(b'x')
    (folder / 'nested').mkdir()
    (folder / 'nested' / 'deep.jpg').write_bytes(b'x')
    assert list(backup_files.stored_files(str(folder))) == ['m31.jpg', os.path.join('nested', 'deep.jpg')]
    assert list(backup_files.stored_files(str(folder / 'missing'))) == []


def test_what_an_interrupted_restore_left_is_removed(folder, tmp_path):
    (folder / backup_files.WORKING_DIR).mkdir()
    (folder / backup_files.WORKING_DIR / 'half.jpg').write_bytes(b'x')
    (folder / 'm31.jpg').write_bytes(b'x')
    backup_files.clear_working_dirs([str(folder), str(tmp_path / 'missing')])
    assert os.listdir(folder) == ['m31.jpg']
