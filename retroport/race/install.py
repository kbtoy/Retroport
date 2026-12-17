"""Install a `race` package into a client folder patch (and the server's DBC folder) safely.

Nothing customized is ever overwritten:

* A DBC/UI file the package *modified* (it has a recorded base) is only installed while
  the file the client loads today is still the exact file the package was built on. If
  you changed it since (a new creature in CreatureDisplayInfo, your own CharacterCreate
  edits, ...), the install stops and says so: rebuild the package (`race ... --reuse
  --replace`) and it is rebuilt on your current copy, keeping your changes.
* A race file (model/texture) only replaces a different copy in the race's own folders
  (``Character\\<Race>\\``, its select scene's ``Interface\\Glues\\Models\\UI_<Race>\\``), or
  one of the race's own helmet models (``Item\\ObjectComponents\\Head\\*_<prefix>M.m2``,
  ``F``, and their skins and animations; the prefix is the race's own, e.g. ``Kt``).
* Every file that is replaced, and (with ``clean``) every leftover file in the race's
  folder - or among its helmets, or that an earlier install of the package added and left
  untouched since - that the package doesn't contain, is copied to
  ``<package>\\backups\\<time>\\`` first; a receipt in ``<package>\\installs\\`` lets
  ``uninstall`` put everything back.

Plan first (dry run is the default), then apply.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time

from pydantic import BaseModel

from ..mpq import ClientData
from ..safeio import write_verified
from .build import sha256
from .helmets import HEAD


def _helmet_file(prefix: str) -> re.Pattern | None:
    """Matches a client-relative path of one of the race's own helmet files."""
    if not prefix:
        return None
    return re.compile(re.escape(HEAD.lower()) + r"[^\\]+_" + re.escape(prefix.lower())
                      + r"[mf](?:\.m2|\d\d\.skin|\d{4}-\d\d\.anim)$")


def _race_folders(race: str) -> list[str]:
    """The client folders that are the race's own: its character's and its select scene's."""
    return [f"Character\\{race}\\", f"Interface\\Glues\\Models\\UI_{race}\\"]


def _race_file(rel: str, race: str, helmet: re.Pattern | None) -> bool:
    low = rel.lower()
    return any(low.startswith(f.lower()) for f in _race_folders(race)) or bool(helmet and helmet.match(low))


def _owned(rel: str, owns: list[str]) -> bool:
    """A file a glue package owns: one of its files (``owns`` entry) or in one of its folders
    (an entry ending in a backslash)."""
    low = rel.lower()
    return any(low.startswith(o) if o.endswith("\\") else low == o for o in owns)


def _manifest(package: str) -> dict:
    """A race package's race.json, or another package's package.json (``owns``: the client paths
    whose files are its own, in place of a race's folder and helmets)."""
    for name in ("race.json", "package.json"):
        path = os.path.join(package, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
    raise ValueError(f"{package} is not a retroport package (no race.json or package.json)")


class Action(BaseModel):
    kind: str            # add | replace | same | stale | conflict | leftover
    rel: str             # package-relative path (client/... or server/dbc/...)
    target: str
    detail: str = ""
    expected_sha256: str | None = None   # target state observed while the plan was made


class InstallPlan(BaseModel):
    package: str
    race: str
    actions: list[Action] = []
    # package path -> the higher patch the client loads it from instead (installing still puts the
    # package's copy in its patch; the higher one has to be rebuilt on top of it to show it)
    shadowed: dict[str, str] = {}

    @property
    def blocked(self) -> list[Action]:
        return [a for a in self.actions if a.kind in ("stale", "conflict")]

    def count(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.actions:
            out[a.kind] = out.get(a.kind, 0) + 1
        return out


def _read(path: str) -> bytes | None:
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def _is_inside(path: str, parent: str) -> bool:
    path, parent = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(parent))
    return path.startswith(parent.rstrip("\\/") + os.sep)


def _added_earlier(package: str) -> dict[str, str]:
    """Every file an earlier install of this package added (its receipts), with the SHA-256 the
    last install that wrote it left there."""
    added, last = set(), {}
    folder = os.path.join(package, "installs")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                receipt = json.load(fh)
        except (OSError, ValueError):
            continue
        # one receipt may write a path F:/x\y, the next F:\x\y
        for item in receipt.get("added", []):
            added.add(os.path.normpath(item["target"]))
            last[os.path.normpath(item["target"])] = item["sha256"]
        for item in receipt.get("replaced", []):
            last[os.path.normpath(item["target"])] = item["sha256"]
    return {t: last[t] for t in added}


def plan_install(package: str, client_dir: str | None, patch: str = "patch-H.MPQ",
                 server_dbc_dir: str | None = None, clean: bool = False) -> InstallPlan:
    meta = _manifest(package)
    bases: dict[str, dict] = meta.get("bases", {})
    race = meta.get("race", "")
    owned_paths = meta.get("owns", [])
    owns = [o.lower() for o in owned_paths]
    helmet = _helmet_file(meta.get("helmet_prefix", ""))

    def own(rel: str) -> bool:
        # a race's folders and helmets, and the files it lists as its own (its racials' icons)
        return (race and _race_file(rel, race, helmet)) or _owned(rel, owns)

    plan = InstallPlan(package=package, race=race or meta.get("name", ""))
    if client_dir:
        root = os.path.join(client_dir, "Data", patch)
        if not os.path.isdir(root):
            raise ValueError(f"{root} is not a folder patch - install copies files into an unpacked "
                             "(folder) patch such as Data\\patch-H.MPQ")
        client = ClientData(client_dir, top=patch)
        pkg_client = os.path.join(package, "client")
        in_package = set()
        for dirpath, _dirs, files in os.walk(pkg_client):
            for f in files:
                src = os.path.join(dirpath, f)
                rel = os.path.relpath(src, pkg_client)
                in_package.add(os.path.normcase(rel))
                key = "client/" + rel.replace("\\", "/")
                target = os.path.join(root, rel)
                if (higher := client.shadowed_by(rel)) is not None:
                    plan.shadowed[key] = higher
                new, cur = _read(src), _read(target)
                if cur is not None and cur == new:
                    plan.actions.append(Action(kind="same", rel=key, target=target))
                    continue
                if key in bases:
                    hit = client.find(rel)
                    now = sha256(hit[1]) if hit else None
                    if now != bases[key]["sha256"]:
                        where = hit[0] if hit else "nowhere"
                        plan.actions.append(Action(kind="stale", rel=key, target=target, detail=(
                            f"the copy your client loads ({where}) changed since the build - rebuild the "
                            "package so it includes your changes")))
                        continue
                if cur is None:
                    plan.actions.append(Action(kind="add", rel=key, target=target))
                elif cur == new:
                    plan.actions.append(Action(kind="same", rel=key, target=target))
                elif key in bases or own(rel):
                    plan.actions.append(Action(kind="replace", rel=key, target=target,
                                               detail="built on this copy" if key in bases else "package file",
                                               expected_sha256=sha256(cur)))
                else:
                    plan.actions.append(Action(kind="conflict", rel=key, target=target,
                                               detail="a different file already exists here"))
        leftovers = []
        folders = [os.path.join(root, *f.rstrip("\\").split("\\")) for f in _race_folders(race)] if race else \
            [os.path.join(root, *o.rstrip("\\").split("\\")) for o in owned_paths if o.endswith("\\")]
        for folder in folders:
            if os.path.isdir(folder):
                for dirpath, _dirs, files in os.walk(folder):
                    leftovers += [os.path.join(dirpath, f) for f in files]
        head_dir = os.path.join(root, *HEAD.rstrip("\\").split("\\"))
        if helmet and os.path.isdir(head_dir):
            leftovers += [os.path.join(head_dir, f) for f in sorted(os.listdir(head_dir))
                          if helmet.match(os.path.join(HEAD, f).lower())]
        # anything an earlier install of this package added, as it left it, that the package no
        # longer holds (the waist textures of earlier builds)
        leftovers += [t for t, sha in _added_earlier(package).items()
                      if _is_inside(t, root) and (data := _read(t)) is not None and sha256(data) == sha]
        seen = set()
        for target in leftovers:
            rel = os.path.relpath(target, root)
            if os.path.normcase(rel) not in in_package and os.path.normcase(rel) not in seen:
                seen.add(os.path.normcase(rel))
                current = _read(target)
                if current is not None:
                    plan.actions.append(Action(
                        kind="leftover", rel="client/" + rel.replace("\\", "/"), target=target,
                        detail="moved to the backup" if clean else "not in the package (use --clean to move it out)",
                        expected_sha256=sha256(current)))
    if server_dbc_dir:
        pkg_server = os.path.join(package, "server", "dbc")
        for f in sorted(os.listdir(pkg_server)) if os.path.isdir(pkg_server) else []:
            key, target = f"server/dbc/{f}", os.path.join(server_dbc_dir, f)
            new, cur = _read(os.path.join(pkg_server, f)), _read(target)
            base = bases.get(key)
            if cur is not None and cur == new:
                plan.actions.append(Action(kind="same", rel=key, target=target))
            elif base and (cur is None or sha256(cur) != base["sha256"]):
                plan.actions.append(Action(kind="stale", rel=key, target=target,
                                           detail="the server's copy changed since the build - rebuild the package"))
            elif cur is None:
                plan.actions.append(Action(kind="add", rel=key, target=target))
            elif cur == new:
                plan.actions.append(Action(kind="same", rel=key, target=target))
            else:
                plan.actions.append(Action(kind="replace", rel=key, target=target, detail="built on this copy",
                                           expected_sha256=sha256(cur)))
    return plan


def apply_install(plan: InstallPlan, clean: bool = False) -> str:
    """Apply a dry-run plan with target revalidation, backups, and rollback on failure."""
    if plan.blocked:
        raise ValueError(f"{len(plan.blocked)} file(s) block the install, e.g. {plan.blocked[0].rel}: "
                         f"{plan.blocked[0].detail}")
    stamp = base = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while os.path.exists(os.path.join(plan.package, "installs", f"{stamp}.json")) or \
            os.path.exists(os.path.join(plan.package, "backups", stamp)):
        n += 1
        stamp = f"{base}-{n}"
    backup = os.path.join(plan.package, "backups", stamp)
    receipt_path = os.path.join(plan.package, "installs", f"{stamp}.json")
    receipt = {"package": plan.package, "backup": backup, "added": [], "replaced": [], "moved": []}

    mutations = [a for a in plan.actions if a.kind in ("add", "replace") or (a.kind == "leftover" and clean)]
    source_data: dict[str, bytes] = {}
    for action in mutations:
        if os.path.lexists(action.target) and (os.path.islink(action.target) or not os.path.isfile(action.target)):
            raise ValueError(f"{action.target} is not a regular file; refusing to replace or remove it")
        current = _read(action.target)
        if action.expected_sha256 is None:
            if current is not None:
                raise ValueError(f"{action.target} appeared after the install plan was made; create a new plan")
        elif current is None or sha256(current) != action.expected_sha256:
            raise ValueError(f"{action.target} changed after the install plan was made; create a new plan")
        if action.kind in ("add", "replace"):
            src = os.path.join(plan.package, *action.rel.split("/"))
            data = _read(src)
            if data is None:
                raise OSError(f"package file disappeared before install: {src}")
            source_data[action.rel] = data

    backed_up: dict[str, str] = {}
    backup_actions = [a for a in mutations if a.kind == "replace" or a.kind == "leftover"]
    try:
        for action in backup_actions:
            dst = os.path.join(backup, *action.rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(action.target, dst)
            backup_data = _read(dst)
            if backup_data is None or sha256(backup_data) != action.expected_sha256:
                raise ValueError(f"{action.target} changed while its backup was being made")
            backed_up[action.rel] = dst
    except BaseException:
        shutil.rmtree(backup, ignore_errors=True)
        raise

    applied: list[Action] = []
    moved: list[Action] = []
    try:
        for action in mutations:
            current = _read(action.target)
            if action.expected_sha256 is None:
                if current is not None:
                    raise ValueError(f"{action.target} appeared during installation; stopping")
            elif current is None or sha256(current) != action.expected_sha256:
                raise ValueError(f"{action.target} changed during installation; stopping")
            if action.kind in ("add", "replace"):
                data = source_data[action.rel]
                write_verified(action.target, data)
                applied.append(action)
                receipt["added" if action.kind == "add" else "replaced"].append(
                    {"target": action.target, "sha256": sha256(data),
                     "backup": None if action.kind == "add" else backed_up[action.rel]})
            elif action.kind == "leftover":
                os.remove(action.target)
                moved.append(action)
                receipt["moved"].append({"target": action.target, "backup": backed_up[action.rel]})
        write_verified(receipt_path, json.dumps(receipt, indent=1).encode("utf-8"))
    except BaseException as exc:
        rollback_errors: list[str] = []
        for action in reversed(moved):
            try:
                write_verified(action.target, _read(backed_up[action.rel]))
            except Exception as rollback_exc:
                rollback_errors.append(f"{action.target}: {rollback_exc}")
        for action in reversed(applied):
            try:
                if action.kind == "add":
                    if os.path.isfile(action.target):
                        os.remove(action.target)
                else:
                    write_verified(action.target, _read(backed_up[action.rel]))
            except Exception as rollback_exc:
                rollback_errors.append(f"{action.target}: {rollback_exc}")
        if os.path.exists(receipt_path):
            try:
                os.remove(receipt_path)
            except OSError as rollback_exc:
                rollback_errors.append(f"{receipt_path}: {rollback_exc}")
        if rollback_errors:
            raise OSError(f"install failed ({exc}); rollback incomplete; backups retained at {backup}: "
                          + "; ".join(rollback_errors)) from exc
        shutil.rmtree(backup, ignore_errors=True)
        raise
    return receipt_path


def uninstall(receipt_path: str) -> dict[str, int]:
    """Undo an install without overwriting later edits; roll back if undo itself fails."""
    with open(receipt_path, encoding="utf-8") as fh:
        receipt = json.load(fh)

    added = receipt["added"]
    replaced = receipt["replaced"]
    moved = receipt["moved"]
    before: dict[str, bytes | None] = {}

    # Validate every live target and load every backup before changing anything.
    for item in added + replaced:
        target = item["target"]
        if os.path.lexists(target) and (os.path.islink(target) or not os.path.isfile(target)):
            raise ValueError(f"{target} is no longer a regular file; not undoing")
        current = _read(target)
        if current is not None and sha256(current) != item["sha256"]:
            raise ValueError(f"{target} changed after the install; not undoing (restore it by hand "
                             f"from {receipt['backup']})")
        before[target] = current
    for item in moved:
        target = item["target"]
        if os.path.lexists(target):
            raise ValueError(f"{target} reappeared after the install; not undoing over that file")
        before[target] = None

    restore_data: dict[str, bytes] = {}
    for item in replaced + moved:
        data = _read(item["backup"])
        if data is None:
            raise OSError(f"install backup is missing: {item['backup']}")
        restore_data[item["target"]] = data

    try:
        for item in replaced + moved:
            write_verified(item["target"], restore_data[item["target"]])
        for item in added:
            if os.path.isfile(item["target"]):
                os.remove(item["target"])
    except BaseException as exc:
        rollback_errors: list[str] = []
        for item in added + replaced:
            target = item["target"]
            try:
                original = before[target]
                if original is None:
                    if os.path.isfile(target):
                        os.remove(target)
                else:
                    write_verified(target, original)
            except Exception as rollback_exc:
                rollback_errors.append(f"{target}: {rollback_exc}")
        for item in moved:
            target = item["target"]
            try:
                if os.path.isfile(target):
                    os.remove(target)
            except OSError as rollback_exc:
                rollback_errors.append(f"{target}: {rollback_exc}")
        if rollback_errors:
            raise OSError(f"uninstall failed ({exc}); rollback incomplete: " + "; ".join(rollback_errors)) from exc
        raise

    return {"restored": len(replaced) + len(moved), "removed": len(added)}
