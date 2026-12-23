# -*- mode: python ; coding: utf-8 -*-
"""PitchDeck · 音准台 Windows x64 独立绿色版 PyInstaller 打包配置。"""

EXCLUDES = [
    "tkinter",
    "_tkinter",
    "sounddevice",
    "cffi",
    "pycparser",
    "unittest",
    "pydoc",
    "doctest",
    "PySide6.QtNetwork",
    "PySide6.QtSql",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtTest",
    "PySide6.QtDBus",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtSensors",
    "PySide6.QtPositioning",
    "PySide6.QtSerialPort",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtWebSockets",
    "PySide6.QtWebChannel",
    "PySide6.QtConcurrent",
    "PySide6.QtXml",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtStateMachine",
    "PySide6.QtScxml",
]

# 仅保留 QtWidgets/QtGui/QtCore 必需的二进制与资源，过滤无关 Qt 子模块以控制体积
DROP_BIN_PREFIXES = (
    "qt6network",
    "qt6qml",
    "qt6quick",
    "qt6opengl",
    "qt6pdf",
    "qt6svg",
    "qt6sql",
    "qt6printsupport",
    "qt6virtualkeyboard",
    "qt6web",
    "qt6multimedia",
    "qt6dbus",
    "opengl32sw",
    "d3dcompiler_47",
)

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)

a.binaries = [
    b for b in a.binaries
    if not any(b[0].lower().split("\\")[-1].split("/")[-1].startswith(p) for p in DROP_BIN_PREFIXES)
]
a.datas = [
    d for d in a.datas
    if "PySide6\\translations" not in d[0]
    and "PySide6/translations" not in d[0]
    and "PySide6\\plugins\\imageformats" not in d[0]
    and "PySide6/plugins/imageformats" not in d[0]
    and "PySide6\\plugins\\iconengines" not in d[0]
    and "PySide6/plugins/iconengines" not in d[0]
    and "PySide6\\plugins\\networkinformation" not in d[0]
    and "PySide6/plugins/networkinformation" not in d[0]
    and "PySide6\\plugins\\tls" not in d[0]
    and "PySide6/plugins/tls" not in d[0]
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PitchDeck",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PitchDeck",
)
