"""MPQ updates preserve the original archive until the staged copy is verified."""

from pathlib import Path

import pytest

from retroport import mpq


def _read(path: Path, name: str) -> bytes | None:
    archive = mpq.MPQ(str(path))
    try:
        return archive.read(name)
    finally:
        archive.close()


def test_add_files_keeps_existing_entries_and_replaces_requested_names(tmp_path):
    path = tmp_path / "patch.mpq"
    mpq.write_archive(str(path), {"DBFilesClient\\A.dbc": b"old table", "old.txt": b"keep me"})

    mpq.add_files(str(path), {"DBFilesClient\\A.dbc": b"new table", "new.txt": b"added"})

    assert _read(path, "DBFilesClient\\A.dbc") == b"new table"
    assert _read(path, "old.txt") == b"keep me"
    assert _read(path, "new.txt") == b"added"


def test_add_files_keeps_original_if_final_replace_fails(tmp_path, monkeypatch):
    path = tmp_path / "patch.mpq"
    mpq.write_archive(str(path), {"old.txt": b"original"})
    before = path.read_bytes()
    real_replace = mpq.os.replace

    def fail_final_replace(source, destination):
        if Path(destination) == path and Path(source).name.startswith(".mpq-update-"):
            raise OSError("simulated archive swap failure")
        return real_replace(source, destination)

    monkeypatch.setattr(mpq.os, "replace", fail_final_replace)
    with pytest.raises(OSError, match="simulated archive swap failure"):
        mpq.add_files(str(path), {"new.txt": b"new data"})

    assert path.read_bytes() == before
    assert _read(path, "old.txt") == b"original"
    assert _read(path, "new.txt") is None
    assert not list(tmp_path.glob(".mpq-update-*.part"))


def test_add_files_rejects_non_file_targets(tmp_path):
    folder = tmp_path / "patch.MPQ"
    folder.mkdir()
    with pytest.raises(mpq.MPQError, match="regular MPQ file"):
        mpq.add_files(str(folder), {"new.txt": b"data"})
