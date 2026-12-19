from pathlib import Path

import pytest

from create_media_symlink import create_media_symlink


def test_create_media_symlink(tmp_path, monkeypatch):
    source = tmp_path / "Movies"
    source.mkdir()
    monkeypatch.chdir(tmp_path)

    link = create_media_symlink(str(source))

    assert link.is_symlink()
    assert link.resolve() == source.resolve()


def test_create_media_symlink_rejects_missing_directory(tmp_path):
    with pytest.raises(ValueError):
        create_media_symlink(str(tmp_path / "missing"))
