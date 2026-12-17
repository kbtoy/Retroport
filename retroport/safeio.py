"""Safe file writing: write, verify, then replace - never leave a half-bad file.

Adapted from Conjure's safety rules (MIT, TheDaveCalaz): every edit is re-read
and verified before it counts as done, and inputs are never overwritten. The
write here is atomic - data goes to a temp file beside the target, the verifier
runs on that temp file, and only a passing file replaces the target. A failed
verification leaves the previous file exactly as it was.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import Callable


def write_verified(path: str, data: bytes, verify: Callable[[str], None] | None = None) -> str:
    """Atomically write ``data`` to ``path`` after ``verify(temp_path)`` passes.

    ``verify`` raises to reject the write; the temp file is removed and the
    exception propagates, leaving ``path`` untouched."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".~rp_", suffix=os.path.splitext(path)[1], dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if verify is not None:
            verify(tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return path



def write_verified_set(
    files: dict[str, bytes],
    verifiers: dict[str, Callable[[str], None]] | None = None,
) -> list[str]:
    """Stage, verify, and replace a related set of files with rollback on failure.

    All destinations must share one directory so staging, backups, and replacements
    stay on the same volume. Existing destinations are copied before the first
    replacement. If any replacement fails, already-replaced files are restored (or
    removed when they did not previously exist).
    """
    if not files:
        return []
    destinations = list(files)
    absolute = [os.path.abspath(path) for path in destinations]
    normalized = [os.path.normcase(path) for path in absolute]
    if len(set(normalized)) != len(normalized):
        raise ValueError("output set contains duplicate destination paths")
    folder = os.path.dirname(absolute[0])
    if any(os.path.dirname(path) != folder for path in absolute[1:]):
        raise ValueError("all files in an output set must share one destination folder")
    os.makedirs(folder, exist_ok=True)

    root = tempfile.mkdtemp(prefix=".~rp_set_", dir=folder)
    payload = os.path.join(root, "payload")
    backup = os.path.join(root, "backup")
    os.makedirs(payload)
    os.makedirs(backup)
    staged: list[str] = []
    backed_up: list[bool] = []
    try:
        for index, (destination, data) in enumerate(zip(absolute, files.values())):
            if os.path.lexists(destination) and (os.path.islink(destination) or not os.path.isfile(destination)):
                raise ValueError(f"output destination is not a regular file: {destinations[index]}")
            stage_path = os.path.join(payload, str(index))
            with open(stage_path, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            verify = (verifiers or {}).get(destinations[index])
            if verify is not None:
                verify(stage_path)
            staged.append(stage_path)

            previous = os.path.join(backup, str(index))
            exists = os.path.isfile(destination)
            backed_up.append(exists)
            if exists:
                shutil.copy2(destination, previous)

        committed: list[int] = []
        try:
            for index, destination in enumerate(absolute):
                os.replace(staged[index], destination)
                committed.append(index)
        except OSError as exc:
            rollback_errors: list[str] = []
            for index in reversed(committed):
                destination = absolute[index]
                previous = os.path.join(backup, str(index))
                try:
                    if backed_up[index]:
                        os.replace(previous, destination)
                    elif os.path.exists(destination):
                        os.remove(destination)
                except OSError as rollback_exc:
                    rollback_errors.append(f"{destinations[index]}: {rollback_exc}")
            detail = f"could not commit output file set: {exc}"
            if rollback_errors:
                detail += "; rollback also failed for " + ", ".join(rollback_errors)
            raise OSError(detail) from exc
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return destinations

def backup_files(paths: list[str], backup_dir: str) -> list[str]:
    """Copy each existing file in ``paths`` into ``backup_dir`` (overwriting an
    older backup of the same name). Returns the backup paths written."""
    os.makedirs(backup_dir, exist_ok=True)
    out: list[str] = []
    for p in paths:
        if os.path.isfile(p):
            dst = os.path.join(backup_dir, os.path.basename(p))
            shutil.copy2(p, dst)
            out.append(dst)
    return out


def same_dir(a: str, b: str) -> bool:
    """True if two directory paths refer to the same folder."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
