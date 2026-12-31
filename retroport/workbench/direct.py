"""How the workbench installs: retail's own items, straight into the client and the server.

The client (``edition.CLIENT_EXE``) draws retail's items itself, from retail's own tables and files,
so Install hands it those as they are:

* ``Data\\patch-Q.MPQ`` (``retailpack.patch_for``; patch-T in a client older than 2026-11-03, which
  reads only the top copy of the path tables) - retail's item tables (``retailpack.TABLES``, whole: the client reads any
  display from them), every file the looks name at retail's paths (models for every race and sex,
  their skins and textures, body layers, icons), a copy of a model's texture where the client looks
  for it (``retailpack.alias_for``), and the FileDataID path tables: the client's own (patch-R's)
  with the new files added - so Install again after patch-R is made again;
* the item SQL (``<data>\\direct\\out\\sql\\retail-direct-items.sql``, yours to apply): an
  item_template row per look, its displayid retail's own ItemDisplayInfo id, its entry the retail
  item's id (``retailpack.entry_for``); the Stats step's numbers after it;
* the looks' retail item glows (``glows``): retail's item visual tables, whole, and every model a
  look's ItemVisual attaches, with its own files - one whose retail path holds another file of the
  client's (3.3.5's own spell models) under a retroport\\ folder (``glows.relocate``), so 3.3.5's
  spells and enchants keep theirs;
* the basket's mounts (``mountpack``, route "direct"): retail's own models in their own folder and
  their sounds, the client's spell, creature and sound tables with their rows (in the same patch, and
  in a folder patch's copies above it - the Class Builder's patch-S, backed up: ``mountpack.place_top_rows``),
  their items' bag icons (rows in the item display table on top - an older tool's item patch,
  backed up: ``mountpack.place_item_rows``), and their SQL (``retail-direct-mounts.sql``).

Nothing is converted. A stock 3.3.5 client shows these items without a model. The server's dbc
folder is left alone: AzerothCore keeps an item its Item.dbc doesn't have, and the client takes the
item's display from the server. Install backs up the patch it replaces
(``<data>\\direct\\backups\\<time>\\install.json``; the last ``KEEP_BACKUPS`` installs' backups stay)
and clears the client's Cache; Undo puts it back. The patch's files are compressed (``retailpack.squeeze``),
it is MPQ v2 past 4 GB, and Install says its size and checks the disks' room before it packs.
It never runs SQL.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field

from . import catalog as C
from . import clients as CL
from . import glows as GL
from . import itemstats as IS
from . import edition
from . import jobs as J
from . import mountpack as MP
from . import mounts as MT
from . import paint as PT
from . import retailpack as RP

ORDER = ["read", "collect", "mounts", "pack", "sql"]
STEP_WORDS = {
    "read": "Read retail's item tables",
    "collect": "Work out every file the looks need",
    "mounts": "Make the mounts (retail's own models, the client's spell and creature tables)",
    "pack": "Pack the patch",
    "sql": "Write the server's item SQL",
}
SQL_NAME = "retail-direct-items.sql"
DB2_NAMES = {"ItemDisplayInfo": "itemdisplayinfo", "ModelFileData": "modelfiledata", "TextureFileData": "texturefiledata",
             "ItemDisplayInfoMaterialRes": "itemdisplayinfomaterialres",
             "ItemDisplayInfoModelMatRes": "itemdisplayinfomodelmatres", "Item": "item",
             "ItemModifiedAppearance": "itemmodifiedappearance", "ItemAppearance": "itemappearance"}


KEEP_BACKUPS = 3                            # installs whose backups stay (Undo goes back through them)
STAMP = re.compile(r"^\d{8}-\d{6}(-\d+)?$")  # a backup folder's name: the install's time
SLACK = 1.1, 64 << 20                       # room asked for over the estimate: a tenth more, and 64 MB


def _size(n: float) -> str:
    return f"{n / 1073741824:.2f} GB" if n >= 1073741824 else f"{n / 1048576:.1f} MB"


def _drive(path: str) -> str:
    """The disk ``path`` is on (its drive letter or share), for adding up what each disk must hold."""
    full = os.path.abspath(path)
    return (os.path.splitdrive(full)[0] or full[:1]).upper()


def _free(path: str) -> int | None:
    """Free bytes on the disk that holds ``path`` (its nearest existing folder); None when unknown."""
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        up = os.path.dirname(p)
        if up == p:
            return None
        p = up
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def _made_here(path: str) -> bool:
    """Whether the archive at ``path`` is one retail direct made (its manifest) - a packed MPQ or a folder MPQ."""
    from ..mpq import MPQ
    if path and os.path.isdir(path):
        return os.path.isfile(os.path.join(path, *RP.MANIFEST.split("\\")))
    if not path or not os.path.isfile(path):
        return False
    try:
        m = MPQ(path)
        try:
            return m.has(RP.MANIFEST)
        finally:
            m.close()
    except Exception:
        return False


@dataclass
class DirectSettings:
    """What the page reads of a route's settings."""
    work: str
    client_data: str = ""
    server_dbc: str = ""                    # this route leaves the server's dbc folder alone


class Stopped(Exception):
    pass


@dataclass
class Files:
    """What goes in the patch besides the tables."""
    ship: dict[int, str]                     # FileDataID -> path, to put in the patch
    kinds: dict[int, str]                    # every file the looks name -> its kind ("model", "texture" ...)
    paths: dict[int, str]                    # every file the looks name -> its path (the client's own, if it had one)
    aliases: list[tuple[str, int]]           # (another path, texture FileDataID): a model's texture beside it
    base: dict[str, dict[int, str]]          # the client's path tables: {"model"/"texture": {fdid: path}}
    graph: RP.Graph | None = None
    displays: list[int] | None = None
    dbc: dict[str, bytes] = field(default_factory=dict)       # client tables (the mounts'), "Spell" -> bytes
    rides: list = field(default_factory=list)                  # the mounts (mounts.Ride)
    made: dict[str, bytes] = field(default_factory=dict)       # files made here (the mounts' skin table), path -> bytes
    glows: dict[int, list[int]] = field(default_factory=dict)  # display -> its glow models (FileDataIDs)


class Direct:
    """Retail direct: one job at a time, its output in ``lines``."""

    def __init__(self, data_dir: str, listfile: str = ""):
        self.data_dir, self.listfile = data_dir, listfile
        self.work = os.path.join(data_dir, "direct")
        self.client = ""                     # the client folder (Settings)
        self.source = None                   # retail, a local install (catalog.Source)
        self.lines: list[str] = []
        self.first = 0
        self.job: J.Job | None = None
        self.mount_catalog = lambda: None    # retail's mounts (the workbench sets it)
        self.mount_built = None              # the last build's mounts (mountpack.Built: the items' rows)
        self.folder = False                  # Settings' folder_mpq: install into a folder MPQ (``as_folder``)
        self._lock = threading.Lock()

    # -- state ------------------------------------------------------------------
    @property
    def patch_name(self) -> str:
        """The patch this route installs in the client (``retailpack.patch_for``)."""
        return RP.patch_for(self.client)

    @property
    def as_folder(self) -> bool:
        """Install into a folder MPQ (Data\\patch-Q.MPQ\\ as a folder, the build's files synced into it - only what
        changed is copied): when Settings asks for it and the client opens such folders (``retailpack.FOLDER_MARK``).
        Off, the packed MPQ as before - what everyone else's install does."""
        return bool(self.folder) and RP.reads_folder_archives(self.client) is True

    @property
    def compress(self) -> bool:
        """Whether the patch's files are compressed: yes for the packed MPQ the client reads (about half the
        size); not for a folder MPQ's, which Install only reads back to copy its files out as they are."""
        return not self.as_folder

    def estimate(self, tables: dict, files: Files) -> tuple[int, int]:
        """The patch's size before it's packed: its files' own size, and about what that comes to as the
        patch keeps them (``retailpack.SQUEEZED``, when ``compress``)."""
        keep = (lambda kind: RP.SQUEEZED.get(kind, 0.6)) if self.compress else (lambda kind: 1.0)
        raw = est = 0.0
        for blob in [*tables.values(), *files.dbc.values(), *files.made.values()]:
            raw += len(blob)
            est += len(blob) * keep("table")
        for f in files.ship:
            n = self.source.size_of(f) or 0
            raw += n
            est += n * keep(files.kinds.get(f, ""))
        return int(raw), int(est)

    def room(self, est: int, install: bool) -> str:
        """Why the disks can't take a patch of about ``est`` bytes ("" when they can, or can't be told): the
        build (in the work folder), and for an install the backup of the patch it replaces (also in the
        work folder) and the copy in the client's Data. Said before anything is written."""
        need: dict[str, list] = {}
        want = int(est * SLACK[0]) + SLACK[1]

        def add(path: str, n: int, what: str) -> None:
            got = need.setdefault(_drive(path), [path, 0, []])
            got[1] += n
            got[2].append(what)

        add(self.work, want, "the build")
        data = self.cfg.client_data
        if install and data:
            dest = os.path.join(data, self.patch_name)
            if os.path.isfile(dest):
                add(self.work, os.path.getsize(dest), f"the backup of the {self.patch_name} it replaces")
            elif self.as_folder and os.path.isdir(dest):
                add(self.work, want, "the backup of the files it replaces")
            add(data, want, "the client's copy")
        for drive, (path, n, what) in need.items():
            free = _free(path)
            if free is not None and free < n:
                return (f"not enough disk space: the patch needs about {_size(n)} on {drive} ({', '.join(what)}) and "
                        f"{drive} has {_size(free)} free. Free some space, or take some looks out of the basket")
        return ""

    def prune_backups(self, keep: int = KEEP_BACKUPS) -> list[str]:
        """The installs' backups but the last ``keep`` taken out (Undo goes back through those). A backup
        folder without a record - an install that stopped part-way, which may hold the only copy of what it
        took out of the client - stays."""
        root = os.path.join(self.work, "backups")
        if not os.path.isdir(root):
            return []
        made = sorted(n for n in os.listdir(root) if STAMP.match(n) and any(
            os.path.isfile(os.path.join(root, n, r)) for r in ("install.json", "install.json.undone")))
        gone = []
        for n in made[:-keep] if keep > 0 else made:
            folder = os.path.join(root, n)
            try:                                 # its record first: a folder only part deleted is never an Undo
                for r in ("install.json", "install.json.undone"):
                    if os.path.isfile(os.path.join(folder, r)):
                        os.replace(os.path.join(folder, r), os.path.join(folder, r + ".pruned"))
            except OSError:
                continue
            shutil.rmtree(folder, ignore_errors=True)
            gone.append(n)
        return gone

    def without_own(self, sources: list) -> list:
        """A ClientData's sources but this route's own patches, packed or folders (labelled
        "Data\\patch-Q.MPQ (folder)"): the client as a build of this route finds it."""
        own = self.own_patches()
        plain = lambda label: label.lower().split(" (folder)")[0].removeprefix("data\\")
        return [(label, s) for label, s in sources if plain(label) not in own]

    def installed_files(self, dest: str) -> list[str]:
        """The installed patch's files (game paths): a folder's on disk, a packed MPQ's listfile."""
        if os.path.isdir(dest):
            out = []
            for root, dirs, names in os.walk(dest):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                out += [os.path.relpath(os.path.join(root, n), dest) for n in names if not n.startswith(".")]
            return out
        from ..mpq import MPQ
        m = MPQ(dest)
        try:
            return (m.read("(listfile)") or b"").decode("latin-1").splitlines()
        finally:
            m.close()

    def own_patches(self) -> set[str]:
        """The client's archives this route made (lower case): its patch, and an earlier install's at
        the other letter (its manifest says whose) - the client as a build finds it leaves them out."""
        out = {self.patch_name.lower()}
        data = self.cfg.client_data
        for name in RP.OWN_PATCHES:
            path = os.path.join(data, name) if data else ""
            if name.lower() not in out and path and _made_here(path):
                out.add(name.lower())
        return out

    @property
    def cfg(self) -> DirectSettings:
        return DirectSettings(self.work, os.path.join(self.client, "Data") if self.client else "")

    def problems(self) -> list[str]:
        out = []
        why = CL.look(self.client).problem             # Ultra WoW, not just a program of its name
        if why:
            out.append(why)
        if self.source is None or getattr(getattr(self.source, "spec", None), "kind", "") != "local":
            out.append("Install reads retail from your own install: set Retail items to \"My own install\" in Settings")
        if not self.listfile or not os.path.isfile(self.listfile):
            out.append("Install needs the community listfile (Settings)")
        return out

    def retail_build(self) -> str:
        try:
            return self.source.build if self.source is not None else ""
        except Exception:
            return ""

    def last_install(self) -> dict | None:
        root = os.path.join(self.work, "backups")
        if not os.path.isdir(root):
            return None
        for stamp in sorted(os.listdir(root), reverse=True):
            rec = J.load_json(os.path.join(root, stamp, "install.json"))
            if rec:
                return rec | {"backup": os.path.join(root, stamp)}
        return None

    def sql_files(self) -> list[str]:
        out = [p for p in (os.path.join(self.work, "out", "sql", SQL_NAME),) if os.path.isfile(p)]
        mounts = (self.built_record().get("summary") or {}).get("mounts_sql")
        if mounts and os.path.isfile(mounts):
            out.append(mounts)
        return out

    def built_record(self) -> dict:
        return J.load_json(os.path.join(self.work, "out", "build.json"), {}) or {}

    def status(self, looks: set[str] | None = None, mounts: set[str] | None = None) -> dict:
        b, last = self.built_record(), self.last_install()
        steps = [{"step": s, "words": STEP_WORDS[s], "ok": (b.get("steps") or {}).get(s, {}).get("ok"),
                  "at": (b.get("steps") or {}).get(s, {}).get("at", "")} for s in ORDER]
        mounts = set(mounts or [])
        built = looks is not None and bool(looks or mounts) and set(b.get("looks") or []) == set(looks) and \
            set(b.get("mounts") or []) == mounts and \
            b.get("build") == self.retail_build() and b.get("client") == self.cfg.client_data and \
            all(x["ok"] for x in steps)
        return {"route": "direct", "settings": asdict(self.cfg), "problems": self.problems(),
                "retail_build": self.retail_build(),
                "patch_name": self.patch_name, "steps": steps, "job": asdict(self.job) if self.job else None,
                "sql": self.sql_files(), "last_install": last, "next_line": self.first + len(self.lines),
                "built": built,
                "installed": bool(built and last and last.get("time", "") >= b.get("time", "") and
                                  last.get("data") == self.cfg.client_data),
                "summary": b.get("summary") or {}}

    # -- output -----------------------------------------------------------------
    def say(self, text: str) -> None:
        with self._lock:
            for line in str(text).splitlines() or [""]:
                self.lines.append(line)
            if len(self.lines) > 6000:
                drop = len(self.lines) - 5000
                del self.lines[:drop]
                self.first += drop

    def log_since(self, since: int) -> dict:
        with self._lock:
            start = max(since - self.first, 0)
            return {"lines": self.lines[start:], "next": self.first + len(self.lines),
                    "job": asdict(self.job) if self.job else None}

    def busy(self) -> bool:
        return bool(self.job and self.job.state == "running")

    def start(self, name: str, fn, *args) -> None:
        if self.busy():
            raise RuntimeError(f"retail direct is busy ({self.job.name})")
        if self.problems():
            raise RuntimeError("; ".join(self.problems()))
        self.job = J.Job(name)
        self.say("")
        self.say(f"=== {name} - retail direct ({time.strftime('%H:%M:%S')}) ===")

        def body():
            try:
                ok = fn(*args)
                if self.job.state == "running":
                    self.job.state = "ok" if ok else "failed"
            except Stopped:
                self.job.state = "stopped"
            except Exception as e:                   # the page shows it; the server stays up
                self.say(f"!! {type(e).__name__}: {e}")
                self.job.state = "failed"
            finally:
                self.job.ended = time.time()
                self.say(f"=== {name}: {self.job.state} ===")
        threading.Thread(target=body, name=f"direct-{name}", daemon=True).start()

    def stop(self) -> None:
        if self.job and self.job.state == "running":
            self.job.state = "stopped"
            self.say("!! stopping")

    def _step(self, step: str) -> None:
        if self.job:
            if self.job.state == "stopped":
                raise Stopped()
            self.job.step = step

    def _passed(self, step: str) -> None:
        if self.job and step not in self.job.done:
            self.job.done.append(step)

    # -- the job ----------------------------------------------------------------
    def go(self, items: list[dict], plan: dict, install: bool = True) -> bool:
        """Build the patch and the SQL for what Install builds (``plan``: catalog.plan_basket of
        ``items``), then - ``install`` - put the patch in the client."""
        if install and J.wow_running():
            self.say("!! close World of Warcraft first")
            return False
        looks = self.looks_of(plan)
        rides = MT.basket_mounts(items)
        if not looks and not rides:
            self.say("!! nothing to build: the looks have no retail item")
            return False
        os.makedirs(os.path.join(self.work, "out", "sql"), exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        record = {"time": stamp, "looks": sorted({C.look_stamp(l) for _i, _d, l in looks}), "build": self.retail_build(),
                  "client": self.cfg.client_data, "steps": {},
                  "mounts": sorted(C.entry_key(e) for e in rides)}

        def passed(step):
            record["steps"][step] = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            self._passed(step)

        self._step("read")
        tables, rows = self.read_tables()
        glows = self.read_glows(tables)
        passed("read")
        self._step("collect")
        pieces, files, summary = self.collect(looks, rows, glows)
        # the colourways' paint baked into copies of their textures (paint.py), then the table the client recolours by
        painted, swaps = PT.bake(pieces, files.paths, self.source.try_read, self.say)
        files.made.update(painted)
        colours = RP.colour_table(pieces, files.paths, swaps)
        if colours:
            files.made[RP.COLOUR_TABLE] = colours
            self.say(f"   {sum(1 for p in pieces if p.colour)} colourway(s): {RP.COLOUR_TABLE}")
        passed("collect")
        self._step("mounts")
        self.mount_built = None
        mounts_sql = self.mounts(rides, files) if rides else ""
        passed("mounts")
        self._step("pack")
        patch = os.path.join(self.work, "out", self.patch_name)
        raw, est = self.estimate(tables, files)
        self.say(f"   the patch: about {_size(est)}" + (f" (its files {_size(raw)}, compressed)" if est < raw else ""))
        short = self.room(est, install)
        if short:
            self.say(f"!! {short}")
            return False
        self.pack(patch, tables, files, pieces, record)
        self.write_view_list(files)
        passed("pack")
        self._step("sql")
        sql = self.write_sql(pieces, IS.groups_of(plan))
        passed("sql")
        record["summary"] = summary | {"items": len(pieces), "sql": sql, "mounts": len(files.rides),
                                       "mounts_sql": mounts_sql}
        record["entries"] = {p.look_key or str(p.display): p.entry for p in pieces}
        J.save_json(os.path.join(self.work, "out", "build.json"), record)
        if not install:
            self.say("Built. Install puts the patch in your client.")
            return True
        return self.install(patch, items, sql, record["mounts"])

    def mounts(self, rides: list[dict], files: Files) -> str:
        """The basket's mounts into ``files`` (retail's own files, the client's tables) and their SQL."""
        cat = self.mount_catalog()
        if cat is None:
            raise ValueError("retail's mounts are still loading - try again in a minute")
        self.say(f"Making {len(rides)} mount(s) from retail's own files")
        built = MP.build(rides, cat, self.source, self.client, self.patch_name, self.data_dir, self.listfile,
                         self.say, self._step)
        for fdid, (kind, path) in built.paths.items():
            files.kinds.setdefault(fdid, kind)
            files.paths.setdefault(fdid, path)
        for path, v in sorted(built.files.items()):
            if not isinstance(v, int):
                files.made[path] = v
                continue
            if v not in files.ship:
                files.ship[v] = path
                files.paths.setdefault(v, path)
            elif files.ship[v].lower() != path.lower():
                files.aliases.append((path, v))
        files.dbc.update(built.tables)
        files.rides = built.rides
        colours = MP.creature_colours(built.rides, built.paths)     # its colourways' live colours
        if colours:
            files.made[MP.CREATURE_COLOURS] = colours
            self.say(f"   {sum(1 for r in built.rides if r.way)} mount colourway(s): {MP.CREATURE_COLOURS}")
        self.mount_built = built
        path = os.path.join(self.work, "out", "sql", MP.DIRECT_SQL)
        with open(path + ".part", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(built.sql)
        os.replace(path + ".part", path)
        self.say(f"   {len(built.rides)} mount(s), {len(built.files)} files; their SQL: {path}")
        return path

    def looks_of(self, plan: dict) -> list[tuple[int, int, dict]]:
        """(retail item, display, look) for each look the plan builds, once each - a colourway's apart from the
        look it was made from (its look key)."""
        out, seen = [], set()
        for e in plan.get("entries") or []:
            for l in e.get("looks") or []:
                item, display = int(l.get("item") or 0), int(l.get("display") or 0)
                if not display:
                    continue
                if not item:
                    self.say(f"   {l.get('name') or display}: no retail item shows this look - left out")
                    continue
                key = (item, l.get("look_key") or str(display))
                if key not in seen:
                    seen.add(key)
                    out.append((item, display, l))
        return out

    def read_tables(self) -> tuple[dict[str, bytes], dict[str, list]]:
        """retail's item tables as they are ({file name: bytes}, each checked against the layout the
        client reads) and the ones the walk needs read into rows."""
        src = self.source
        self.say(f"Reading retail {self.retail_build()}'s item tables")
        tables = {}
        for name, want in RP.TABLES.items():
            self._step("read")
            data = src.raw_table(name)
            got = RP.layout_of(data)
            if got != want:
                raise ValueError(f"{name}.db2 of retail {self.retail_build()} has layout {got or 0:08X}; {edition.CLIENT_NAME} "
                                 f"reads {want:08X} - this client and retail build don't go together")
            tables[name] = data
        self.say(f"   {len(tables)} tables, {sum(map(len, tables.values())) / 1048576:.1f} MB, each the layout the client reads")
        # the item glows' tables: whole as well, or (another layout, not in this install) none of them
        glow: dict[str, bytes] = {}
        for name, want in GL.TABLES.items():
            self._step("read")
            try:
                data = src.raw_table(name)
            except Exception as e:
                self.say(f"!  {name}.db2 isn't readable from retail {self.retail_build()} ({e}) - item glows left out")
                glow = {}
                break
            got = RP.layout_of(data)
            if got != want:
                self.say(f"!  {name}.db2 of retail {self.retail_build()} has layout {got or 0:08X}; {edition.CLIENT_NAME} reads "
                         f"{want:08X} - item glows left out")
                glow = {}
                break
            glow[name] = data
        if glow:
            tables.update(glow)
            self.say(f"   and the {len(glow)} tables of retail's item glows ({sum(map(len, glow.values())) / 1048576:.1f} MB)")
        rows = {table: src.parse(table, tables[file]) for table, file in DB2_NAMES.items()}
        return tables, rows

    def read_glows(self, tables: dict[str, bytes]) -> dict[int, list] | None:
        """Retail's item glows by visual (``glows.index``) - kept in ``<data>\\direct`` for the retail
        build, as reading the kit tables takes half a minute; None without the glow tables."""
        if not all(name in tables for name in GL.TABLES):
            return None
        build = self.retail_build() or "unknown"
        path = os.path.join(self.work, f"glows-{build}.json")
        kept = J.load_json(path) or {}
        if kept.get("version") == GL.INDEX_VERSION and kept.get("build") == build and isinstance(kept.get("visuals"), dict):
            return {int(v): g for v, g in kept["visuals"].items()}
        self.say(f"   reading retail {build}'s item glows (once for this build)")
        rows = {}
        for name, file in GL.ROWS.items():
            self._step("read")
            rows[name] = self.source.parse(name, tables[file])
        found = GL.index(rows)
        J.save_json(path, {"version": GL.INDEX_VERSION, "build": build, "visuals": {str(v): g for v, g in found.items()}})
        return found

    def collect(self, looks, rows, glows: dict[int, list] | None = None) -> tuple[list[RP.Piece], Files, dict]:
        """The pieces (the server's items), the files the patch holds, and a summary for the page.
        ``glows``: retail's item glows by visual (``read_glows``; None: left out)."""
        from ..dbc import DBCFile
        from ..mpq import ClientData, MPQError
        g = RP.Graph.from_rows(rows["ItemDisplayInfo"], rows["ModelFileData"], rows["TextureFileData"],
                               rows["ItemDisplayInfoMaterialRes"], rows["ItemDisplayInfoModelMatRes"])
        item_rows = {i: r for i, r in rows["Item"]}
        apps = {i: r for i, r in rows["ItemAppearance"]}
        by_item: dict[int, list[tuple]] = {}
        for i, r in rows["ItemModifiedAppearance"]:
            a = apps.get(r["ItemAppearanceID"])
            by_item.setdefault(r["ItemID"], []).append((r["ItemAppearanceModifierID"], r.get("OrderIndex", 0),
                                                        a["ItemDisplayInfoID"] if a else 0, r["ItemAppearanceID"]))

        cd = ClientData(self.client)
        try:
            # the client as this patch finds it: everything but the patch itself
            cd.sources = self.without_own(cd.sources)
            taken = {r[0] for r in DBCFile.from_bytes(cd.read("DBFilesClient\\Item.dbc")).records}
            dbc_displays = {r[0] for r in DBCFile.from_bytes(cd.read("DBFilesClient\\ItemDisplayInfo.dbc")).records}
            base = {}
            for kind, name in (("model", RP.MODEL_PATHS), ("texture", RP.TEXTURE_PATHS)):
                hit = cd.find(name)
                try:
                    base[kind] = RP.read_paths(hit[1]) if hit else {}
                except ValueError as e:
                    raise MPQError(f"{name} in {hit[0]}: {e}") from None
                self.say(f"   the client's {name.split(chr(92))[-1]}: {len(base[kind]):,} rows" +
                         (f" ({hit[0]})" if hit else " (none yet)"))

            # the pieces
            ids = self._ids()
            pieces = []
            for item, display, look in looks:
                versions = by_item.get(item, [])
                default = RP.default_display(versions)
                mods = sorted(m for m, _o, d, _a in versions if d == display)
                modifier = mods[0] if mods else 0
                r = item_rows.get(item)
                if r is None:
                    self.say(f"   {look.get('name') or item}: retail has no Item row for {item} - left out")
                    continue
                label = "" if display == default else C.MODIFIERS.get(modifier, "")
                name = look.get("name") or f"Item {item}"
                way = look.get("colour") if isinstance(look.get("colour"), dict) else None
                if way:                                  # a colourway: an item of its own, named after its colours
                    entry = RP.colour_entry(item, modifier, way.get("key") or "", ids["spare"])
                    cname = look.get("colour_name") or way.get("name") or "Custom"
                    name, label = f"{name} ({cname})", " - ".join(x for x in (label, cname) if x)
                else:
                    entry = RP.entry_for(item, modifier, display == default or not versions, taken, ids["spare"])
                pieces.append(RP.Piece(entry, item, display, modifier, name,
                                       int(look.get("quality") if look.get("quality") is not None else 1),
                                       **RP.item_fields(r), label=label, look_key=look.get("look_key") or str(display),
                                       colour=way))
                if display in dbc_displays:
                    self.say(f"!  {look.get('name')}: display {display} is a row of your client's ItemDisplayInfo.dbc "
                             f"(3.3.5's own or an older tool's) - {edition.CLIENT_NAME} draws that row, not retail's")
            self._save_ids(ids)

            # the files: each display's models (every race and sex) and textures, each model's own
            # files, the icons
            files, owner, pairs, icons, shown = {}, {}, set(), set(), set()
            profiles: dict[int, list[int]] = {}          # a model's skin profiles, by FileDataID
            queue = []
            glowing: dict[int, list[GL.Glow]] = {}       # display -> its glows
            unlit = 0                                     # looks with a glow, the glow tables left out
            for item, display, look in looks:
                models, textures, own = g.files(display)
                queue += [(f, "model", None) for f in models] + [(t, "texture", None) for t in textures]
                shown.update(models)
                pairs.update(own)
                visual = (g.displays.get(display) or {}).get("ItemVisual")
                if visual and glows is None:
                    unlit += 1
                elif visual and glows.get(visual):
                    glowing[display] = GL.for_look(glows[visual], item_rows.get(item))
                if look.get("icon"):
                    icons.add(int(look["icon"]))
            queue += [(t, "texture", None) for t in sorted(icons)]
            # the glows' models last (the queue is taken from its end): a file a display needs as well
            # is the display's, where the display looks for it
            glow_models = {gl.fdid for gls in glowing.values() for gl in gls}
            queue[:0] = [(f, "model", None) for f in sorted(glow_models - shown)]
            glow_side = set(glow_models - shown)          # the files only a glow brings
            unreadable = []
            while queue:
                fdid, kind, by = queue.pop()
                if fdid in files:
                    continue
                files[fdid], owner[fdid] = kind, by
                if by in glow_side:
                    glow_side.add(fdid)
                if kind in ("model", "skel"):
                    self._step("collect")
                    data, why = self.source.try_read(fdid)
                    if not data:
                        unreadable.append((fdid, why))
                        files[fdid] = None
                        continue
                    for f, k in RP.companions(data):
                        queue.append((f, k, fdid if kind == "model" else by))
                    if kind == "model":
                        profiles[fdid] = RP.skin_profiles(data)
            files = {f: k for f, k in files.items() if k}
            names = RP.listfile_names(self.listfile, files)
            paths = RP.place(files, owner, names, shown)
            moved = 0
            for f in paths:                              # a file the client's tables already name stays there
                known = base["texture" if files[f] == "texture" else "model"].get(f)
                if known:
                    paths[f] = RP.norm(known)
                elif f in glow_side and cd.exists(paths[f]):
                    paths[f] = GL.relocate(paths[f])      # 3.3.5's own spell model there: its spells keep it
                    moved += 1
            aliases = []                                 # where the client looks, when that isn't where it is
            for f, p in paths.items():
                look = RP.model_look(p) if files[f] == "model" and p.endswith(".m2") else ""
                if look and look != p:
                    aliases.append((look, f))
                # its skin profiles under its own name, where retail keeps them in another model's
                # (the client opens <model>NN.skin; a converter run does too)
                for at in dict.fromkeys(x for x in (p, look) if x and x.endswith(".m2")):
                    for i, skin in enumerate(profiles.get(f, [])):
                        own = RP.skin_name(at, i)
                        if skin in paths and paths[skin] != own:
                            aliases.append((own, skin))
            for model, texture in sorted(pairs):
                if model in paths and texture in paths:
                    alias = RP.alias_for(paths[model], paths[texture])
                    if alias:
                        aliases.append((alias, texture))
            aliases = list(dict.fromkeys(aliases))
            have = {f for f, p in paths.items() if cd.exists(p) and f in base["texture" if files[f] == "texture" else "model"]}
        finally:
            cd.close()

        kinds: dict[str, list] = {}
        for f, k in files.items():
            if f not in have:
                kinds.setdefault(k, []).append(f)
        size = {k: sum(self.source.size_of(f) or 0 for f in v) for k, v in kinds.items()}
        self.say(f"   {len(pieces)} items, {len({d for _i, d, _l in looks})} looks")
        for k, v in sorted(kinds.items()):
            self.say(f"   {k:8} {len(v):5} files {size[k] / 1048576:7.1f} MB")
        if have:
            self.say(f"   {len(have)} file(s) your client already has where its path tables say")
        if aliases:
            self.say(f"   {len(aliases)} file(s) also where the client looks for them (a texture beside the model that "
                     "wears it, a model in a sub-folder)")
        if unreadable:
            self.say(f"!  {len(unreadable)} model(s) aren't readable from your retail install - their looks miss a part:")
            for fdid, why in unreadable[:8]:
                self.say(f"     FileDataID {fdid}: {why}")
        lit = {d: [gl.fdid for gl in gls if gl.fdid in files] for d, gls in glowing.items()}
        lit = {d: fs for d, fs in lit.items() if fs}
        drawn = {gl.fdid for gls in glowing.values() for gl in gls if not gl.skip and gl.fdid in files}
        if lit:
            every = {f for fs in lit.values() for f in fs}
            self.say(f"   {len(lit)} look(s) have a retail item glow: {len(every)} glow model(s) with their files, "
                     f"{len(drawn)} of them drawn by {edition.CLIENT_NAME}")
            skipped = {gl.fdid: gl.skip for gls in glowing.values() for gl in gls
                       if gl.fdid in every and gl.fdid not in drawn}
            why: dict[str, int] = {}
            for reason in skipped.values():
                why[reason] = why.get(reason, 0) + 1
            if why:
                self.say(f"   in the patch, not drawn yet ({edition.CLIENT_NAME} doesn't take them): " +
                         "; ".join(f"{n} {w}" for w, n in sorted(why.items(), key=lambda t: -t[1])))
            if moved:
                self.say(f"   {moved} glow file(s) under a retroport\\ folder: the client has 3.3.5's own file at the retail "
                         "path (its spells and enchants keep it)")
        if unlit:
            self.say(f"!  {unlit} look(s) have a retail item glow, left out: retail's glow tables aren't ones the client reads")
        unnamed = [f for f in files if f not in names and f not in have]
        if unnamed:
            self.say(f"   {len(unnamed)} file(s) the listfile doesn't name: put beside their model as wxl_<id>")
        ship = {f: paths[f] for f in files if f not in have}
        summary = {"files": len(ship), "mb": round(sum(size.values()) / 1048576, 1), "aliases": len(aliases),
                   "unreadable": len(unreadable), "glows": len(lit), "glow_models": len({f for fs in lit.values() for f in fs}),
                   "glows_drawn": len(drawn)}
        return pieces, Files(ship, files, paths, aliases, base, g, [d for _i, d, _l in looks], glows=lit), summary

    def pack(self, patch: str, tables: dict, files: Files, pieces: list, record: dict) -> None:
        """The patch: what made it, the tables, the path tables (the client's with the new files'
        rows), the files, then each texture's other path."""
        model_rows = dict(files.base.get("model") or {})
        texture_rows = dict(files.base.get("texture") or {})
        for f, p in files.paths.items():
            if files.kinds[f] != "sound":            # the client opens sounds by name (SoundEntries)
                (texture_rows if files.kinds[f] == "texture" else model_rows).setdefault(f, p)
        w = RP.PatchWriter(patch, compress=self.compress)
        try:
            w.add(RP.MANIFEST, json.dumps({"by": "Retroport Workbench (retail direct)", "time": record["time"],
                                           "build": record["build"], "looks": record["looks"],
                                           "entries": sorted(p.entry for p in pieces),
                                           "mounts": [r.mount for r in files.rides]}, indent=1).encode())
            for name, data in tables.items():
                w.add(f"DBFilesClient\\{name}.db2", data)
            for name, data in files.dbc.items():
                w.add(f"DBFilesClient\\{name}.dbc", data)
            for path, data in sorted(files.made.items()):
                w.add(path, data)
            w.add(RP.MODEL_PATHS, RP.write_paths(model_rows))
            w.add(RP.TEXTURE_PATHS, RP.write_paths(texture_rows))
            missing = 0
            for n, (fdid, path) in enumerate(sorted(files.ship.items(), key=lambda t: t[1])):
                if n % 200 == 0:
                    self._step("pack")
                data, _why = self.source.try_read(fdid)
                if not data:
                    missing += 1
                    continue
                w.add(path, data)
            for alias, f in files.aliases:
                if not w.alias(alias, files.paths[f]):
                    data, _why = self.source.try_read(f)
                    if data:
                        w.add(alias, data)
            held = {n.lower() for n in w.names}
            w.close()
        except BaseException:
            w.abandon()
            raise
        size = os.path.getsize(patch)
        self.say(f"   wrote {patch} ({_size(size)}" + (f", {_size(w.raw)} before compressing" if size < w.raw else "") +
                 (", MPQ v2: past 4 GB" if w.v2 else "") + f"): {len(tables)} tables, the path "
                 f"tables ({len(model_rows):,} models, {len(texture_rows):,} textures), {len(files.ship) - missing} files")
        if missing:
            self.say(f"!  {missing} file(s) couldn't be read from your retail install")
        self.check(files, held)

    def check(self, files: Files, held: set[str]) -> int:
        """Each file the client will open by name for each look, looked for in the patch and the
        client as the patch finds it; how many aren't anywhere (each said)."""
        from ..mpq import ClientData
        cd = ClientData(self.client)
        bad = []
        try:
            cd.sources = self.without_own(cd.sources)
            for d in files.displays or []:
                for what, path in RP.lookups(files.graph, d, files.paths):
                    if not path or (path.lower() not in held and not cd.exists(path)):
                        bad.append((d, what, path))
            for d, models in files.glows.items():     # a glow: its model where the path table says, skin 0 beside it
                for f in models:
                    path = files.paths.get(f, "")
                    for what, want in ((f"glow model {f}", path), (f"skin 0 of glow model {f}", RP.skin_name(path, 0))):
                        if not path or (want.lower() not in held and not cd.exists(want)):
                            bad.append((d, what, want if path else ""))
            for r in files.rides:                    # a mount: its model, its skins beside it, its icon
                model = r.model_path[:-4] + ".m2"
                wanted = [("model", model), ("skin", model[:-3] + "00.skin")]
                wanted += [("skin texture", p) for p in MT.texture_names(r.model_path, r.retail["textures"])[1]]
                for what, path in wanted:
                    if path.lower() not in held and not cd.exists(path):
                        bad.append((f"mount {r.name}", what, path))
        finally:
            cd.close()
        if bad:
            self.say(f"!  {len(bad)} file(s) the client will look for aren't in the patch or your client - those parts won't show:")
            for d, what, path in bad[:12]:
                self.say(f"     {d if isinstance(d, str) else f'display {d}'}: {what}: " +
                         (path or "has no path the client can find"))
        else:
            self.say("   checked: every file the client opens for these looks is where it will look")
        return len(bad)

    def write_sql(self, pieces: list[RP.Piece], groups: dict | None = None) -> str:
        """The item SQL: each piece's row, then its stats from the Stats step (``groups``: each look's
        basket set, ``itemstats.groups_of`` - a set's own values)."""
        ids = self._ids()
        owned = [tuple(p) for p in ids.get("owned") or []]
        path = os.path.join(self.work, "out", "sql", SQL_NAME)
        if not pieces and not owned:                 # mounts only: no item SQL to apply
            if os.path.isfile(path):
                os.remove(path)
            return ""
        text = RP.item_sql(pieces, owned, self.retail_build(), time.strftime("%Y-%m-%d %H:%M"))
        edits = IS.load(self.data_dir)
        stats = []
        for p in pieces:
            row = dict(zip(RP.COLUMNS, p.values()))
            stats += IS.updates(edits, {"item": {p.look_key or str(p.display): p.entry}}, {p.entry: row}, {}, groups=groups)
        if stats:
            text += f"\n-- Retroport Workbench, the Stats step: levels, stats, armor, damage, sockets ({len(stats)} items)\n" + \
                    "\n".join(stats) + "\n"
        if edits.get("sets"):
            self.say("   (item sets from the Stats step need ItemSet.dbc rows, which Install doesn't make yet)")
        with open(path + ".part", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(path + ".part", path)
        ids["owned"] = sorted(set(owned) | {(p.entry, p.shown) for p in pieces})
        self._save_ids(ids)
        self.say(f"   wrote {path} ({len(pieces)} items" + (f", {len(stats)} with stats" if stats else "") + ")")
        return path

    def install(self, patch: str, items: list[dict], sql: str, mounts: list | None = None) -> bool:
        if self.job:
            self.job.step = "install"
        if J.wow_running():
            self.say("!! close World of Warcraft first")
            return False
        data = self.cfg.client_data
        name = self.patch_name
        dest = os.path.join(data, name)
        folder = self.as_folder
        if os.path.exists(dest) and not _made_here(dest) and not (os.path.isdir(dest) and not os.listdir(dest)):
            self.say(f"!! {dest} is another tool's patch - retail direct won't replace it")
            return False
        # an earlier install of this route at the other letter (patch-T, before the client read every
        # archive's path tables): taken out, kept in the backup (Undo puts it back)
        earlier = [n for n in RP.OWN_PATCHES if n.lower() != name.lower() and _made_here(os.path.join(data, n))]
        stamp = base = time.strftime("%Y%m%d-%H%M%S")
        n = 2
        while os.path.exists(os.path.join(self.work, "backups", stamp)):     # two installs in one second
            stamp, n = f"{base}-{n}", n + 1
        backup = os.path.join(self.work, "backups", stamp)
        os.makedirs(os.path.join(backup, "client"), exist_ok=True)
        record = {"time": stamp, "client": [], "server": [], "added": [], "by": "retroport workbench (retail direct)",
                  "basket": items, "data": data, "sql": sql, "mounts": mounts or []}
        self.say(f"Backing up and installing (backup: {backup})")
        for n in earlier:
            if os.path.isdir(os.path.join(data, n)):     # this route's folder at the other letter: kept as it is
                continue
            shutil.copy2(os.path.join(data, n), os.path.join(backup, "client", n))
            record["client"].append(n)
            os.remove(os.path.join(data, n))
            self.say(f"   took out {n} (this route's, from before) - its items are in {name} now")
        if folder:
            if not self._install_folder(patch, dest, backup, record):
                return False
        else:
            if os.path.isdir(dest):                  # an install into the folder before: it goes, the packed patch in its place
                shutil.copytree(dest, os.path.join(backup, "client", name))
                record["client"].append(name)
                shutil.rmtree(dest)
            elif os.path.exists(dest):
                shutil.copy2(dest, os.path.join(backup, "client", name))
                record["client"].append(name)
                os.remove(dest)                      # never write through a hard link into another client
            else:
                record["added"].append(dest)
            shutil.copy2(patch, dest)
            self.say(f"   installed {name}")
        built = self.mount_built
        carried: set[str] = set()                    # the patch's tables whose rows are in a copy above it too
        if built is not None and mounts:
            try:                                     # the mount items' bag icons: in an older item patch, say
                if MP.place_item_rows(self.client, name, built.rides, built.item_ids, backup, record, self.say):
                    carried.add(f"DBFilesClient\\{MT.ITEM_TABLE}.dbc")
            except Exception as e:                   # the record is still saved: Undo works
                self.say(f"!! the mount items' icons: {type(e).__name__}: {e}")
            try:                                     # the mounts' rows in a folder patch's copies above (patch-S)
                MP.place_top_rows(built.tops, backup, record, self.say)
            except Exception as e:
                self.say(f"!! the mounts' rows above {name}: {type(e).__name__}: {e}")
            carried |= {f"DBFilesClient\\{t}.dbc" for top in (record.get("top_rows") or {}).values()
                        for t in top.get("tables") or {}}
        self.check_shadowed(name, carried)
        cache = os.path.join(os.path.dirname(data.rstrip("\\/")), "Cache")
        if os.path.isdir(cache):
            shutil.rmtree(cache, ignore_errors=True)
            self.say("   cleared the client's Cache folder")
        J.save_json(os.path.join(backup, "install.json"), record)
        gone = self.prune_backups()
        if gone:
            self.say(f"   took out {len(gone)} older backup(s) - Install keeps the last {KEEP_BACKUPS} (Undo goes back "
                     "through them)")
        self.say("Installed. Apply the SQL to your world database, restart the worldserver, then log in "
                 f"with {edition.CLIENT_NAME}:")
        for p in self.sql_files():
            self.say(f"   {p}")
        return True

    def _install_folder(self, patch: str, dest: str, backup: str, record: dict) -> bool:
        """The build's patch into ``dest`` as a folder MPQ (``as_folder``): only the files that changed copied in,
        the ones this route dropped taken out (``foldersync``, package "retail-direct"), each replaced or removed
        file kept in the backup's ``folder\\`` for Undo. A packed patch of this route standing at ``dest`` goes
        into the backup first (the folder takes its name)."""
        from .. import foldersync as FS
        name = os.path.basename(dest)
        packed = os.path.isfile(dest)
        if packed:                                   # Undo takes the folder out and puts this back (record's client)
            shutil.copy2(dest, os.path.join(backup, "client", name))
            record["client"].append(name)
            os.remove(dest)
            self.say(f"   took out the packed {name} - a folder {name} takes its place")
        made = not packed and not os.path.isdir(dest)
        r = FS.sync(patch, dest, "retail-direct", backup=os.path.join(backup, "folder"))
        if made:
            record["added"].append(dest)             # Undo takes the whole folder out
        record["folder"] = {"path": dest, "added": r.added + ([r.manifest_added] if r.manifest_added else []),
                            "changed": r.changed, "removed": r.removed}
        self.say(f"   installed {name} as a folder: {len(r.added)} added, {len(r.changed)} changed, {len(r.removed)} taken "
                 f"out, {r.unchanged} as they were ({r.bytes_copied / 1048576:.1f} MB copied)")
        for f in r.left[:6]:
            self.say(f"!  {name}\\{f}: changed since the last install - left as it is")
        return True

    def client_check(self) -> bool:
        """The installed patch's models as the client reads them in play, natively: the client run
        in its model check mode (WXL_RETAIL_MODEL_CHECK, retroport-native's x64_native_model_check.py) on
        the patch's .m2 files - a window opens and closes by itself, about a second a model. Each model
        is read by the native loader and by the converter and the two compared: "same" or "DIFFERS"
        (it draws, but not as retail has it) or not read at all (the client refuses it: play converts
        it on the spot - a freeze of a few hundred ms - or leaves it out). The client's logs are put
        back as they were; the result goes in the build record and the log."""
        rec = self.last_install()
        if not rec:
            self.say("!! Install first: the check reads the models your client has")
            return False
        if J.wow_running():
            self.say("!! close World of Warcraft first")
            return False
        data = rec.get("data") or self.cfg.client_data
        name = self.patch_name
        patch = os.path.join(data, name)
        if not os.path.exists(patch):
            self.say(f"!! {patch} isn't there - Install first")
            return False
        listed = self.installed_files(patch)
        models = sorted({f.strip() for f in listed if f.strip().lower().endswith(".m2")}, key=str.lower)
        if not models:
            self.say(f"   {name} holds no models to check")
            return True
        client = os.path.dirname(data.rstrip("\\/"))
        work = os.path.join(self.work, "client-check")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        with open(os.path.join(work, "models.txt"), "w", encoding="latin-1", newline="\r\n") as fh:
            fh.write("\n".join(models) + "\n")
        logs = os.path.join(client, "Logs")
        kept = os.path.join(work, "logs-before")
        os.makedirs(kept)
        for n in os.listdir(logs) if os.path.isdir(logs) else []:
            if n.lower().endswith(".log"):
                shutil.copy2(os.path.join(logs, n), kept)
        errors = os.path.join(client, "Errors")
        crashes = len([n for n in os.listdir(errors) if n.endswith("Crash.txt")]) if os.path.isdir(errors) else 0
        env = {k: v for k, v in os.environ.items() if k not in ("WXL_PRECONVERT", "WXL_PRECONVERT_CHECK")}
        env.update({"WXL_RETAIL_MODEL_CHECK": work, "WXL_LOG_FLUSH": "1", "WXL_NATIVE_RETAIL_MODELS": "1"})
        timeout = 60 + 3 * len(models)
        self.say(f"Checking {len(models)} model(s) of {name} in the client (a window opens and closes by itself; "
                 f"up to {timeout // 60 + 1} min)")
        started = time.time()
        import subprocess
        proc = subprocess.Popen([os.path.join(client, edition.CLIENT_EXE), "-windowed"], cwd=client, env=env)
        try:
            while proc.poll() is None:
                if self.job and self.job.state == "stopped":
                    proc.kill()
                    raise Stopped()
                if time.time() - started > timeout:
                    proc.kill()
                    break
                time.sleep(0.5)
            proc.wait()
        finally:
            for n in os.listdir(kept):
                shutil.copy2(os.path.join(kept, n), logs)
            shutil.rmtree(kept, ignore_errors=True)
        after = len([n for n in os.listdir(errors) if n.endswith("Crash.txt")]) if os.path.isdir(errors) else 0
        report = os.path.join(work, "check.txt")
        if not os.path.isfile(report):
            self.say(f"!! the client wrote no check ({time.time() - started:.0f} s" +
                     (f", {after - crashes} new crash report(s) in {errors}" if after > crashes else "") +
                     ") - an older client has no check mode")
            return False
        results = []
        with open(report, encoding="latin-1") as fh:
            for line in fh:
                key, _tab, result = line.rstrip("\r\n").partition("\t")
                if key:
                    results.append((key, result))
        same = [k for k, r in results if r.startswith("same")]
        differs = [(k, r) for k, r in results if r.startswith("DIFFERS")]
        failed = [(k, r) for k, r in results if not r.startswith(("same", "DIFFERS"))]
        self.say(f"   {len(same)} of {len(results)} read natively as retail has them, {len(differs)} differ, "
                 f"{len(failed)} not read ({time.time() - started:.0f} s)" +
                 (f"; {after - crashes} new crash report(s) in {errors}" if after > crashes else ""))
        for k, r in failed[:12]:
            self.say(f"!    {k}: {r}")
        for k, r in differs[:6]:
            self.say(f"     {k}: {r}")
        b = self.built_record()
        if b:
            b.setdefault("summary", {})["client_check"] = {
                "time": time.strftime("%Y%m%d-%H%M%S"), "models": len(results), "same": len(same),
                "differs": [k for k, _ in differs], "failed": [k for k, _ in failed]}
            J.save_json(os.path.join(self.work, "out", "build.json"), b)
        return after == crashes                      # what it found is in the notes; a crash fails the job

    def write_view_list(self, files: Files) -> str:
        """``out\\view-models.txt``: each model of the build where the client looks for it, with the
        textures it wears - an item model its own (type 2) and its per-model materials' types (3, 4,
        24 ...: ``Graph.worn``), a mount its three skins (11-13) - as the client's login-screen model
        viewer reads its list (retroport-native tools\\x64_model_view.py --list): the patch's look
        checked without logging in."""
        lines, seen = [], set()
        g = files.graph
        for d in files.displays or []:
            if g is None:
                break
            for model, wears in g.worn(d):
                mp = files.paths.get(model, "")
                look = RP.model_look(mp) if mp.endswith(".m2") else ""
                textures = ";".join(f"{t}={files.paths[f]}" for t, f in sorted(wears.items()) if files.paths.get(f))
                if look and textures and look not in seen:
                    seen.add(look)
                    lines.append(f"{look}\t-35\t-1\t{textures}")
        for r in files.rides or []:
            model = r.model_path[:-4] + ".m2" if r.model_path.lower().endswith(".mdx") else r.model_path
            if model in seen:
                continue
            seen.add(model)
            folder = model.rsplit("\\", 1)[0]
            names = MT.texture_names(model, r.retail.get("textures") or {})[0]
            skins = ";".join(f"{MT.SKIN_TYPES[i]}={folder}\\{n}.blp" for i, n in enumerate(names) if n)
            lines.append(f"{model}\t-35\t-1\t{skins}")
        path = os.path.join(self.work, "out", "view-models.txt")
        with open(path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
        return path

    def check_shadowed(self, name: str, carried: set[str] | frozenset = frozenset()) -> list[tuple[str, str]]:
        """The files of the installed patch the client takes from an archive above it instead (each
        such archive named once, with a few of its files) - a whole table another tool put higher
        up hides this patch's rows. The path tables count only for a client that reads the top copy
        alone; one that reads them all (``retailpack.merges_path_tables``) finds this patch's too.
        ``carried``: tables whose rows Install put in the copy above as well (the mounts')."""
        from ..mpq import ClientData
        data = self.cfg.client_data
        merges = RP.merges_path_tables(self.client) is not False
        skip = {RP.MODEL_PATHS.lower(), RP.TEXTURE_PATHS.lower(), RP.MANIFEST.lower()} if merges else {RP.MANIFEST.lower()}
        skip |= {f.lower() for f in carried}
        try:
            listed = self.installed_files(os.path.join(data, name))
            cd = ClientData(self.client, top=name)
        except Exception as e:
            self.say(f"!  couldn't check what stands above {name}: {type(e).__name__}: {e}")
            return []
        hidden = []
        try:
            for f in listed:
                f = f.strip()
                if not f or f.lower() in skip or f.startswith("("):
                    continue
                by = cd.shadowed_by(f)
                if by:
                    hidden.append((f, by))
        finally:
            cd.close()
        if hidden:
            by_archive: dict[str, list[str]] = {}
            for f, by in hidden:
                by_archive.setdefault(by, []).append(f)
            self.say(f"!  {len(hidden)} file(s) of {name} are hidden by an archive above it - the client reads theirs:")
            for by, fs in by_archive.items():
                self.say(f"     {by}: " + ", ".join(fs[:4]) + (f" and {len(fs) - 4} more" if len(fs) > 4 else ""))
        else:
            self.say(f"   checked: nothing above {name} hides its files")
        return hidden

    def undo(self) -> bool:
        rec = self.last_install()
        if not rec:
            self.say("there is no install to undo")
            return False
        if J.wow_running():
            self.say("!! close World of Warcraft first")
            return False
        backup, data = rec["backup"], rec.get("data") or self.cfg.client_data
        made = {os.path.normcase(p) for p in rec.get("added", [])}
        fold = rec.get("folder")
        if fold and os.path.normcase(fold["path"]) not in made and os.path.isdir(fold["path"]):
            from .. import foldersync as FS          # a sync into a folder that was there: its files put back
            FS.restore(fold["path"], os.path.join(backup, "folder"), fold.get("added") or [])
            self.say(f"   client: put {os.path.basename(fold['path'])}'s files back as they were "
                     f"({len(fold.get('changed') or []) + len(fold.get('removed') or [])} restored, "
                     f"{len(fold.get('added') or [])} taken out)")
        for n in rec.get("client", []):
            fp = (rec.get("item_rows") or {}).get(n)
            if fp and os.path.isfile(os.path.join(data, n)) and MP._fingerprint(os.path.join(data, n)) != fp:
                self.say(f"   client: {n} changed after this install (another one replaced it) - left as it is")
                continue
            J.remove_any(os.path.join(data, n))
            kept = os.path.join(backup, "client", n)
            if os.path.isdir(kept):                  # a folder MPQ an install of the packed one took out
                shutil.copytree(kept, os.path.join(data, n))
            else:
                shutil.copy2(kept, os.path.join(data, n))
            self.say(f"   client: put back {n}")
        for p in rec.get("added", []):
            J.remove_any(p)
            self.say(f"   client: removed {p}")
        if rec.get("top_rows"):                      # the mounts' rows in a folder patch above (patch-S)
            MP.undo_top_rows(rec, backup, self.say)
        os.replace(os.path.join(backup, "install.json"), os.path.join(backup, "install.json.undone"))
        self.say(f"Undone. Clear the client's Cache folder; the SQL rows stay (without the patch {edition.CLIENT_NAME} "
                 "draws them without a model).")
        return True

    # -- the entries this route gave ----------------------------------------------
    def _ids(self) -> dict:
        got = J.load_json(os.path.join(self.work, "ids.json"), {}) or {}
        return {"spare": {str(k): int(v) for k, v in (got.get("spare") or {}).items()},
                "owned": [tuple(int(x) for x in p) for p in got.get("owned") or []]}

    def _save_ids(self, ids: dict) -> None:
        J.save_json(os.path.join(self.work, "ids.json"), {"spare": ids["spare"], "owned": [list(p) for p in ids["owned"]]})
