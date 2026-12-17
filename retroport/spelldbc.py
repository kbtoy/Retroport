"""Create a WotLK mount spell by cloning a known 3.3.5a spell row.

Cloning a WotLK mount spell preserves its native effect/behavior. Only the spell
identity, localized name, optional description and icon reference are changed.
Modern DB2 rows are never copied into the WDBC file.
"""

from __future__ import annotations

import os

from .dbc import DBCError, DBCFile, _refuse_overwrite, verify_dbc
from .safeio import write_verified_set
from .dbclayout import DbcLayout


SPELL_FIELDS = 234
SPELL_ICON_FIELDS = 2


def _icon_basename(value: str) -> str:
    name = value.strip().replace("/", "\\")
    if not name or any(c in name for c in "\\\\/:"):
        raise DBCError("icon must be a bare texture name, not a path")
    if name.lower().endswith(".blp"):
        name = name[:-4]
    if not name:
        raise DBCError("icon texture name is empty")
    return name


def register_spell(
    dbc_dir: str,
    out_dir: str,
    dbd_dir: str,
    *,
    template_spell_id: int,
    name: str,
    icon: str,
    spell_id: int | None = None,
    description: str = "",
    creature_entry: int | None = None,
) -> dict:
    """Append a mount spell copied from a WotLK template spell and verify its icon link."""
    if not name.strip():
        raise DBCError("spell name cannot be empty")
    if template_spell_id <= 0:
        raise DBCError("template spell ID must be greater than zero")
    _refuse_overwrite(dbc_dir, out_dir)

    spell_layout = DbcLayout("Spell", dbd_dir)
    icon_layout = DbcLayout("SpellIcon", dbd_dir)
    spells = DBCFile.load(os.path.join(dbc_dir, "Spell.dbc"))
    icons = DBCFile.load(os.path.join(dbc_dir, "SpellIcon.dbc"))

    if spells.field_count != SPELL_FIELDS or spell_layout.field_count != spells.field_count:
        raise DBCError(
            f"Spell.dbc layout mismatch: expected {SPELL_FIELDS} fields for 3.3.5a, "
            f"file has {spells.field_count} and WoWDBDefs describes {spell_layout.field_count}"
        )
    if icons.field_count != SPELL_ICON_FIELDS or icon_layout.field_count != icons.field_count:
        raise DBCError(
            f"SpellIcon.dbc layout mismatch: expected {SPELL_ICON_FIELDS} fields, "
            f"file has {icons.field_count} and WoWDBDefs describes {icon_layout.field_count}"
        )
    if "Name_lang" not in spell_layout.columns or "SpellIconID" not in spell_layout.columns:
        raise DBCError("WoWDBDefs Spell layout is missing Name_lang or SpellIconID")
    if "TextureFilename" not in icon_layout.columns:
        raise DBCError("WoWDBDefs SpellIcon layout is missing TextureFilename")

    template = spells.find_by_id(template_spell_id)
    if template is None:
        raise DBCError(f"template spell {template_spell_id} does not exist in Spell.dbc")

    new_spell_id = spells.next_free_id() if spell_id is None else int(spell_id)
    if new_spell_id <= 0 or new_spell_id > 0xFFFFFFFF:
        raise DBCError("spell ID must be between 1 and 4294967295")
    if spells.find_by_id(new_spell_id) is not None:
        raise DBCError(f"spell ID {new_spell_id} already exists in Spell.dbc")

    icon_name = _icon_basename(icon)
    icon_id = None
    texture_at = icon_layout.at("TextureFilename")
    icon_id_at = icon_layout.at("ID")
    for row in icons.records:
        if icons.get_string(row[texture_at]).casefold() == icon_name.casefold():
            icon_id = row[icon_id_at]
            break
    if icon_id is None:
        icon_id = icons.next_free_id()
        if icon_id > 0xFFFFFFFF:
            raise DBCError("no free SpellIcon ID remains in the 32-bit ID range")
        icon_row = icon_layout.blank()
        icon_layout.set(icon_row, "ID", icon_id)
        icon_row[texture_at] = icons.add_string(icon_name)
        icons.add_record(icon_row)

    row = list(template)
    spell_layout.set(row, "ID", new_spell_id)
    spell_layout.set_text(spells, row, "Name_lang", name.strip())
    if "NameSubtext_lang" in spell_layout.columns:
        spell_layout.set_text(spells, row, "NameSubtext_lang", "")
    # Do not inherit the template mount's tooltip. A blank description must stay blank;
    # otherwise the new spell can display the original mount's text in-game.
    for column in ("Description_lang", "AuraDescription_lang"):
        if column in spell_layout.columns:
            spell_layout.set_text(spells, row, column, description.strip())
    mount_effect_index = None
    if creature_entry is not None:
        if not 0 < int(creature_entry) <= 0xFFFFFFFF:
            raise DBCError("mount creature entry must be between 1 and 4294967295")
        for column in ("Effect", "EffectAura", "EffectMiscValue"):
            if column not in spell_layout.columns:
                raise DBCError(f"WoWDBDefs Spell layout is missing {column}, required to bind a mount spell")
        for effect_index in range(3):
            if (spell_layout.get(row, "Effect", effect_index) == 6 and
                    spell_layout.get(row, "EffectAura", effect_index) == 78):
                spell_layout.set(row, "EffectMiscValue", int(creature_entry), effect_index)
                mount_effect_index = effect_index
                break
        if mount_effect_index is None:
            raise DBCError("template spell has no Apply Aura / Mounted (78) effect to bind to the creature entry")
    spell_layout.set(row, "SpellIconID", icon_id)
    if "ActiveIconID" in spell_layout.columns:
        spell_layout.set(row, "ActiveIconID", icon_id)
    spells.add_record(row)

    os.makedirs(out_dir, exist_ok=True)
    spell_path = os.path.join(out_dir, "Spell.dbc")
    icon_path = os.path.join(out_dir, "SpellIcon.dbc")
    write_verified_set(
        {spell_path: spells.to_bytes(), icon_path: icons.to_bytes()},
        {spell_path: verify_dbc, icon_path: verify_dbc},
    )

    # Verify the new spell and its icon resolve in the files that were actually written.
    written_spells = DBCFile.load(spell_path)
    written_icons = DBCFile.load(icon_path)
    written_spell = written_spells.find_by_id(new_spell_id)
    if written_spell is None or spell_layout.get(written_spell, "SpellIconID") != icon_id:
        raise DBCError("post-write verification failed: Spell.dbc row or icon reference is missing")
    written_icon = written_icons.find_by_id(icon_id)
    if written_icon is None or written_icons.get_string(written_icon[texture_at]) != icon_name:
        raise DBCError("post-write verification failed: SpellIcon.dbc texture reference is missing")

    return {
        "spell_id": new_spell_id,
        "template_spell_id": template_spell_id,
        "icon_id": icon_id,
        "icon": icon_name,
        "name": name.strip(),
        "creature_entry": creature_entry,
        "mount_effect_index": mount_effect_index,
        "spell_dbc": spell_path,
        "spell_icon_dbc": icon_path,
    }
