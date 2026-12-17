"""End-to-end backport of one modern creature/mount model to WotLK 3.3.5a.

The source client is read-only. The build converts the M2 and its companion
SKIN/animation files, extracts the effective 3.3.5a creature DBCs, registers
the new model/display rows, and emits a ready-to-review package plus SQL.

Textures are deliberately not converted, baked, or copied: users prepare
texture assets separately with TXIS and can fill the DBC texture variations
with bare names when registering.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from .client_tables import extract_client_tables
from .dbc import ingame_model_path, register_creature_model
from .formats.md20 import read_bounds, read_texture_slots
from .formats.verify import m2_data_block
from .pipeline import Pipeline, PipelineConfig


class MountBuildError(ValueError):
    """A mount package could not be built safely or completely."""


def _inside(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath((str(path), str(root))) == str(root)
    except ValueError:
        return False


def _copy_verified(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    if destination.read_bytes() != source.read_bytes():
        raise MountBuildError(f"copy verification failed: {source.name}")


def build_mount(
    *,
    client_dir: str,
    model_path: str,
    out_dir: str,
    ingame_path: str,
    scale: float = 1.0,
    display_floor: int | None = None,
    modeldata_floor: int | None = None,
    texture_variations: tuple[str, str, str] = ("", "", ""),
    geoset_data: int = 0,
    creature_entries: str = "",
    search_term: str = "",
    listfile_path: str | None = None,
    dbd_dir: str | None = None,
    template_spell_id: int | None = None,
    mount_creature_entry: int | None = None,
    spell_name: str = "",
    spell_icon: str = "",
    spell_description: str = "",
    spell_id: int | None = None,
    mount_item_entry: int | None = None,
    item_spell_slot: int = 1,
    on_log=None,
) -> dict:
    """Build a complete mount-model package without modifying source files.

    Output must be a new directory. The package contains:
      client/patch-9.MPQ/Creature/...       converted M2 + SKIN/ANIM companions
      client/patch-9.MPQ/DBFilesClient/    client DBCs
      server/dbc/                          same DBCs for the server
      sql/mount.sql                        creature_model_info + optional repoint SQL
      TXIS_TEXTURES.txt                    texture-slot inventory and manual TXIS note
      INSTALL.txt                          installation instructions
      mount-manifest.json                  IDs, source hashes, and output inventory
    """
    log = on_log or (lambda _message: None)
    client = Path(client_dir).expanduser().resolve()
    model = Path(model_path).expanduser().resolve()
    output = Path(out_dir).expanduser().resolve()
    if not client.is_dir() or not (client / "Data").is_dir():
        raise MountBuildError("client_dir must be a 3.3.5a client folder containing Data/")
    if not model.is_file() or model.suffix.lower() != ".m2":
        raise MountBuildError("model_path must be an existing .m2 file")
    if output.exists():
        if not output.is_dir() or any(output.iterdir()):
            raise MountBuildError("output folder must not exist or must be empty; existing files are never overwritten")
    if (_inside(output, client) or _inside(client, output) or
            _inside(output, model.parent) or _inside(model.parent, output)):
        raise MountBuildError("output folder must be outside both the WoW client and source model folder")
    output.parent.mkdir(parents=True, exist_ok=True)
    if not 0.01 <= float(scale) <= 100.0:
        raise MountBuildError("scale must be between 0.01 and 100")
    if template_spell_id is not None:
        if not dbd_dir or not os.path.isdir(dbd_dir):
            raise MountBuildError("creating a mount spell requires the WoWDBDefs definitions folder (not DB2)")
        if not mount_creature_entry or mount_creature_entry <= 0:
            raise MountBuildError("creating a mount spell requires the creature_template entry ID")
        if not spell_name.strip() or not spell_icon.strip():
            raise MountBuildError("creating a mount spell requires both spell name and bare icon texture name")
    elif any((mount_creature_entry, spell_name.strip(), spell_icon.strip(), spell_description.strip(), spell_id, mount_item_entry)):
        raise MountBuildError("spell fields require a template mount spell ID")
    if mount_item_entry is not None:
        if template_spell_id is None:
            raise MountBuildError("linking a mount item requires creating a mount spell in this build")
        if not 1 <= int(mount_item_entry) <= 0xFFFFFF:
            raise MountBuildError("mount item entry must be between 1 and 16777215")
        if not 1 <= int(item_spell_slot) <= 5:
            raise MountBuildError("item spell slot must be between 1 and 5")
    game_path = ingame_model_path(ingame_path)
    if Path(game_path.replace(chr(92), "/")).name.casefold() != model.name.casefold():
        raise MountBuildError("the in-game model path must end with the selected M2 filename")

    parent = output.parent
    stage = Path(tempfile.mkdtemp(prefix=".retroport-mount-", dir=str(parent)))
    try:
        work = stage / "_work"
        converted = work / "converted"
        extracted = work / "source-dbc"
        work.mkdir(parents=True, exist_ok=True)
        log("Extracting the effective 3.3.5a creature DBCs from the client...")
        extraction = extract_client_tables(str(client), str(extracted), include_spells=template_spell_id is not None)
        log("Converting the M2 and its companion SKIN/animation files...")
        cfg = PipelineConfig(
            model=str(model),
            out_dir=str(converted),
            source=str(model.parent),
            tools={"listfile": listfile_path} if listfile_path else {},
            do_reinline=True,
            do_convert=True,
            do_fixup=True,
            do_check=True,
            do_polyreduce=False,
            do_txid_remove=False,
            do_texbake=False,
            engine="wotlkconv",
        )
        result = Pipeline(cfg, on_log=log).run()
        if not result.ok or not result.output_m2 or not os.path.isfile(result.output_m2):
            details = "; ".join(f"{s.name}: {s.detail}" for s in result.stages if not s.ok)
            raise MountBuildError("model conversion/compatibility checks failed" + (f": {details}" if details else ""))
        converted_m2 = Path(result.output_m2)
        if converted_m2.read_bytes()[:4] != b"MD20":
            raise MountBuildError("converted output is not a WotLK MD20 model")
        block = m2_data_block(converted_m2.read_bytes())
        bounds = read_bounds(block)
        slots = read_texture_slots(block)

        if mount_creature_entry is not None:
            selected_entries = [entry.strip() for entry in creature_entries.split(",") if entry.strip()]
            if str(int(mount_creature_entry)) not in selected_entries:
                selected_entries.append(str(int(mount_creature_entry)))
            creature_entries = ",".join(selected_entries)
        log("Registering CreatureModelData and CreatureDisplayInfo...")
        server_dbc = stage / "server" / "dbc"
        registration = register_creature_model(
            str(extracted), str(server_dbc), game_path, float(scale),
            display_floor=display_floor,
            modeldata_floor=modeldata_floor,
            texture_variations=texture_variations,
            geoset_data=geoset_data,
            bounds=bounds,
            creature_entries=creature_entries,
            search_term=search_term,
        )
        spell_result = None
        if template_spell_id is not None:
            log("Creating the rideable mount spell from the selected 3.3.5a template...")
            from .spelldbc import register_spell
            spell_result = register_spell(
                str(extracted), str(server_dbc), str(dbd_dir),
                template_spell_id=int(template_spell_id),
                name=spell_name,
                icon=spell_icon,
                spell_id=spell_id,
                description=spell_description,
                creature_entry=int(mount_creature_entry),
            )
            if mount_item_entry is not None and int(spell_result["spell_id"]) > 0x7FFFFF:
                raise MountBuildError("this spell ID exceeds AzerothCore's signed MEDIUMINT item_template spell field; choose a lower --spell-id or omit --item-entry")
        client_patch = stage / "client" / "patch-9.MPQ"
        creature_root = client_patch / Path(game_path.replace(chr(92), "/")).parent
        creature_root.mkdir(parents=True, exist_ok=True)
        outputs = []
        for source in sorted(converted.iterdir()):
            if source.is_file() and source.suffix.lower() in (".m2", ".skin", ".anim"):
                dest = creature_root / source.name
                _copy_verified(source, dest)
                outputs.append(str(dest.relative_to(stage)).replace(chr(92), "/"))
        if not any(Path(p).suffix.lower() == ".m2" for p in outputs):
            raise MountBuildError("converted M2 was not included in the package")
        client_dbc = client_patch / "DBFilesClient"
        client_dbc.mkdir(parents=True, exist_ok=True)
        dbc_names = ["CreatureModelData.dbc", "CreatureDisplayInfo.dbc"]
        if spell_result:
            dbc_names.extend(["Spell.dbc", "SpellIcon.dbc"])
        for name in dbc_names:
            _copy_verified(server_dbc / name, client_dbc / name)

        sql_dir = stage / "sql"
        sql_dir.mkdir()
        sql_text = registration.sql.rstrip()
        if spell_result and mount_item_entry is not None:
            slot = int(item_spell_slot)
            sql_text += (
                "\n\n-- Link the new mount spell to an existing item (ON_USE = 0). "
                "This only fills the selected slot when it is currently empty.\n"
                f"UPDATE `item_template` SET `spellid_{slot}` = {spell_result['spell_id']}, "
                f"`spelltrigger_{slot}` = 0 WHERE `entry` = {int(mount_item_entry)} "
                f"AND `spellid_{slot}` = 0;\n"
                f"SELECT `entry`, `spellid_{slot}`, `spelltrigger_{slot}` "
                f"FROM `item_template` WHERE `entry` = {int(mount_item_entry)};"
            )
        (sql_dir / "mount.sql").write_text(sql_text + "\n", encoding="utf-8")
        texture_lines = [
            "Retroport - texture slots for TXIS",
            "=================================",
            "No BLP files were converted, baked, renamed, or copied by this build.",
            "Prepare the required textures yourself with TXIS, then put them in the client patch.",
            "If CreatureDisplayInfo texture variations are needed, use bare texture names in the DBC registration.",
            "",
        ]
        texture_lines.extend(
            f"slot {slot.index}: type={slot.type} flags=0x{slot.flags:08X} name={slot.name or '(empty / FileDataID-backed)'}"
            for slot in slots
        )
        (stage / "TXIS_TEXTURES.txt").write_text("\n".join(texture_lines) + "\n", encoding="utf-8")
        install = [
            "RETROPORT - CUSTOM CREATURE MOUNT",
            "=================================",
            "",
            "1. Close the game and back up your client and server DBC folder.",
            "2. Copy the contents of client/patch-9.MPQ/ into your client patch.",
            "   If your client supports loose folder patches, use this folder directly; otherwise,",
            "   pack that folder's contents into a patch archive with your MPQ tool.",
            "3. Copy server/dbc/CreatureModelData.dbc and CreatureDisplayInfo.dbc into the server's dbc folder.",
            "4. Review sql/mount.sql and execute it against the AzerothCore world database.",
            "5. Prepare any required BLP textures separately with TXIS; see TXIS_TEXTURES.txt.",
            "",
            f"Creature DisplayID: {registration.display_id}",
            f"Creature ModelData ID: {registration.model_id}",
            f"Model path: {registration.model_name}",
            "",
            "The original client, source M2, and source DBC files were not modified.",
        ]
        if spell_result:
            install.extend([
                f"Mount spell ID: {spell_result['spell_id']} (creature entry {mount_creature_entry})",
                "Copy Spell.dbc and SpellIcon.dbc to the server DBC folder.",
                f"Place the icon texture at Interface/Icons/{spell_result['icon']}.blp in the client patch.",
            ])
        if mount_item_entry is not None:
            install.extend([
                f"Mount item entry: {int(mount_item_entry)} (spell slot {int(item_spell_slot)}; only filled if empty).",
                "Review the item_template UPDATE in sql/mount.sql before applying it.",
            ])
        (stage / "INSTALL.txt").write_text("\n".join(install) + "\n", encoding="utf-8")
        spell_manifest = None
        if spell_result:
            spell_manifest = dict(spell_result)
            spell_manifest["spell_dbc"] = "server/dbc/Spell.dbc"
            spell_manifest["spell_icon_dbc"] = "server/dbc/SpellIcon.dbc"
        manifest = {
            "format": "Retroport mount package",
            "source_model": str(model),
            "source_model_size": model.stat().st_size,
            "source_model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
            "client": str(client),
            "model_path": registration.model_name,
            "display_id": registration.display_id,
            "modeldata_id": registration.model_id,
            "spell": spell_manifest,
            "scale": float(scale),
            "texture_slots": [slot.__dict__ for slot in slots],
            "extracted_dbc": {name: {k: v for k, v in info.items() if k != "path"} for name, info in extraction["tables"].items()},
            "texture_policy": "manual TXIS; no BLP conversion/copy",
            "mount_spell": spell_manifest,
            "mount_item_entry": mount_item_entry,
            "item_spell_slot": item_spell_slot if mount_item_entry is not None else None,
            "stages": [{"name": s.name, "ok": s.ok, "detail": s.detail, "skipped": s.skipped}
                       for s in result.stages],
        }
        (stage / "mount-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        shutil.rmtree(work, ignore_errors=True)
        if output.exists():
            if any(output.iterdir()):
                raise MountBuildError("output folder became non-empty during build; refusing to replace it")
            output.rmdir()
        os.replace(stage, output)
        log(f"Mount package ready: DisplayID {registration.display_id}, ModelData {registration.model_id}")
        spell_public = dict(spell_result) if spell_result else None
        if spell_public:
            spell_public["spell_dbc"] = str(output / "server" / "dbc" / "Spell.dbc")
            spell_public["spell_icon_dbc"] = str(output / "server" / "dbc" / "SpellIcon.dbc")
        return {
            "output_dir": str(output),
            "display_id": registration.display_id,
            "modeldata_id": registration.model_id,
            "spell": spell_public,
            "mount_item_entry": mount_item_entry,
            "item_spell_slot": item_spell_slot if mount_item_entry is not None else None,
            "model_path": registration.model_name,
            "sql_path": str(output / "sql" / "mount.sql"),
            "sql": sql_text,
            "install_path": str(output / "INSTALL.txt"),
            "texture_report": str(output / "TXIS_TEXTURES.txt"),
            "files": outputs,
            "stages": manifest["stages"],
        }
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
