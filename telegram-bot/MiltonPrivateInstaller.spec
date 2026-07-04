# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['private_installer_user_app.py'],
    pathex=[],
    binaries=[],
    datas=[('assets\\milton_private.ico', 'assets')],
    hiddenimports=['pystray._win32', 'PIL.Image', 'PIL.IcoImagePlugin'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='MiltonPrivateInstaller',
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
    icon=['assets\\milton_private.ico'],
)
