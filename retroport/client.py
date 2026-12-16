"""Strict detector for the supported client: original WoW 3.3.5a + WarcraftXL.

This deliberately does not identify arbitrary WoW installations. It verifies the
32-bit Wow.exe, the expected WotLK data layout, the external WowXL loader DLL,
and any optional extensions stored as extensions/<folder>/<folder>.dll.
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from pathlib import Path

PE_I386 = 0x014C
WOW_EXE = "Wow.exe"
WXL_DLL = "WowXL.dll"


@dataclass(frozen=True)
class Extension:
    name: str
    path: str
    valid_pe: bool


@dataclass
class ClientDetection:
    valid: bool
    root: str
    executable: str = ""
    wowxl_dll: str = ""
    extensions: list[Extension] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if not self.valid:
            return "Cliente no válido: " + "; ".join(self.errors)
        return f"WoW LK 3.3.5a + WarcraftXL detectado ({len(self.extensions)} extensiones)"


def pe_machine(path: str | os.PathLike[str]) -> int | None:
    """Return the PE Machine field, or None for a malformed/non-PE file."""
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"MZ":
                return None
            fh.seek(0x3C)
            raw = fh.read(4)
            if len(raw) != 4:
                return None
            pe_offset = struct.unpack("<I", raw)[0]
            if pe_offset < 0x40:
                return None
            fh.seek(pe_offset)
            if fh.read(4) != b"PE\0\0":
                return None
            raw = fh.read(2)
            return struct.unpack("<H", raw)[0] if len(raw) == 2 else None
    except (OSError, ValueError, OverflowError):
        return None


def _find_case_insensitive(folder: Path, filename: str) -> Path | None:
    try:
        wanted = filename.casefold()
        return next((p for p in folder.iterdir() if p.is_file() and p.name.casefold() == wanted), None)
    except OSError:
        return None


def _scan_extensions(root: Path) -> tuple[list[Extension], list[str]]:
    found: list[Extension] = []
    warnings: list[str] = []
    ext_root = root / "extensions"
    if not ext_root.is_dir():
        return found, warnings

    try:
        children = sorted((p for p in ext_root.iterdir() if p.is_dir()), key=lambda p: p.name.casefold())
    except OSError as exc:
        return found, [f"No se pudo leer extensions: {exc}"]

    for directory in children:
        dll = _find_case_insensitive(directory, directory.name + ".dll")
        if dll is None:
            warnings.append(f"{directory.name}: falta {directory.name}.dll en su propia carpeta")
            continue
        machine = pe_machine(dll)
        valid = machine == PE_I386
        found.append(Extension(directory.name, str(dll), valid))
        if not valid:
            warnings.append(f"{directory.name}: DLL no válida o no es PE de 32 bits")
    return found, warnings


def detect_client(folder: str | os.PathLike[str]) -> ClientDetection:
    """Accept only a 32-bit WotLK-style Wow.exe with the external WarcraftXL DLL."""
    root = Path(folder).expanduser().resolve()
    result = ClientDetection(valid=False, root=str(root))
    if not root.is_dir():
        result.errors.append("La carpeta seleccionada no existe")
        return result

    exe = _find_case_insensitive(root, WOW_EXE)
    if exe is None:
        result.errors.append("No se encontró Wow.exe en la carpeta raíz")
        return result
    result.executable = str(exe)

    machine = pe_machine(exe)
    if machine != PE_I386:
        result.errors.append("Wow.exe no es un ejecutable PE x86 de 32 bits")
    if not (root / "Data").is_dir():
        result.errors.append("Falta la carpeta Data")
    else:
        # The WotLK MPQ layout is a useful structural check, not a filename-only guess.
        if not any((root / "Data" / n).is_file() for n in ("common.MPQ", "common.mpq")):
            result.errors.append("No se encontró Data/common.MPQ")
        if not any((root / "Data" / n).is_file() for n in ("patch.MPQ", "patch.mpq")):
            result.errors.append("No se encontró Data/patch.MPQ")

    wxl = _find_case_insensitive(root, WXL_DLL)
    if wxl is None:
        result.errors.append("No se encontró la DLL externa WowXL.dll junto a Wow.exe")
    else:
        result.wowxl_dll = str(wxl)
        if pe_machine(wxl) != PE_I386:
            result.errors.append("WowXL.dll no es una DLL PE x86 válida")

    result.extensions, result.warnings = _scan_extensions(root)
    result.valid = not result.errors
    return result
