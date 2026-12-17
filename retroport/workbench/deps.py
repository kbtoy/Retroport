"""The programs the Backport page runs, fetched from their own homes on first use - never bundled.

* the retail backport kit (github.com/Kirazul/wow-retail-backport) carries no license, so it can't
  be passed on with the workbench: each user's workbench downloads it from its author's GitHub;
* Equip Plus (github.com/TheDaveCalaz/wxl-equip-plus, GPL-3) is its author's project: its tools are
  run as programs, fetched the same way.

Each comes at the commit this workbench was made and checked with (``PINNED``), as GitHub's
archive of it, unpacked under ``<data>/deps/<name>/``. The Settings page can point at another
copy instead (the Backport Helper's, a newer clone).
"""

from __future__ import annotations

import io
import os
import shutil
import threading
import tempfile
import zipfile

from . import wago

PINNED = {
    "kit": {"repo": "Kirazul/wow-retail-backport", "ref": "d086009108fec9cc07eab6a80a49f4b8ea8beb20",
            "entry": os.path.join("wow-retail-backport", "scripts", "bp.py"), "label": "the retail backport kit"},
    # 1.3.0+: its converter writes the live-physics table (WXLEquipPlusPhysics.phy2) from the kit's data
    "equip-plus": {"repo": "TheDaveCalaz/wxl-equip-plus", "ref": "ac7440c0db407b1dceb3573aa211cb6de68ee7c6",
                   "entry": os.path.join("tools", "backport_to_equipplus.py"), "label": "Equip Plus"},
}
_lock = threading.Lock()


def folder(data_dir: str, name: str) -> str:
    return os.path.join(data_dir, "deps", name)


def entry(data_dir: str, name: str) -> str:
    """Where the fetched copy's entry file is (bp.py; Equip Plus's tools/backport_to_equipplus.py)."""
    return os.path.join(folder(data_dir, name), PINNED[name]["entry"])


def have(data_dir: str, name: str) -> bool:
    """The copy is here, at the pinned commit (a pin that moves on fetches it again)."""
    try:
        with open(os.path.join(folder(data_dir, name), ".retroport-ref"), encoding="utf-8") as fh:
            ref = fh.read().strip()
    except OSError:
        return False
    return ref == PINNED[name]["ref"] and os.path.isfile(entry(data_dir, name))


def fetch(data_dir: str, name: str, say=print, get=wago.http_get) -> str:
    """Download and unpack ``name`` at its pinned commit (once); its entry file's path."""
    p = PINNED[name]
    with _lock:
        if have(data_dir, name):
            return entry(data_dir, name)
        url = f"https://codeload.github.com/{p['repo']}/zip/{p['ref']}"
        say(f"Getting {p['label']} from github.com/{p['repo']} ({p['ref'][:7]})")
        deps_dir = os.path.join(data_dir, "deps")
        os.makedirs(deps_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{name}-", suffix=".zip.part", dir=deps_dir)
        os.close(fd)
        part_root = tempfile.mkdtemp(prefix=f".{name}-stage-", dir=deps_dir)
        part = os.path.join(part_root, name)
        dest = folder(data_dir, name)
        backup = None
        try:
            get(url, tmp)
            with open(tmp, "rb") as archive_file:
                unpack(archive_file.read(), part)
            with open(os.path.join(part, ".retroport-ref"), "w", encoding="utf-8") as fh:
                fh.write(p["ref"])
            staged_entry = os.path.join(part, p["entry"])
            if not os.path.isfile(staged_entry):
                raise RuntimeError(f"{p['label']}: the download has no {p['entry']}; existing copy was kept")

            # Keep the previous pinned dependency until the staged archive is complete and checked.
            if os.path.exists(dest):
                backup = tempfile.mkdtemp(prefix=f".{name}-previous-", dir=deps_dir)
                os.rmdir(backup)
                os.replace(dest, backup)
            try:
                os.replace(part, dest)
            except BaseException:
                if backup and os.path.exists(backup):
                    os.replace(backup, dest)
                raise
            else:
                if backup:
                    shutil.rmtree(backup, ignore_errors=True)
            if not have(data_dir, name):
                raise RuntimeError(f"{p['label']}: installed copy failed verification")
            say(f"   {p['label']} is in {dest}")
            return entry(data_dir, name)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
            shutil.rmtree(part_root, ignore_errors=True)


def unpack(data: bytes, dest: str) -> None:
    """A GitHub archive unpacked into ``dest`` without its top folder (``repo-<sha>/``); nothing
    outside ``dest`` is written."""
    root = os.path.realpath(dest)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            parts = info.filename.replace("\\", "/").split("/")[1:]
            if not parts or not parts[-1] and len(parts) == 1:
                continue
            target = os.path.realpath(os.path.join(dest, *parts))
            if target != root and not target.startswith(root + os.sep):
                raise RuntimeError(f"the archive names a path outside its folder: {info.filename}")
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
