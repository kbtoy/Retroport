"""Extract the 3.3.5a DBC tables used by custom creature mounts and spells.

The target client is the source of truth: ClientData resolves patch priority and
reads the effective DBFilesClient copies from MPQ archives or open patch folders.
No DB2 reader, DBD checkout, or WarcraftXL DB2 extension is required for this path.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

from .dbc import DBCError, DBCFile, RawDBC
from .mpq import ClientData


MOUNT_TABLES = {
    "CreatureDisplayInfo.dbc": 16,
    "CreatureModelData.dbc": 28,
}
SPELL_TABLES = (
    "Spell.dbc",
    "SpellIcon.dbc",
)


def _validate_wdbc(data: bytes, name: str, expected_fields: int | None = None) -> dict:
    """Validate a complete WDBC file without interpreting every Spell column."""
    if len(data) < 20:
        raise DBCError(f"{name}: file is too small to be a DBC")
    magic, records, fields, record_size, string_size = struct.unpack_from("<4sIIII", data)
    if magic != b"WDBC":
        raise DBCError(f"{name}: expected WDBC, found {magic!r}")
    if not fields or not record_size or record_size % fields:
        raise DBCError(f"{name}: invalid field count / record size ({fields}, {record_size})")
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


def extract_client_tables(
    client_dir: str,
    out_dir: str,
    *,
    include_spells: bool = True,
    only_spells: bool = False,
) -> dict:
    """Extract effective mount and spell DBCs from a WotLK 3.3.5a client.

    Existing client files are never modified. All requested archives are read
    and validated before any output is written, avoiding a half-extracted set.
    """
    client = Path(client_dir).expanduser().resolve()
    output = Path(out_dir).expanduser().resolve()
    if not client.is_dir():
        raise DBCError(f"client folder does not exist: {client}")
    try:
        if os.path.commonpath((str(client), str(output))) == str(client):
            raise DBCError("output folder must be outside the WoW client folder")
    except ValueError:
        # Different Windows drives cannot overlap.
        pass
    if client == output:
        raise DBCError("output folder must differ from the WoW client folder")

    expected = {}
    if not only_spells:
        expected.update(MOUNT_TABLES)
    if include_spells or only_spells:
        expected.update({name: None for name in SPELL_TABLES})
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
    written = []
    for name, (data, source, info) in pending.items():
        destination = output / name
        temporary = destination.with_name(destination.name + ".part")
        try:
            with open(temporary, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if temporary.read_bytes() != data:
                raise DBCError(f"{name}: verification failed after writing")
            os.replace(temporary, destination)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        manifest["tables"][name] = {
            "path": str(destination),
            "source_archive": source,
            **info,
        }
        written.append(str(destination))

    manifest_path = output / "client-dbc-manifest.json"
    manifest_tmp = manifest_path.with_name(manifest_path.name + ".part")
    try:
        manifest_tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        os.replace(manifest_tmp, manifest_path)
    finally:
        try:
            manifest_tmp.unlink()
        except FileNotFoundError:
            pass

    return {
        "output_dir": str(output),
        "manifest": str(manifest_path),
        "files": written,
        "tables": manifest["tables"],
    }
