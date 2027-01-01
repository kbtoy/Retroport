"""An install's own tables, searched where they lie: the encoding table (content key -> encoding key) and the
local index (encoding key -> where in the archives).

wotlkconv's ``EncodingTable`` puts every key of an install in a dict when the install is opened: 2.9 million for
retail 12.1.5 and 1.6 million for BfA 8.3.7, four seconds of Python and several hundred MB - before the first
picture of a start, which needs a few dozen of them. The file is made to be searched instead: its pages are sorted
by content key and an index gives each page's first one. ``PagedEncoding`` keeps the file as it is and looks a key
up in its page - the same answers, nothing worked out ahead. ``QuickIndex`` does the same for the sixteen index
files, each read by the first file that falls in it: it notes where each key is and unpacks only the one asked for.

``open_storage`` opens an install with it: ``CascStorage.open``'s steps, but for its debug line that counts the
table's keys (wotlkconv itself stays an unchanged copy: wotlkconv/VENDORED.md)."""

from __future__ import annotations

import struct
from bisect import bisect_right
from pathlib import Path

from wotlkconv import log
from wotlkconv.casc import encoding as _encoding
from wotlkconv.casc import index as _index
from wotlkconv.casc import storage as _storage
from wotlkconv.errors import MalformedFileError, MissingDependencyError


class PagedEncoding(_encoding.EncodingTable):
    """``EncodingTable``'s answers (``ekey_for``, ``size_for``, ``in``, ``len``) from the file's own pages."""

    __slots__ = ("_data", "_first", "_pages", "_page_size", "_ckey", "_ekey", "_count")

    def __init__(self) -> None:
        super().__init__()
        self._data = b""
        self._first: list[bytes] = []                    # each page's first content key, in order
        self._pages = 0                                  # where the pages start
        self._page_size = self._ckey = self._ekey = 0
        self._count: int | None = 0

    @classmethod
    def parse(cls, data: bytes, name: str = "<encoding>") -> _encoding.EncodingTable:
        if len(data) < 22 or data[:2] != _encoding.MAGIC:
            raise MalformedFileError(f"{name}: not an encoding table (magic {data[:2]!r})")
        version, ckey, ekey, page_kib, _ekib, pages, _epages, _unused, espec = struct.unpack_from(">BBBHHIIBI", data, 2)
        if version != 1:
            raise MalformedFileError(f"{name}: encoding version {version}, this reader handles 1")
        index = 22 + espec
        step = ckey + 16                                 # a page's first key, then the page's MD5
        first = [data[p:p + ckey] for p in range(index, index + pages * step, step)]
        start = index + pages * step
        whole = start + pages * page_kib * 1024 <= len(data)
        if not whole or any(a >= b for a, b in zip(first, first[1:])):
            return _encoding.EncodingTable.parse(data, name)     # cut short, or not in order: read it all, as before
        table = cls()
        table.espec = data[22:index]
        table._data, table._first, table._pages = data, first, start
        table._page_size, table._ckey, table._ekey, table._count = page_kib * 1024, ckey, ekey, None
        return table

    def _entries(self, page: int):
        """A page's entries: (content key, its first encoding key, the file's size)."""
        data, ck, ek = self._data, self._ckey, self._ekey
        p = self._pages + page * self._page_size
        end = p + self._page_size
        while p + 6 + ck <= end:
            n = data[p]
            if n == 0:
                return
            at = p + 6 + ck
            if at + ek * n > end:
                return
            yield data[p + 6:at], data[at:at + ek], int.from_bytes(data[p + 1:p + 6], "big")
            p = at + ek * n

    def _find(self, ckey: bytes) -> tuple[bytes, int] | None:
        page = bisect_right(self._first, ckey) - 1
        if page < 0:
            return None
        return next(((e, size) for c, e, size in self._entries(page) if c == ckey), None)

    def __len__(self) -> int:
        if self._count is None:
            self._count = sum(1 for page in range(len(self._first)) for _e in self._entries(page))
        return self._count

    def __contains__(self, ckey: bytes) -> bool:
        return self._find(ckey) is not None

    def ekey_for(self, ckey: bytes) -> bytes | None:
        hit = self._find(ckey)
        return hit[0] if hit else None

    def size_for(self, ckey: bytes) -> int | None:
        hit = self._find(ckey)
        return hit[1] if hit else None


class QuickIndex(_index.LocalIndex):
    """``LocalIndex``'s answers, with an entry unpacked when it's asked for."""

    def __init__(self, data_dir: Path):
        super().__init__(data_dir)
        self._places: dict[int, tuple[bytes, dict[bytes, int], int] | None] = {}

    def _place(self, bucket: int):
        """An index file: its bytes, where each key's entry is, its offset bits (None: not the usual form)."""
        path = self._files.get(bucket)
        if path is None:
            return None
        data = path.read_bytes()
        if len(data) < 40:
            return None
        header, = struct.unpack_from("<I", data, 0)
        version, _bucket, _extra, size_n, offset_n, key_n, bits = struct.unpack_from("<HBBBBBB", data, 8)
        if (version, size_n, offset_n, key_n) != (7, 4, 5, _index.KEY_PREFIX_BYTES):
            return None
        pos = (8 + header + 0x0F) & ~0x0F
        size, = struct.unpack_from("<I", data, pos)
        pos += 8
        end = pos + min(size // 18, (len(data) - pos) // 18) * 18
        return data, {data[p:p + 9]: p for p in range(pos, end, 18)}, bits

    def find(self, ekey: bytes) -> _index.IndexEntry | None:
        bucket = _index.bucket_for(ekey)
        if bucket not in self._places:
            self._places[bucket] = self._place(bucket)
        place = self._places[bucket]
        if place is None:
            return super().find(ekey)
        data, at, bits = place
        p = at.get(ekey[:_index.KEY_PREFIX_BYTES])
        if p is None:
            return None
        size = int.from_bytes(data[p + 14:p + 18], "little")
        if size == 0:                                    # an emptied entry: another of the same key may count
            return super().find(ekey)
        where = int.from_bytes(data[p + 9:p + 14], "big")
        return _index.IndexEntry(where >> bits, where & ((1 << bits) - 1), size)


def open_storage(path: str, product: str | None = None, cdn_cache: str | None = None,
                 locale: str = "enus") -> _storage.CascStorage:
    """``CascStorage.open(path, product=, cdn_cache=)`` with a ``PagedEncoding`` and a ``QuickIndex``."""
    folder = Path(path)
    build = _storage.BuildInfo.load(folder, product)
    log.info(f"opening CASC install: {build.describe()}")
    data = folder / "Data" / "data"
    if not data.is_dir():
        raise MissingDependencyError(f"{data} does not exist: the install's folder is the one that holds Data")
    index = QuickIndex(data)
    if not index.bucket_count:
        raise MissingDependencyError(f"no .idx index files in {data}; the install may be mid-update")
    casc = _storage.CascStorage(folder, build, index, PagedEncoding(), _storage.RootTable(), _storage.KeyRing(), locale)
    if cdn_cache is not None:
        casc.cdn = _storage.CdnSource(folder, build, cdn_cache, None)
    casc.encoding = PagedEncoding.parse(casc._read_by_ekey(bytes.fromhex(build.encoding_ekey), "encoding"), "encoding")
    root = casc.read_by_ckey(bytes.fromhex(build.root_ckey), "root")
    casc.root = _storage.RootTable.parse(root, _storage.LOCALE_NAMES[locale], "root")
    log.info(f"CASC ready: {len(casc.root)} files, locale {locale}")
    return casc
