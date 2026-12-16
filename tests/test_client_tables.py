from __future__ import annotations

import json
import os
import struct

import pytest

from retroport import client_tables
from retroport.dbc import DBCError, DBCFile


def _dbc(fields: int, rows: int = 1) -> bytes:
    dbc = DBCFile(fields)
    for row_id in range(1, rows + 1):
        dbc.add_record([row_id] + [0] * (fields - 1))
    return dbc.to_bytes()


class _FakeClientData:
    files = {}
    closed = False

    def __init__(self, client_dir):
        self.client_dir = client_dir
        type(self).closed = False

    def find(self, path):
        name = path.rsplit("\\", 1)[-1]
        return self.files.get(name)

    def close(self):
        type(self).closed = True


@pytest.fixture
def fake_client(monkeypatch, tmp_path):
    client = tmp_path / "client"
    client.mkdir()
    out = tmp_path / "extracted"
    files = {
        "CreatureDisplayInfo.dbc": ("patch-5.MPQ", _dbc(16, 2)),
        "CreatureModelData.dbc": ("patch-5.MPQ", _dbc(28, 3)),
        "Spell.dbc": ("patch-5.MPQ", _dbc(234, 4)),
        "SpellIcon.dbc": ("patch-5.MPQ", _dbc(2, 4)),
    }
    _FakeClientData.files = files
    monkeypatch.setattr(client_tables, "ClientData", _FakeClientData)
    return client, out, files


def test_extracts_mount_and_spell_tables_and_manifest(fake_client):
    client, out, files = fake_client
    result = client_tables.extract_client_tables(str(client), str(out))
    assert {os.path.basename(p) for p in result["files"]} == set(files)
    assert _FakeClientData.closed
    for name, (_archive, data) in files.items():
        assert (out / name).read_bytes() == data
    manifest = json.loads((out / "client-dbc-manifest.json").read_text(encoding="utf-8"))
    assert manifest["tables"]["Spell.dbc"]["records"] == 4
    assert manifest["tables"]["CreatureModelData.dbc"]["fields"] == 28


def test_extract_spell_tables_only(fake_client):
    client, out, _files = fake_client
    result = client_tables.extract_client_tables(
        str(client), str(out), only_spells=True
    )
    assert {os.path.basename(p) for p in result["files"]} == {
        "Spell.dbc", "SpellIcon.dbc"
    }


def test_missing_table_fails_before_writing_anything(fake_client):
    client, out, files = fake_client
    _FakeClientData.files = dict(files)
    del _FakeClientData.files["SpellIcon.dbc"]
    with pytest.raises(DBCError, match="SpellIcon.dbc"):
        client_tables.extract_client_tables(str(client), str(out))
    assert not out.exists()


def test_rejects_wrong_mount_dbc_layout(fake_client):
    client, out, files = fake_client
    _FakeClientData.files = dict(files)
    _FakeClientData.files["CreatureDisplayInfo.dbc"] = (
        "patch-5.MPQ", _dbc(15)
    )
    with pytest.raises(DBCError, match="expected 16 fields"):
        client_tables.extract_client_tables(str(client), str(out))
    assert not out.exists()


def test_refuses_output_inside_client(fake_client):
    client, _out, _files = fake_client
    with pytest.raises(DBCError, match="outside"):
        client_tables.extract_client_tables(
            str(client), str(client / "extracted")
        )
