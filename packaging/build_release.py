"""Build the Workbench's release (this edition's: ``edition.NAME``): a folder anyone can unpack and
run, and a zip of it.

    Retroport Workbench x64/
      Retroport Workbench x64.exe   the launcher (packaging/launcher.cs, built with Windows' own C# compiler)
      runtime/                  Python's official embeddable package, with retroport's dependencies
      app/                      the workbench's code: retroport and its copy of wotlkconv, as source
      README.txt, THIRD_PARTY_NOTICES.md, licenses/

It downloads Python's embeddable package from python.org and the dependencies' wheels from PyPI,
at the versions pinned below (the ones the workbench is tested with). It never contains Blizzard's
art or game data: game data comes from wago.tools or the user's own installs at run time, and
the glue screen files (retroport/glue/ui, modified from Blizzard's UI code) are left out.

With --client it also carries the client the edition installs into (``edition.CLIENT_PRODUCT``), in
client\\: its program from a game folder and the files beside it that it loads, the licences of what's
built into it, and the source it was built from (--client-source, a git checkout), which its GPL-3
parts oblige to go with it. The program must be a build in that checkout's bin\\Win, byte for byte,
and the checkout must have no uncommitted change, so the source is the program's own. That program
is reconstructed from Blizzard's 3.3.5a Wow.exe (client\\README.txt says so).

The folder is checked before it's zipped: its own Python imports the workbench and starts it.

usage:  python packaging/build_release.py [--out dist]
        python packaging/build_release.py --client GAME_FOLDER --client-source CHECKOUT [--out dist]
        python packaging/build_release.py --launcher-only     (the launcher exe in this checkout,
                                                              running the pythonw on PATH)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
from retroport.workbench import edition as ED  # noqa: E402  (the edition names its release and its client)
from retroport.workbench.edition import NAME  # noqa: E402
PYTHON = "3.14.2"                                       # the embeddable package (its x.y names the wheels)
# its sha256 (the file python.org's downloads API gives MD5 85a5dcd0350f7ca4e2876295b0b281e3 for)
PYTHON_SHA256 = "f05e28d161c6b15af64a7cb7f08b4a22b3a6b03eee71baee24ea557b3bdd5798"
REQUIREMENTS = ["pydantic==2.13.3", "typer==0.25.1", "rich==15.0.0", "pillow==12.2.0"]
CSC = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")


def say(msg: str) -> None:
    print(msg, flush=True)


def version() -> str:
    for line in open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8"):
        if line.startswith("version"):
            return line.split("=", 1)[1].strip().strip('"')
    return "0"


def download(url: str, dest: str, sha256: str = "") -> str:
    if not os.path.isfile(dest):
        say(f"  downloading {url}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "retroport-release"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest + ".part", "wb") as fh:
            shutil.copyfileobj(r, fh)
        os.replace(dest + ".part", dest)
    digest = hashlib.sha256(open(dest, "rb").read()).hexdigest()
    say(f"  {os.path.basename(dest)}: {os.path.getsize(dest):,} bytes, sha256 {digest}")
    if sha256 and digest != sha256:
        os.remove(dest)
        raise SystemExit(f"{os.path.basename(dest)} is not the file this build pins (sha256 {sha256}) - removed")
    return dest


def icon(dest: str) -> str:
    """The app's icon (static/icon.png) as a Windows .ico."""
    from PIL import Image
    img = Image.open(os.path.join(REPO, "retroport", "workbench", "static", "icon.png")).convert("RGBA")
    img.save(dest, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return dest


def launcher(dest_exe: str, work: str) -> None:
    if not os.path.isfile(CSC):
        raise SystemExit(f"no C# compiler at {CSC} (.NET Framework 4 comes with Windows 10 and 11)")
    ico = icon(os.path.join(work, "icon.ico"))
    source = os.path.join(work, "launcher.cs")              # the launcher named as this edition
    with open(os.path.join(HERE, "launcher.cs"), encoding="utf-8") as fh:
        text = fh.read().replace("Retroport Workbench", NAME)
    with open(source, "w", encoding="utf-8") as fh:
        fh.write(text)
    cmd = [CSC, "/nologo", "/target:winexe", "/optimize+", f"/win32icon:{ico}", f"/out:{dest_exe}",
           "/reference:System.Windows.Forms.dll", source]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"the launcher did not build:\n{out.stdout}{out.stderr}")
    say(f"  {dest_exe}")


def copy_tree(src: str, dest: str, leave_out: tuple[str, ...] = ()) -> None:
    """``src`` copied without caches - nor the folders ``leave_out`` names (relative to ``src``)."""
    plain = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache")
    skip = {os.path.normcase(os.path.join(src, p)) for p in leave_out}

    def ignore(folder, names):
        return set(plain(folder, names)) | {n for n in names if os.path.normcase(os.path.join(folder, n)) in skip}
    shutil.copytree(src, dest, ignore=ignore)


def runtime(dest: str, cache: str) -> None:
    """Python's embeddable package, its path opened to its own site-packages and to ..\\app, and
    the dependencies' wheels unpacked into it."""
    url = f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip"
    with zipfile.ZipFile(download(url, os.path.join(cache, os.path.basename(url)), PYTHON_SHA256)) as z:
        z.extractall(dest)
    short = "".join(PYTHON.split(".")[:2])
    pth = os.path.join(dest, f"python{short}._pth")
    with open(pth, "w", encoding="utf-8") as fh:
        fh.write(f"python{short}.zip\n.\nLib\\site-packages\n..\\app\nimport site\n")
    site = os.path.join(dest, "Lib", "site-packages")
    say(f"  pip: {' '.join(REQUIREMENTS)}")
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-compile",
                    "--target", site, "--only-binary=:all:", "--platform", "win_amd64", "--implementation", "cp",
                    "--python-version", ".".join(PYTHON.split(".")[:2]), "--cache-dir", os.path.join(cache, "pip"),
                    *REQUIREMENTS], check=True)
    shutil.rmtree(os.path.join(site, "bin"), ignore_errors=True)


def app(dest: str, ver: str) -> None:
    """The workbench's code: retroport and its own copy of wotlkconv; ``VERSION`` says which it is."""
    # the glue screens (retroport glue) are modified from Blizzard's own UI code: never in a release
    copy_tree(os.path.join(REPO, "retroport"), os.path.join(dest, "retroport"), leave_out=(os.path.join("glue", "ui"),))
    copy_tree(os.path.join(REPO, "wotlkconv"), os.path.join(dest, "wotlkconv"))
    with open(os.path.join(dest, "retroport", "workbench", "VERSION"), "w", encoding="utf-8") as fh:
        fh.write(ver + "\n")


def notices(dest: str) -> None:
    lic = os.path.join(dest, "licenses")
    os.makedirs(lic, exist_ok=True)
    for src, name in ((os.path.join(REPO, "LICENSE"), "retroport.txt"),
                      (os.path.join(REPO, "wotlkconv", "LICENSE"), "wotlkconv.txt"),
                      (os.path.join(dest, "runtime", "LICENSE.txt"), "python.txt")):
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(lic, name))
    shutil.copy2(os.path.join(REPO, "THIRD_PARTY_NOTICES.md"), os.path.join(dest, "THIRD_PARTY_NOTICES.md"))
    shutil.copy2(os.path.join(HERE, "README.txt"), os.path.join(dest, "README.txt"))


# A client release's licence texts: the files so named in the checkout's ThirdParty\ and WXL\ (what's
# built into the program), and these beside them - CoAVolFog's README holds its GPL-3 section 7
# permission to combine it with the WoW client, which its NOTICE.txt says goes with it.
LICENCE_NAMES = ("license", "licence", "copying", "notice")
LICENCE_ALSO = ("WXL/vendor/coa-vfog/README.md",)


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pe_arch(path: str) -> str:
    """What Windows runs a program as (x64, x86), from its PE header."""
    with open(path, "rb") as fh:
        head = fh.read(1 << 16)
    pe = struct.unpack_from("<I", head, 0x3C)[0] if head[:2] == b"MZ" and len(head) >= 0x40 else -1
    if pe < 0 or head[pe:pe + 4] != b"PE\0\0":
        return "not a program"
    machine = struct.unpack_from("<H", head, pe + 4)[0]
    return {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(machine, hex(machine))


def git(tree: str, *args: str, raw: bool = False):
    out = subprocess.run(["git", "-C", tree, *args], capture_output=True)
    if out.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} in {tree}: {out.stderr.decode(errors='replace').strip()}")
    return out.stdout if raw else out.stdout.decode("utf-8", errors="replace")


def signer_licence(tree: str, signer: str) -> str:
    """The licence of the dxbcSigner.dll beside the client: the Microsoft package's that the checkout's
    builds took it from (CMake's WXL_DX11_SIGNER_DLL), found by the dll's bytes."""
    digest = sha256(signer)
    build = os.path.join(tree, "build")
    for sub in sorted(os.listdir(build)) if os.path.isdir(build) else ():
        cache = os.path.join(build, sub, "CMakeCache.txt")
        if not os.path.isfile(cache):
            continue
        for line in open(cache, encoding="utf-8", errors="replace"):
            if line.startswith("WXL_DX11_SIGNER_DLL:"):
                dll = line.split("=", 1)[1].strip()
                if os.path.isfile(dll) and sha256(dll) == digest:
                    package = os.path.dirname(dll)                 # <package>\build\native\bin\<arch>
                    for _ in range(4):
                        package = os.path.dirname(package)
                    lic = os.path.join(package, "LICENSE.md")
                    if os.path.isfile(lic):
                        return lic
    raise SystemExit(f"{signer} isn't the dxbcSigner.dll any build in {tree} used, so its licence (Microsoft's, "
                     "which lets it be passed on) can't be found to go with it")


def client(dest: str, folder: str, tree: str) -> dict:
    """The client in ``dest``: its program (``edition.CLIENT_EXE`` in the game folder ``folder``) and the files
    beside it that it loads, the licences of what's built into it, and the source it was built from (``tree``)."""
    exe = os.path.join(folder, ED.CLIENT_EXE)
    if not os.path.isfile(exe):
        raise SystemExit(f"no {ED.CLIENT_EXE} in {folder}")
    arch = pe_arch(exe)
    if arch != ED.CLIENT_ARCH:
        raise SystemExit(f"{exe} is a {arch} program - {NAME} carries the {ED.CLIENT_ARCH} one")
    # the source going with it must be its own: a build in the checkout's bin\Win with its bytes, and no
    # uncommitted change in the checkout (the source is its last commit)
    bins = os.path.join(tree, "bin", "Win")
    size, digest = os.path.getsize(exe), sha256(exe)
    built = [f for f in (sorted(os.listdir(bins)) if os.path.isdir(bins) else ())
             if f.lower().endswith(".exe") and os.path.getsize(os.path.join(bins, f)) == size
             and sha256(os.path.join(bins, f)) == digest]
    if not built:
        raise SystemExit(f"{exe} isn't a build in {bins} (no program there has its bytes): the source going "
                         "with it wouldn't be its own")
    changed = git(tree, "status", "--porcelain", "--untracked-files=no").strip()
    if changed:
        raise SystemExit(f"{tree} has uncommitted changes - the source going with the client is its last commit, "
                         f"so commit them, or build the client from a clean checkout:\n{changed}")
    commit = git(tree, "rev-parse", "HEAD").strip()
    when = git(tree, "log", "-1", "--format=%ci", commit).strip()
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(os.path.join(bins, built[0]))))
    say(f"  {ED.CLIENT_EXE}: {size:,} bytes, {arch}, = {built[0]} in {bins} (built {stamp}); "
        f"source {commit[:10]} ({when})")
    os.makedirs(dest)
    shutil.copy2(exe, os.path.join(dest, ED.CLIENT_EXE))
    tracked = [p for p in git(tree, "ls-files", "-z").split("\0") if p]
    by_name = {os.path.basename(p).lower(): p for p in tracked}
    for name in ED.CLIENT_SIDE_FILES:
        # the checkout's own build of it when it has one (bin\Win), so its source is the one going with it
        src = os.path.join(bins, name)
        if not os.path.isfile(src):
            src = os.path.join(folder, name)
        if not os.path.isfile(src):
            raise SystemExit(f"no {name} in {bins} or {folder}: {ED.CLIENT_EXE} loads it")
        if name.lower().endswith(".dll") and pe_arch(src) != ED.CLIENT_ARCH:
            raise SystemExit(f"{src} is a {pe_arch(src)} dll - {ED.CLIENT_EXE} is {ED.CLIENT_ARCH}")
        if name.lower() in by_name:                         # a file of the source's own: as committed
            committed = git(tree, "show", f"{commit}:{by_name[name.lower()]}", raw=True)
            with open(src, "rb") as fh:
                here = fh.read()
            if committed.replace(b"\r\n", b"\n") != here.replace(b"\r\n", b"\n"):   # (checkouts may turn \n to \r\n)
                raise SystemExit(f"{src} isn't the source's {by_name[name.lower()]} as committed")
        say(f"  {name}: from {os.path.dirname(src)}")
        shutil.copy2(src, os.path.join(dest, name))
    lic = os.path.join(dest, "licenses")
    texts = [p for p in tracked if p.startswith(("ThirdParty/", "WXL/")) and (
             p in LICENCE_ALSO or "/licenses/" in p.lower() or os.path.basename(p).lower().startswith(LICENCE_NAMES))]
    for path in texts:
        out = os.path.join(lic, *path.split("/"))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as fh:
            fh.write(git(tree, "show", f"{commit}:{path}", raw=True))
    if "dxbcSigner.dll" in ED.CLIENT_SIDE_FILES:
        shutil.copy2(signer_licence(tree, os.path.join(folder, "dxbcSigner.dll")),
                     os.path.join(lic, "dxbcSigner-LICENSE.md"))
    say(f"  licences: {len(texts) + 1} texts")
    name = f"{ED.CLIENT_PRODUCT.replace(' ', '-')}-source-{commit[:10]}"
    source = os.path.join(dest, "source", name + ".zip")
    os.makedirs(os.path.dirname(source))
    git(tree, "archive", "--format=zip", f"--prefix={name}/", "-o", source, commit)
    say(f"  source: {source} ({os.path.getsize(source):,} bytes)")
    info = {"commit": commit, "when": when, "source": os.path.relpath(source, dest)}
    with open(os.path.join(dest, "README.txt"), "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write(client_readme(info))
    return info


def client_readme(info: dict) -> str:
    exe, title = ED.CLIENT_EXE, ED.CLIENT_PRODUCT
    beside = ", ".join(ED.CLIENT_SIDE_FILES)
    # the source holds xvidcore's library as built, not its source: where that is (GPL-2)
    xvid = ("\nXvidDecoder.dll plays the game's cinematics with xvidcore 1.3.7 (GPL-2: licenses\\ThirdParty\\\n"
            "xvidcore\\licenses\\xvid.txt), built with ShiftMediaProject's Visual Studio project; xvidcore's\n"
            "source is at https://www.xvid.com and https://github.com/ShiftMediaProject/xvid.\n"
            if "XvidDecoder.dll" in ED.CLIENT_SIDE_FILES else "")
    return f"""{title}
{'=' * len(title)}

{exe} is {title}: the World of Warcraft 3.3.5a (12340) client program
rebuilt from source - retail's items, models and their physics drawn natively, through Windows'
own Direct3D 11. This one is built from commit {info['commit'][:10]} of its source ({info['when']}).


Setting it up
-------------
1. It runs on your own 3.3.5a game folder (the one with Wow.exe and Data\\). Copy that folder first
   if you want to keep one as it is.
2. Copy {exe} and the files beside it here into that game folder, next to Wow.exe:
   {beside}. (Not licenses\\ or source\\: those are for reading.)
3. Start {exe}. If Windows says VCRUNTIME140.dll or MSVCP140.dll is missing, install
   Microsoft's Visual C++ 2015-2022 Redistributable ({ED.CLIENT_ARCH}):
   {ED.CLIENT_VCREDIST}
4. In the Workbench's Settings, choose that game folder.

It reads the game folder's Data\\ and WTF\\ the way Wow.exe does, and leaves Wow.exe as it is.


Source and licences
-------------------
{info['source'].replace('/', chr(92))} is the source this program was built from
(commit {info['commit']}).

Parts of it are under the GNU General Public License, version 3: the native WarcraftXL modules by
Furioz (WXL\\), the CoAVolFog fog and the water module. So the source goes with the program: pass
this folder on whole, the source with it, under the GPL-3's terms. licenses\\ holds those texts and
the licences of the other code built into it (Jolt Physics, NVRHI, Dear ImGui, AMD FidelityFX and the
rest), by where each sits in the source. dxbcSigner.dll is Microsoft's, passed on under
licenses\\dxbcSigner-LICENSE.md.
{xvid}
Built on wowdecomp (https://github.com/SatyPardus/wowdecomp), a reconstruction of the 3.3.5a client
program, and on Furioz's wowdecomp-dx11 and WarcraftXL (https://github.com/Furioz420/wowdecomp-dx11).


Not affiliated with or endorsed by Blizzard Entertainment. The program is reconstructed from
Blizzard's 3.3.5a Wow.exe; it carries no Blizzard art, sound or game data - those come from your own
game folder. World of Warcraft is a trademark of Blizzard Entertainment.
"""


def check(dest: str) -> None:
    """The folder's own Python imports the workbench, and the app starts and serves its page - under pythonw with
    nothing to write to, as the launcher starts it (0.7.5's first build passed under python.exe and never opened)."""
    py = os.path.join(dest, "runtime", "python.exe")
    code = ("import PIL, retroport.workbench.app, retroport.workbench.direct, retroport.workbench.mountpack;"
            "print('imports ok')")
    out = subprocess.run([py, "-c", code], capture_output=True, text=True, cwd=dest)
    if out.returncode != 0:
        raise SystemExit(f"the release's Python can't import the workbench:\n{out.stdout}{out.stderr}")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    home = os.path.join(dest, "..", "check-home")
    shutil.rmtree(home, ignore_errors=True)
    env = dict(os.environ, USERPROFILE=os.path.abspath(home), HOME=os.path.abspath(home))
    serve = ("import sys; quiet = sys.stderr is None; import retroport.workbench.app as A; "
             f"A.open_window = lambda *a: None; A.SV.PORT = {port}; print('quiet', quiet); quiet and A.main()")
    proc = subprocess.Popen([os.path.join(dest, "runtime", "pythonw.exe"), "-c", serve],
                            cwd=os.path.join(dest, "app"), env=env)        # no std handles: sys.stderr is None there
    try:
        for _ in range(60):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/meta", timeout=2) as r:
                    meta = json.load(r)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                    page = r.read()
                if meta.get("slots") and NAME.encode() in page:
                    say("  the release's workbench serves its page")
                    return
            except OSError:
                if proc.poll() is not None:
                    break
        logs = [os.path.join(r, f) for r, _d, fs in os.walk(home) for f in fs if f == "workbench.log"]
        said = "".join(open(p, encoding="utf-8", errors="replace").read() for p in logs) or "(it wrote no log)"
        raise SystemExit(f"the release's app did not start and answer:\n{said}")
    finally:
        proc.kill()
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(REPO, "dist"))
    ap.add_argument("--launcher-only", action="store_true")
    ap.add_argument("--client", metavar="GAME_FOLDER",
                    help=f"carry the client too: {ED.CLIENT_EXE} and the files beside it from this game folder")
    ap.add_argument("--client-source", metavar="CHECKOUT", help="the client's source: the git checkout it was built in")
    a = ap.parse_args()
    if os.name != "nt":
        raise SystemExit("the release is built on Windows (its launcher, its Python)")
    if bool(a.client) != bool(a.client_source):
        raise SystemExit("--client and --client-source go together: the client's source goes with it")
    work = os.path.join(a.out, "work")
    os.makedirs(work, exist_ok=True)
    if a.launcher_only:
        launcher(os.path.join(REPO, f"{NAME}.exe"), work)
        return 0
    ver = version()
    dest = os.path.join(a.out, NAME)
    if os.path.exists(dest):
        # moved aside whole first: a folder a running copy of the workbench holds open can't be, and a
        # delete would take what it could and leave that copy half gone
        old = dest + ".old"
        shutil.rmtree(old, ignore_errors=True)
        try:
            os.rename(dest, old)
        except OSError:
            raise SystemExit(f"{dest} is in use - close the {NAME} running from it, then build again")
        shutil.rmtree(old, ignore_errors=True)
    os.makedirs(dest)
    say(f"Building {NAME} {ver} in {dest}")
    say("runtime:")
    runtime(os.path.join(dest, "runtime"), os.path.join(a.out, "cache"))
    say("app:")
    app(os.path.join(dest, "app"), ver)
    notices(dest)
    if a.client:
        say(f"client ({ED.CLIENT_PRODUCT}):")
        client(os.path.join(dest, "client"), a.client, a.client_source)
        with open(os.path.join(dest, "README.txt"), "a", encoding="utf-8") as fh:
            fh.write(f"\n\nThe client\n----------\nThis release carries {ED.CLIENT_PRODUCT} too, in client\\: "
                     f"{ED.CLIENT_EXE}, which goes into your own\n3.3.5a game folder. client\\README.txt says how "
                     "to set it up, and where its source and licences are.\n")
    say("launcher:")
    launcher(os.path.join(dest, f"{NAME}.exe"), work)
    say("check:")
    check(dest)
    kind = "-with-client" if a.client else ""
    archive = os.path.join(a.out, f"{NAME.replace(' ', '-')}-{ver}{kind}-win64.zip")
    say(f"zip: {archive}")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for d, _dirs, files in os.walk(dest):
            for f in files:
                full = os.path.join(d, f)
                z.write(full, os.path.join(NAME, os.path.relpath(full, dest)))
    say(f"  {os.path.getsize(archive):,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
