from __future__ import annotations

from pathlib import Path

import pytest

from retroport.dbc import DBCError, DBCFile
from retroport import spelldbc


class _FakeLayout:
    def __init__(self, table, _dbd_dir):
        self.table = table
        if table == "Spell":
            self.field_count = 234
            self.columns = {
                "ID": (0, 1), "SpellIconID": (1, 1), "ActiveIconID": (2, 1),
                "Name_lang": (3, 17), "NameSubtext_lang": (20, 17),
                "Effect": (70, 3), "EffectAura": (95, 3), "EffectMiscValue": (110, 3),
                "Description_lang": (37, 17), "AuraDescription_lang": (54, 17),
            }
        else:
            self.field_count = 2
            self.columns = {"ID": (0, 1), "TextureFilename": (1, 1)}

    def at(self, name, k=0):
        start, width = self.columns[name]
        assert 0 <= k < width
        return start + k

    def set(self, row, name, value, k=0):
        row[self.at(name, k)] = value

    def get(self, row, name, k=0):
        return row[self.at(name, k)]

    def set_text(self, dbc, row, name, value):
        start, width = self.columns[name]
        offset = dbc.add_string(value) if value else 0
        row[start:start + 16] = [offset] * 16
        if width > 16:
            row[start + 16] = 0x00FF01FE

    def blank(self):
        return [0] * self.field_count


def _input_dbcs(folder: Path):
    folder.mkdir()
    spells = DBCFile(234)
    template = [0] * 234
    template[0] = 100
    template[1] = 7
    template[2] = 7
    template[70] = 6
    template[95] = 78
    template[110] = 123456
    template[90] = 123456  # an effect value that must survive the clone
    spells.add_record(template)
    spells.save(str(folder / "Spell.dbc"))

    icons = DBCFile(2)
    icons.add_record([7, icons.add_string("OldMountIcon")])
    icons.save(str(folder / "SpellIcon.dbc"))


def test_register_spell_clones_mount_behavior_and_adds_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    result = spelldbc.register_spell(
        str(source), str(tmp_path / "out"), "unused-definitions",
        template_spell_id=100, name="Custom Dragon Mount",
        icon="Ability_Mount_Dragon.blp", description="Summons a custom dragon.",
    )

    assert result["spell_id"] == 101
    assert result["icon_id"] == 8
    out_spells = DBCFile.load(result["spell_dbc"])
    new = out_spells.find_by_id(101)
    assert new is not None and new[90] == 123456
    assert out_spells.get_string(new[3]) == "Custom Dragon Mount"
    assert new[1] == 8 and new[2] == 8

    out_icons = DBCFile.load(result["spell_icon_dbc"])
    icon = out_icons.find_by_id(8)
    assert icon is not None
    assert out_icons.get_string(icon[1]) == "Ability_Mount_Dragon"


def test_register_spell_reuses_existing_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    result = spelldbc.register_spell(
        str(source), str(tmp_path / "out"), "unused-definitions",
        template_spell_id=100, name="Another Mount", icon="OldMountIcon",
    )
    assert result["icon_id"] == 7
    assert len(DBCFile.load(result["spell_icon_dbc"]).records) == 1


def test_register_spell_rejects_missing_template_and_id_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    with pytest.raises(DBCError, match="template spell"):
        spelldbc.register_spell(
            str(source), str(tmp_path / "out1"), "unused",
            template_spell_id=999, name="Mount", icon="MountIcon",
        )
    with pytest.raises(DBCError, match="already exists"):
        spelldbc.register_spell(
            str(source), str(tmp_path / "out2"), "unused",
            template_spell_id=100, spell_id=100, name="Mount", icon="MountIcon",
        )


def test_register_spell_refuses_path_as_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    with pytest.raises(DBCError, match="bare texture"):
        spelldbc.register_spell(
            str(source), str(tmp_path / "out"), "unused",
            template_spell_id=100, name="Mount", icon="Interface\\Icons\\MountIcon",
        )



def test_register_spell_clears_template_description_when_not_supplied(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    # Seed a template description in all locale columns.
    original = DBCFile.load(str(source / "Spell.dbc"))
    row = original.find_by_id(100)
    assert row is not None
    offset = original.add_string("Original template tooltip")
    row[37:53] = [offset] * 16
    row[54:70] = [offset] * 16
    original.save(str(source / "Spell.dbc"))

    result = spelldbc.register_spell(
        str(source), str(tmp_path / "out"), "unused-definitions",
        template_spell_id=100, name="Custom Mount", icon="MountIcon",
    )
    output = DBCFile.load(result["spell_dbc"])
    created = output.find_by_id(result["spell_id"])
    assert created is not None
    assert all(value == 0 for value in created[37:53])
    assert all(value == 0 for value in created[54:70])


def test_register_spell_repoints_mounted_aura_to_creature_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    result = spelldbc.register_spell(
        str(source), str(tmp_path / "out"), "unused-definitions",
        template_spell_id=100, name="Custom Mount", icon="MountIcon",
        creature_entry=45678,
    )
    created = DBCFile.load(result["spell_dbc"]).find_by_id(result["spell_id"])
    assert created is not None
    assert created[110] == 45678
    assert result["mount_effect_index"] == 0
    assert result["creature_entry"] == 45678
    original = DBCFile.load(str(source / "Spell.dbc")).find_by_id(100)
    assert original is not None and original[110] == 123456


def test_register_spell_requires_mounted_aura_when_binding_creature(tmp_path, monkeypatch):
    monkeypatch.setattr(spelldbc, "DbcLayout", _FakeLayout)
    source = tmp_path / "dbc"
    _input_dbcs(source)
    spells = DBCFile.load(str(source / "Spell.dbc"))
    template = spells.find_by_id(100)
    assert template is not None
    template[95] = 0
    spells.save(str(source / "Spell.dbc"))
    with pytest.raises(DBCError, match="no Apply Aura / Mounted"):
        spelldbc.register_spell(
            str(source), str(tmp_path / "out"), "unused-definitions",
            template_spell_id=100, name="Custom Mount", icon="MountIcon",
            creature_entry=45678,
        )
