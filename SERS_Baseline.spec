# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_submodules

datas = [('icon.ico', '.'), ('assets', 'assets')]
# the backends are for saving plots as PDF / SVG from the toolbar
hiddenimports = ['matplotlib.backends.backend_pdf', 'matplotlib.backends.backend_svg']
datas += collect_data_files('pybaselines')
hiddenimports += collect_submodules('pybaselines')


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Not used by the app — kept out to shrink the bundle.
        'IPython', 'jedi', 'zmq', 'pyzmq', 'jupyter_client', 'jupyter_core',
        'tkinter', '_tkinter', 'PyQt5', 'PySide2', 'PySide6', 'pytest',
        'notebook', 'nbconvert', 'nbformat', 'sphinx', 'docutils',
        # Optional extras of pandas/scipy/pybaselines that get pulled in when
        # they happen to be installed (torch alone adds ~200 MB).
        'torch', 'torchgen', 'numba', 'llvmlite', 'pyarrow', 'sympy', 'mpmath',
        'networkx', 'pyglet', 'fsspec', 'git', 'lxml', 'openpyxl', 'xlsxwriter',
        'xlrd', 'bs4', 'tornado', 'ipykernel', 'cryptography', 'win32com',
        'pythoncom', 'Pythonwin', 'win32ui',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='SERS_Baseline',
    icon='icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
