"""What a start keeps and reads: an install's tables searched where they lie (the same answers as wotlkconv's own),
the client's item ids and the character bodies kept on disk, and a fingerprint only a real change changes."""

import hashlib
import os
import struct
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest
from wotlkconv.casc.encoding import EncodingTable
from wotlkconv.casc.index import LocalIndex, bucket_for
from wotlkconv.errors import MalformedFileError

from retroport.workbench import casctables as CT
from retroport.workbench import server as S


# -- the encoding table ----------------------------------------------------------------
def _key(n: int) -> bytes:
    return hashlib.md5(b"%d" % n).digest()


def _encoding(pages: list[list[tuple[bytes, list[bytes], int]]], version: int = 1) -> bytes:
    """An encoding file of 1 KiB pages: (content key, its encoding keys, size) each."""
    espec = b"z\0n\0"
    index = body = b""
    for page in pages:
        raw = b"".join(bytes([len(eks)]) + size.to_bytes(5, "big") + ck + b"".join(eks) for ck, eks, size in page)
        assert len(raw) < 1024
        index += page[0][0] + bytes(16)
        body += raw.ljust(1024, b"\0")
    return b"EN" + struct.pack(">BBBHHIIBI", version, 16, 16, 1, 1, len(pages), 0, 0, len(espec)) + espec + index + body


def _pages(n=60, per=12):
    keys = sorted(_key(i) for i in range(n))
    entries = [(k, [_key(5000 + i), _key(6000 + i)][:1 + i % 2], 100 + i * 70000) for i, k in enumerate(keys)]
    return [entries[i:i + per] for i in range(0, n, per)]


def test_a_paged_encoding_answers_as_the_whole_one():
    data = _encoding(_pages())
    new, old = CT.PagedEncoding.parse(data), EncodingTable.parse(data)
    assert isinstance(new, CT.PagedEncoding) and len(new) == len(old) == 60 and new.espec == old.espec
    for k in [_key(i) for i in range(60)] + [bytes(16), b"\xff" * 16, _key(999)]:
        assert (new.ekey_for(k), new.size_for(k), k in new) == (old.ekey_for(k), old.size_for(k), k in old)


def test_an_encoding_out_of_order_or_cut_short_is_read_whole():
    pages = _pages()
    mixed = _encoding(pages[::-1])                                # its index can't be searched
    cut = _encoding(pages)[:-300]
    for data in (mixed, cut):
        new, old = CT.PagedEncoding.parse(data), EncodingTable.parse(data)
        assert type(new) is EncodingTable and len(new) == len(old)
    for bad in (b"XX" + bytes(40), _encoding(pages, version=2)):
        with pytest.raises(MalformedFileError):
            CT.PagedEncoding.parse(bad)


# -- the local index -------------------------------------------------------------------
def _idx(folder: Path, bucket: int, rows: list[tuple[bytes, int, int, int]], version: int = 7) -> None:
    head = struct.pack("<HBBBBBBQ", version, bucket, 0, 4, 5, 9, 30, 1 << 30)
    data = struct.pack("<II", len(head), 0) + head
    data = data.ljust((8 + len(head) + 15) & ~15, b"\0")
    body = b"".join(k + ((a << 30) | o).to_bytes(5, "big") + struct.pack("<I", s) for k, a, o, s in rows)
    (folder / f"{bucket:02x}00000001.idx").write_bytes(data + struct.pack("<II", len(body), 0) + body)


def test_a_quick_index_answers_as_the_whole_one(tmp_path):
    keys = [_key(i)[:9] for i in range(400)]
    by: dict[int, list] = {}
    for i, k in enumerate(keys):
        by.setdefault(bucket_for(k), []).append((k, i % 5, i * 1000, 0 if i % 50 == 7 else 40 + i))
    twice = by[bucket_for(keys[1])]
    twice.append((keys[1], 9, 9, 0))                              # the key again, emptied: the first one counts
    for b, rows in by.items():
        _idx(tmp_path, b, rows)
    new, old = CT.QuickIndex(tmp_path), LocalIndex(tmp_path)
    for k in keys + [_key(i)[:9] for i in range(900, 960)]:
        assert new.find(k) == old.find(k)
    assert new.find(keys[1]).offset == 1000 and new.find(keys[7]) is None


def test_an_index_of_another_form_is_read_by_wotlkconv(tmp_path):
    k = _key(3)[:9]
    _idx(tmp_path, bucket_for(k), [(k, 0, 0, 50)], version=8)
    with pytest.raises(MalformedFileError):                        # its own words for it
        CT.QuickIndex(tmp_path).find(k)


# -- what a start keeps -----------------------------------------------------------------
def _wb(tmp_path, client=""):
    wb = types.SimpleNamespace(settings=types.SimpleNamespace(client=client, data_dir=str(tmp_path / "data")),
                               catalogs={"retail": types.SimpleNamespace(build="12.1.5.70391")},
                               _specs={"retail": types.SimpleNamespace(kind="local")}, builds={"bfa": "8.3.7.35435"}, made=[])
    wb.races = lambda: [{"key": "hu", "bfa": 1, "retail": 1}, {"key": "sc", "bfa": 5, "retail": 5}]
    wb.reader = lambda key: types.SimpleNamespace(build=wb.builds[key])
    wb.shown = True

    def make(race, sex, posture=""):
        wb.made.append((race, sex, posture))
        return {"race": race, "mesh": {"n": len(wb.made)}, "posture": posture if wb.shown else ""}
    wb._make_body = make
    for name in ("_client_stamps", "_races_key", "_client_items", "body"):
        setattr(wb, name, types.MethodType(getattr(S.Workbench, name), wb))
    return wb


def _folder_patch(tmp_path):
    dbc = tmp_path / "client" / "Data" / "patch-Q.MPQ" / "DBFilesClient"
    dbc.mkdir(parents=True)
    (dbc / "ChrRaces.dbc").write_bytes(b"one")
    return str(tmp_path / "client"), dbc


def test_a_folders_size_is_not_a_change(tmp_path, monkeypatch):
    client, dbc = _folder_patch(tmp_path)
    wb = _wb(tmp_path, client)
    key, real = wb._races_key(), os.stat

    def other_size(p, *a, **k):                                   # what Windows did between two starts
        st = real(p, *a, **k)
        return types.SimpleNamespace(st_mode=st.st_mode, st_mtime_ns=st.st_mtime_ns,
                                     st_size=st.st_size + (4096 if os.path.basename(str(p)) != "ChrRaces.dbc" else 0))
    monkeypatch.setattr(S, "os", types.SimpleNamespace(**{n: getattr(os, n) for n in dir(os) if n != "stat"}, stat=other_size))
    assert wb._races_key() == key


def test_a_table_rewritten_in_a_folder_patch_is_a_change(tmp_path):
    client, dbc = _folder_patch(tmp_path)
    wb = _wb(tmp_path, client)
    key, was = wb._races_key(), os.stat(dbc)
    (dbc / "ChrRaces.dbc").write_bytes(b"another")
    os.utime(dbc, ns=(was.st_atime_ns, was.st_mtime_ns))           # the folder's own time does not tell
    assert wb._races_key() != key


def test_the_clients_item_ids_are_kept_until_the_client_changes(tmp_path, monkeypatch):
    client, dbc = _folder_patch(tmp_path)
    reads = []
    monkeypatch.setattr(S.C, "client_item_ids", lambda d: reads.append(d) or {17, 25, 19019})
    assert _wb(tmp_path, client)._client_items(client) == {17, 25, 19019}
    assert _wb(tmp_path, client)._client_items(client) == {17, 25, 19019} and len(reads) == 1
    (dbc / "Item.dbc").write_bytes(b"new rows")
    assert _wb(tmp_path, client)._client_items(client) == {17, 25, 19019} and len(reads) == 2


def test_a_body_is_kept_between_starts_until_its_source_changes(tmp_path):
    first = _wb(tmp_path)
    got = first.body("hu", 0)
    again = _wb(tmp_path)                                          # the next start: from the disk
    assert again.body("Hu", 0) == got and again.made == []
    assert again.body("hu", 1) and len(again.made) == 1            # the other sex is its own
    newer = _wb(tmp_path)
    newer.builds["bfa"] = "8.3.7.99999"
    assert newer.body("hu", 0) and len(newer.made) == 1
    broken = _wb(tmp_path)
    for f in (tmp_path / "data" / "cache" / "bodies").iterdir():
        f.write_bytes(b"\x1f\x8b half a file")
    assert broken.body("hu", 0) and len(broken.made) == 1          # an unreadable copy is made again


def test_a_body_whose_posture_could_not_be_read_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(S.CH, "POSTURES", {("sc", 0): [("bent", "Bent", None), ("upright", "Upright", ("client", "x.m2"))]})
    wb = _wb(tmp_path)
    wb.shown = False
    wb.body("sc", 0, "upright")
    wb.shown = True
    assert wb.body("sc", 0, "upright")["posture"] == "upright" and len(wb.made) == 2
    assert wb.body("sc", 0, "upright")["posture"] == "upright" and len(wb.made) == 2
    assert wb.body("sc", 0, "../../x") and all(".." not in f.name for f in (tmp_path / "data" / "cache" / "bodies").iterdir())


def test_the_installs_readers_are_loaded_before_any_thread():
    code = ("import sys, retroport.workbench.server; "
            "print(all(m in sys.modules for m in ('wotlkconv.casc.config', 'wotlkconv.casc.storage', 'wotlkconv.db.dbd', "
            "'wotlkconv.db.db2', 'wotlkconv.m2.model', 'wotlkconv.m2.skin', 'wotlkconv.m2.skel')))")
    root = str(Path(S.__file__).resolve().parents[2])
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=root, timeout=60)
    assert out.stdout.strip() == "True", out.stderr


def test_an_install_that_will_not_open_does_not_stop_the_start():
    opened = []

    def bad():
        raise RuntimeError("mid-update")
    readers = {"retail": types.SimpleNamespace(spec=types.SimpleNamespace(kind="local"), open=bad),
               "bfa": types.SimpleNamespace(spec=types.SimpleNamespace(kind="wago"), open=lambda: opened.append("bfa"))}
    wb = types.SimpleNamespace(reader=readers.get)
    S.Workbench.open_installs(wb, "retail", "bfa", "none")
    assert opened == [] and threading.active_count() >= 1          # wago.tools has nothing to open


@pytest.mark.skipif(not os.path.isfile(os.path.join(os.path.dirname(sys.executable), "pythonw.exe")), reason="no pythonw")
def test_the_app_loads_without_a_console(tmp_path):
    """As the launcher starts it: pythonw, with nothing to write to (0.7.5's first build never opened)."""
    said = tmp_path / "said.txt"
    code = ("import sys; none = sys.stderr is None\n"
            "try:\n    import retroport.workbench.app as A, wotlkconv.log as L; r = f'loaded, colours {L._use_colour}'\n"
            "except BaseException as e:\n    r = repr(e)\n"
            f"open({str(said)!r}, 'w').write(f'{{none}} {{r}}')")
    root = str(Path(S.__file__).resolve().parents[2])
    subprocess.run([os.path.join(os.path.dirname(sys.executable), "pythonw.exe"), "-c", code], cwd=root, timeout=60)
    assert said.read_text() == "True loaded, colours False"
