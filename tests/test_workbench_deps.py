"""Runtime dependency fetches keep the previous usable copy until the new one is validated."""

import io
import zipfile
from pathlib import Path

import pytest

from retroport.workbench import deps


def _archive(entry: str | None, payload: bytes = b"new dependency") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        if entry:
            archive.writestr("repo-at-pinned-commit/" + entry.replace("\\", "/"), payload)
        else:
            archive.writestr("repo-at-pinned-commit/README.md", b"wrong archive")
    return buffer.getvalue()


def _old_copy(data_dir: Path, name: str) -> Path:
    folder = data_dir / "deps" / name
    entry = folder / Path(deps.PINNED[name]["entry"])
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"old dependency")
    (folder / ".retroport-ref").write_text("old-ref")
    return entry


def test_dependency_fetch_replaces_old_copy_only_after_staging(tmp_path):
    name = "kit"
    old_entry = _old_copy(tmp_path, name)
    archive_data = _archive(deps.PINNED[name]["entry"])

    def fake_get(_url, destination):
        Path(destination).write_bytes(archive_data)

    result = deps.fetch(str(tmp_path), name, say=lambda _m: None, get=fake_get)

    assert Path(result).read_bytes() == b"new dependency"
    assert (tmp_path / "deps" / name / ".retroport-ref").read_text() == deps.PINNED[name]["ref"]
    assert not old_entry.read_bytes() == b"old dependency"
    assert not list((tmp_path / "deps").glob(f".{name}-stage-*"))
    assert not list((tmp_path / "deps").glob(f".{name}-previous-*"))


def test_dependency_fetch_keeps_old_copy_when_archive_lacks_entry(tmp_path):
    name = "kit"
    old_entry = _old_copy(tmp_path, name)

    def fake_get(_url, destination):
        Path(destination).write_bytes(_archive(None))

    with pytest.raises(RuntimeError, match="existing copy was kept"):
        deps.fetch(str(tmp_path), name, say=lambda _m: None, get=fake_get)

    assert old_entry.read_bytes() == b"old dependency"
    assert (tmp_path / "deps" / name / ".retroport-ref").read_text() == "old-ref"
    assert not list((tmp_path / "deps").glob(f".{name}-stage-*"))


def test_dependency_fetch_restores_old_copy_if_directory_swap_fails(tmp_path, monkeypatch):
    name = "kit"
    old_entry = _old_copy(tmp_path, name)
    archive_data = _archive(deps.PINNED[name]["entry"])
    real_replace = deps.os.replace

    def fail_stage(source, destination):
        if Path(source).name == name and ".kit-stage-" in str(source):
            raise OSError("simulated directory swap failure")
        return real_replace(source, destination)

    monkeypatch.setattr(deps.os, "replace", fail_stage)

    def fake_get(_url, destination):
        Path(destination).write_bytes(archive_data)

    with pytest.raises(OSError, match="simulated directory swap failure"):
        deps.fetch(str(tmp_path), name, say=lambda _m: None, get=fake_get)

    assert old_entry.read_bytes() == b"old dependency"
    assert (tmp_path / "deps" / name / ".retroport-ref").read_text() == "old-ref"
    assert not list((tmp_path / "deps").glob(f".{name}-stage-*"))
