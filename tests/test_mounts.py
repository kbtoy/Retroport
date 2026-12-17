from pathlib import Path
from types import SimpleNamespace

import pytest

from retroport import mounts


class FakePipeline:
    def __init__(self, cfg, on_log=None):
        self.cfg = cfg

    def run(self):
        out = Path(self.cfg.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        model = out / Path(self.cfg.model).name
        model.write_bytes(b"MD20converted")
        (out / (model.stem + "00.skin")).write_bytes(b"SKIN")
        (out / (model.stem + "01.anim")).write_bytes(b"ANIM")
        return SimpleNamespace(
            ok=True,
            output_m2=str(model),
            stages=[SimpleNamespace(name="convert", ok=True, detail="converted", skipped=False)],
        )


def _setup(monkeypatch, tmp_path):
    client = tmp_path / "client"
    (client / "Data").mkdir(parents=True)
    source = tmp_path / "source"
    source.mkdir()
    model = source / "mount.m2"
    model.write_bytes(b"MD21source")
    monkeypatch.setattr(mounts, "Pipeline", FakePipeline)
    monkeypatch.setattr(mounts, "m2_data_block", lambda _data: b"block")
    monkeypatch.setattr(mounts, "read_bounds", lambda _block: ((-1, -1, 0), (1, 1, 2)))
    monkeypatch.setattr(mounts, "read_texture_slots", lambda _block: [])
    def extract(_client, out, include_spells=False):
        Path(out).mkdir(parents=True, exist_ok=True)
        return {"tables": {"CreatureModelData.dbc": {"records": 1}, "CreatureDisplayInfo.dbc": {"records": 1}}}
    monkeypatch.setattr(mounts, "extract_client_tables", extract)
    def register(_dbc, out, path, scale, **kwargs):
        folder = Path(out)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "CreatureModelData.dbc").write_bytes(b"MODELDBC")
        (folder / "CreatureDisplayInfo.dbc").write_bytes(b"DISPLAYDBC")
        return SimpleNamespace(
            display_id=90001, model_id=90002, model_name=path,
            sql="INSERT INTO creature_model_info (DisplayID) VALUES (90001);",
        )
    monkeypatch.setattr(mounts, "register_creature_model", register)
    return client, model


def test_build_mount_packages_model_skins_dbcs_and_sql_without_textures(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    output = tmp_path / "package"
    result = mounts.build_mount(
        client_dir=str(client), model_path=str(model), out_dir=str(output),
        ingame_path="Creature/Mounts/mount.m2", creature_entries="12345",
    )
    patch = output / "client" / "patch-9.MPQ"
    assert (patch / "Creature" / "Mounts" / "mount.m2").read_bytes() == b"MD20converted"
    assert (patch / "Creature" / "Mounts" / "mount00.skin").read_bytes() == b"SKIN"
    assert (patch / "Creature" / "Mounts" / "mount01.anim").read_bytes() == b"ANIM"
    assert (patch / "DBFilesClient" / "CreatureModelData.dbc").read_bytes() == b"MODELDBC"
    assert (output / "server" / "dbc" / "CreatureDisplayInfo.dbc").read_bytes() == b"DISPLAYDBC"
    assert "Creature DisplayID: 90001" in (output / "INSTALL.txt").read_text()
    assert "No BLP files were converted" in (output / "TXIS_TEXTURES.txt").read_text()
    assert not list(output.rglob("*.blp"))
    assert result["display_id"] == 90001
    assert result["modeldata_id"] == 90002


def test_build_mount_refuses_nonempty_output_and_keeps_it_untouched(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_text("keep")
    with pytest.raises(mounts.MountBuildError, match="never overwritten"):
        mounts.build_mount(
            client_dir=str(client), model_path=str(model), out_dir=str(output),
            ingame_path="Creature/Mounts/mount.m2",
        )
    assert sentinel.read_text() == "keep"


def test_build_mount_removes_staging_on_conversion_failure(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    class FailedPipeline:
        def __init__(self, cfg, on_log=None):
            self.cfg = cfg
        def run(self):
            return SimpleNamespace(ok=False, output_m2=None, stages=[
                SimpleNamespace(name="convert", ok=False, detail="bad model", skipped=False)
            ])
    monkeypatch.setattr(mounts, "Pipeline", FailedPipeline)
    output = tmp_path / "failed-package"
    with pytest.raises(mounts.MountBuildError, match="conversion/compatibility checks failed"):
        mounts.build_mount(
            client_dir=str(client), model_path=str(model), out_dir=str(output),
            ingame_path="Creature/Mounts/mount.m2",
        )
    assert not output.exists()
    assert not list(tmp_path.glob(".retroport-mount-*"))


def test_build_mount_can_package_optional_rideable_spell(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    dbd = tmp_path / "definitions"
    dbd.mkdir()
    calls = {}
    def register_spell(_dbc, out, _dbd, **kwargs):
        calls.update(kwargs)
        folder = Path(out)
        (folder / "Spell.dbc").write_bytes(b"SPELLDBC")
        (folder / "SpellIcon.dbc").write_bytes(b"SPELLICONDBC")
        return {"spell_id": 99001, "icon_id": 99002, "icon": "Ability_Mount_Custom",
                "creature_entry": kwargs["creature_entry"], "spell_dbc": str(folder / "Spell.dbc"),
                "spell_icon_dbc": str(folder / "SpellIcon.dbc")}
    monkeypatch.setattr("retroport.spelldbc.register_spell", register_spell, raising=False)
    output = tmp_path / "package-with-spell"
    result = mounts.build_mount(
        client_dir=str(client), model_path=str(model), out_dir=str(output),
        ingame_path="Creature/Mounts/mount.m2", creature_entries="555",
        dbd_dir=str(dbd), template_spell_id=12345, mount_creature_entry=555,
        spell_name="Custom Mount", spell_icon="Ability_Mount_Custom",
    )
    patch = output / "client" / "patch-9.MPQ" / "DBFilesClient"
    assert (patch / "Spell.dbc").read_bytes() == b"SPELLDBC"
    assert (patch / "SpellIcon.dbc").read_bytes() == b"SPELLICONDBC"
    assert (output / "server" / "dbc" / "Spell.dbc").read_bytes() == b"SPELLDBC"
    assert result["spell"]["spell_id"] == 99001
    assert calls["creature_entry"] == 555
    install = (output / "INSTALL.txt").read_text()
    assert "Mount spell ID: 99001" in install


def test_build_mount_refuses_output_inside_client_without_creating_anything(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    output = client / "generated" / "package"
    with pytest.raises(mounts.MountBuildError, match="outside both"):
        mounts.build_mount(
            client_dir=str(client), model_path=str(model), out_dir=str(output),
            ingame_path="Creature/Mounts/mount.m2",
        )
    assert not (client / "generated").exists()


def test_build_mount_links_existing_item_only_when_selected_spell_slot_is_empty(monkeypatch, tmp_path):
    client, model = _setup(monkeypatch, tmp_path)
    dbd = tmp_path / "definitions"
    dbd.mkdir()
    def register_spell(_dbc, out, _dbd, **kwargs):
        folder = Path(out)
        (folder / "Spell.dbc").write_bytes(b"SPELLDBC")
        (folder / "SpellIcon.dbc").write_bytes(b"SPELLICONDBC")
        return {"spell_id": 99001, "icon_id": 99002, "icon": "Ability_Mount_Custom",
                "creature_entry": kwargs["creature_entry"], "spell_dbc": str(folder / "Spell.dbc"),
                "spell_icon_dbc": str(folder / "SpellIcon.dbc")}
    monkeypatch.setattr("retroport.spelldbc.register_spell", register_spell, raising=False)
    output = tmp_path / "package-with-item"
    result = mounts.build_mount(
        client_dir=str(client), model_path=str(model), out_dir=str(output),
        ingame_path="Creature/Mounts/mount.m2", dbd_dir=str(dbd),
        template_spell_id=12345, mount_creature_entry=555,
        spell_name="Custom Mount", spell_icon="Ability_Mount_Custom",
        mount_item_entry=98765, item_spell_slot=2,
    )
    sql = Path(result["sql_path"]).read_text()
    assert "UPDATE `item_template` SET `spellid_2` = 99001" in sql
    assert "`spelltrigger_2` = 0" in sql
    assert "AND `spellid_2` = 0" in sql
    assert result["mount_item_entry"] == 98765
    assert result["item_spell_slot"] == 2
