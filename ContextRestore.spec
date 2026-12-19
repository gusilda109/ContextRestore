# -*- mode: python ; coding: utf-8 -*-
import sys

watchdog_native = ["_watchdog_fsevents"] if sys.platform == "darwin" else []
a = Analysis(["run.py"], hiddenimports=watchdog_native)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ContextRestore",
          console=False, upx=False)
files = COLLECT(exe, a.binaries, a.datas, name="ContextRestore", upx=False)
if sys.platform == "darwin":
    app = BUNDLE(files, name="ContextRestore.app", icon="assets/ContextRestore.icns",
                 bundle_identifier="app.contextrestore.desktop.core", version="0.1.0",
                 info_plist={"NSHighResolutionCapable": True, "LSMinimumSystemVersion": "14.0"})
