"""Release builder safety tests: promote only a complete, verified release."""

import runpy
from pathlib import Path


def _promote_release():
    from pathlib import Path
    script = Path(__file__).parents[1] / "packaging" / "build_release.py"
    return runpy.run_path(str(script))


def test_release_promotion_replaces_directory_and_archive_together(tmp_path):
    promote = _promote_release()["promote_release"]
    dest = tmp_path / "Retroport Workbench"
    dest.mkdir()
    (dest / "old.txt").write_text("old")
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "new.txt").write_text("new")
    archive = tmp_path / "release.zip"
    archive.write_bytes(b"old zip")
    staged_archive = tmp_path / "staged.zip"
    staged_archive.write_bytes(b"new zip")

    promote(str(staged), str(dest), str(staged_archive), str(archive))

    assert not (dest / "old.txt").exists()
    assert (dest / "new.txt").read_text() == "new"
    assert archive.read_bytes() == b"new zip"
    assert not list(tmp_path.glob(".retroport-previous-*"))


def test_release_promotion_restores_previous_release_if_archive_replace_fails(tmp_path, monkeypatch):
    namespace = _promote_release()
    promote = namespace["promote_release"]
    real_replace = namespace["os"].replace
    dest = tmp_path / "Retroport Workbench"
    dest.mkdir()
    (dest / "old.txt").write_text("old")
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "new.txt").write_text("new")
    archive = tmp_path / "release.zip"
    archive.write_bytes(b"old zip")
    staged_archive = tmp_path / "staged.zip"
    staged_archive.write_bytes(b"new zip")

    def fail_archive(source, target):
        if Path(source) == staged_archive:
            raise OSError("simulated archive replace failure")
        return real_replace(source, target)

    monkeypatch.setattr(namespace["os"], "replace", fail_archive)
    import pytest
    with pytest.raises(OSError, match="simulated archive replace failure"):
        promote(str(staged), str(dest), str(staged_archive), str(archive))

    assert (dest / "old.txt").read_text() == "old"
    assert not (dest / "new.txt").exists()
    assert archive.read_bytes() == b"old zip"
