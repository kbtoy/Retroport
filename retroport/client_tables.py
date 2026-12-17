"""Extract the 3.3.5a DBC tables used by custom creature mounts and spells.

The target client is the source of truth: ClientData resolves patch priority and
reads the effective DBFilesClient copies from MPQ archives or open patch folders.
No DB2 reader, DBD checkout, or WarcraftXL DB2 extension is required for this path.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import tempfile
from pathlib import Path

from .dbc import DBCError, RawDBC
from .mpq import ClientData


MOUNT_TABLES = {
    "CreatureDisplayInfo.dbc": 16,
    "CreatureModelData.dbc": 28,
}
SPELL_TABLES = {
    "Spell.dbc": 234,
    "SpellIcon.dbc": 2,
}


def _validate_wdbc(data: bytes, name: str, expected_fields: int | None = None) -> dict:
    """Validate a complete WDBC file without interpreting every Spell column."""
    if len(data) < 20:
        raise DBCError(f"{name}: file is too small to be a DBC")
    magic, records, fields, record_size, string_size = struct.unpack_from("<4sIIII", data)
    if magic != b"WDBC":
        raise DBCError(f"{name}: expected WDBC, found {magic!r}")
    if not fields or record_size != fields * 4:
        raise DBCError(f"{name}: expected {fields * 4} bytes per WotLK record, found {record_size}")
    expected_size = 20 + records * record_size + string_size
    if expected_size != len(data):
        raise DBCError(
            f"{name}: header describes {expected_size} bytes, but the file has {len(data)}"
        )
    if expected_fields is not None and fields != expected_fields:
        raise DBCError(
            f"{name}: expected {expected_fields} fields for WotLK 3.3.5a, found {fields}"
        )
    # RawDBC preserves all original record bytes and string offsets. Spell.dbc
    # is large and should not be expanded into Python integer lists.
    RawDBC.from_bytes(data, name)
    return {
        "records": records,
        "fields": fields,
        "record_size": record_size,
        "string_block_size": string_size,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _write_staged(path: Path, data: bytes) -> None:
    """Write and verify one staged file before any destination is replaced."""
    with open(path, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != data:
        raise DBCError(f"{path.name}: verification failed after staging")


def _commit_output_set(output: Path, staged: Path, names: list[str]) -> None:
    """Replace a related DBC/manifest set, rolling back if any replacement fails.

    The staging directory is created beside the destination, so os.replace stays
    on the same volume. Existing outputs are copied aside before the first replace.
    """
    backup = staged.parent / "backup"
    backup.mkdir()
    for name in names:
        destination = output / name
        if destination.exists():
            shutil.copy2(destination, backup / name)

    committed: list[str] = []
    try:
        for name in names:
            os.replace(staged / name, output / name)
            committed.append(name)
    except OSError as exc:
        rollback_errors = []
        for name in reversed(committed):
            destination = output / name
            previous = backup / name
            try:
                if previous.exists():
                    os.replace(previous, destination)
                else:
                    destination.unlink(missing_ok=True)
            except OSError as rollback_exc:
                rollback_errors.append(f"{name}: {rollback_exc}")
        detail = f"could not commit extracted DBC set: {exc}"
        if rollback_errors:
            detail += "; rollback also failed for " + ", ".join(rollback_errors)
        raise DBCError(detail) from exc


def extract_client_tables(
    client_dir: str,
    out_dir: str,
    *,
    include_spells: bool = True,
    only_spells: bool = False,
) -> dict:
    """Extract effective mount and spell DBCs from a WotLK 3.3.5a client.

    Existing client files are never modified. All requested archives are read
    and validated before output is written. Output files are staged and committed
    as a set; if a replacement fails, the previous output set is restored.
    """
    client = Path(client_dir).expanduser().resolve()
    output = Path(out_dir).expanduser().resolve()
    if not client.is_dir():
        raise DBCError(f"client folder does not exist: {client}")
    try:
        inside_client = os.path.commonpath((str(client), str(output))) == str(client)
    except ValueError:
        # Different Windows drives cannot overlap.
        inside_client = False
    if inside_client or client == output:
        raise DBCError("output folder must be outside the WoW client folder")

    expected = {}
    if not only_spells:
        expected.update(MOUNT_TABLES)
    if include_spells or only_spells:
        expected.update(SPELL_TABLES)
    if not expected:
        raise DBCError("no DBC tables selected")

    client_data = ClientData(str(client))
    try:
        pending = {}
        for name, field_count in expected.items():
            archive_path = "DBFilesClient\\" + name
            found = client_data.find(archive_path)
            if found is None:
                raise DBCError(
                    f"{archive_path} was not found in the client's MPQ archives or patch folders"
                )
            source, data = found
            info = _validate_wdbc(data, name, field_count)
            pending[name] = (data, source, info)
    finally:
        client_data.close()

    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "Retroport client DBC extraction",
        "client": str(client),
        "tables": {},
    }
    for name, (data, source, info) in pending.items():
        manifest["tables"][name] = {
            "path": str(output / name),
            "source_archive": source,
            **info,
        }

    stage_root = Path(tempfile.mkdtemp(prefix=".retroport-dbc-", dir=str(output.parent)))
    staged = stage_root / "payload"
    staged.mkdir()
    names = list(pending) + ["client-dbc-manifest.json"]
    try:
        for name, (data, _source, _info) in pending.items():
            _write_staged(staged / name, data)
        manifest_data = json.dumps(manifest, indent=2).encode("utf-8")
        _write_staged(staged / "client-dbc-manifest.json", manifest_data)
        _commit_output_set(output, staged, names)
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

    return {
        "output_dir": str(output),
        "manifest": str(output / "client-dbc-manifest.json"),
        "files": [str(output / name) for name in pending],
        "tables": manifest["tables"],
    }
