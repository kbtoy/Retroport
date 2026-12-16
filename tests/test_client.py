from __future__ import annotations

import struct

from retroport.client import PE_I386, detect_client, pe_machine


def _write_pe(path, machine=PE_I386):
    data = bytearray(0x100)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x40)
    data[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<H", data, 0x44, machine)
    path.write_bytes(data)


def _make_client(root, with_wowxl=True):
    (root / "Data").mkdir(parents=True)
    (root / "Data" / "common.MPQ").write_bytes(b"mpq")
    (root / "Data" / "patch.MPQ").write_bytes(b"mpq")
    _write_pe(root / "Wow.exe")
    if with_wowxl:
        _write_pe(root / "WowXL.dll")


def test_rejects_original_client_without_warcraftxl(tmp_path):
    _make_client(tmp_path, with_wowxl=False)

    result = detect_client(tmp_path)

    assert not result.valid
    assert any("WowXL.dll" in error for error in result.errors)


def test_accepts_wow_lk_with_external_wowxl_and_extensions(tmp_path):
    _make_client(tmp_path)
    extension = tmp_path / "extensions" / "wxl-db2"
    extension.mkdir(parents=True)
    _write_pe(extension / "wxl-db2.dll")

    result = detect_client(tmp_path)

    assert result.valid
    assert result.executable.endswith("Wow.exe")
    assert result.wowxl_dll.endswith("WowXL.dll")
    assert [item.name for item in result.extensions] == ["wxl-db2"]
    assert result.extensions[0].valid_pe


def test_rejects_64_bit_executable(tmp_path):
    _make_client(tmp_path)
    _write_pe(tmp_path / "Wow.exe", machine=0x8664)

    result = detect_client(tmp_path)

    assert not result.valid
    assert any("32 bits" in error for error in result.errors)


def test_pe_machine_rejects_non_pe_file(tmp_path):
    path = tmp_path / "not-a-pe.dll"
    path.write_bytes(b"not a PE file")
    assert pe_machine(path) is None
