# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the home-media backend.

Builds a single windowed .exe (no console) that runs the FastAPI app under
uvicorn on 127.0.0.1:8790.

The vendored cocoscrapers package discovers its source modules at RUNTIME via
walk_packages() — a FILESYSTEM walk of the sources_cocoscrapers folder.
PyInstaller's PYZ stores modules compressed in the archive (not on disk), so
if the package were bundled as PYZ modules, walk_packages would find none and
every source would come back "disabled" (0 results). The coco tree is
therefore bundled as ON-DISK data files (not PYZ modules) so walk_packages can
see the source modules. kodi_stub is a single module with no dynamic
discovery, so it is bundled as a normal hiddenimport.

On disk also means Python compiles those files itself, and in the installed app
it can't keep the result (Program Files): the first source search after every
launch compiled them all again. So the bundle has them compiled as well.
"""

import compileall
import os
import py_compile
import shutil
import warnings

block_cipher = None


def compiled_coco():
    """A copy of the cocoscrapers tree with compiled files next to it (the one
    in app/coco stays as it is). Matched by the source's content, not its
    date: copying and installing changes the dates."""
    out = os.path.join(workpath, "coco", "cocoscrapers")
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(os.path.join(SPECPATH, "app", "coco", "cocoscrapers"), out,
                    ignore=shutil.ignore_patterns("__pycache__"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)  # see coco_driver.py
        if not compileall.compile_dir(
                out, quiet=1, stripdir=os.path.dirname(out),
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
            raise SystemExit("a cocoscrapers file doesn't compile")
    return out


a = Analysis(
    ["server.py"],
    pathex=[os.path.join(".")],
    binaries=[],
    datas=[(compiled_coco(), "cocoscrapers"),
           (os.path.join(".", "app", "mpv_pin.json"), "app"),
           # Loaded by mpv, not Python (app/mpv.py, SCRIPT).
           (os.path.join(".", "app", "mpv_scripts"), os.path.join("app", "mpv_scripts"))],
    hiddenimports=[
        "app.coco.kodi_stub",
        # The coco tree is bundled as on-disk data (not statically analyzed),
        # so its stdlib imports must be listed here explicitly.
        "xml.dom.minidom",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["cocoscrapers"],
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="home-media",
    debug=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_hooks=[],
    console=False,
    disable_windowed_traceback=False,
    onefile=False,
    onedir=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="home-media",
)
