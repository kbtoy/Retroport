"""Which Retroport Workbench this is: the edition for the x64 client (Ultra WoW x64).

It installs retail's own items, mounts and their files straight into that client (``direct``),
which draws them itself: nothing is converted, and nothing of another tool's - no backport kit,
no WarcraftXL or Equip Plus - is needed or downloaded.
"""

KEY = "x64"
NAME = "Retroport Workbench x64"
CLIENT_NAME = "the x64 client"
CLIENT_EXE = "WowClient64.exe"           # the game's program in the client folder Install goes into
# A release built with the client (packaging/build_release.py --client) carries that program as this:
CLIENT_PRODUCT = "Ultra WoW x64"
CLIENT_ARCH = "x64"                      # what Windows runs it as
# the files beside it that it loads and a 3.3.5a game folder doesn't have: Microsoft's shader signer
# (redistributable), the cinematics' decoder (built from xvidcore: 3.3.5a's own DivxDecoder.dll is
# 32-bit) and its settings panel's words
CLIENT_SIDE_FILES = ("dxbcSigner.dll", "XvidDecoder.dll", "wxl-water-lang.json")
CLIENT_VCREDIST = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
PORT = 8335
# in %USERPROFILE%\.retroport: its settings, and the folder with its cache, basket and installs (the
# earlier Workbench's, so they carry over)
SETTINGS_FILE = "workbench.json"
DATA_FOLDER = "workbench"
