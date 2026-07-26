# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec — 單檔 exe（KortzHeistTracker.exe）。

用法（在專案根目錄）::

    pyinstaller build.spec --noconfirm

輸出：``dist/KortzHeistTracker.exe``

重點：
- ``app/static/**``（含 ``maps/`` 底圖）以 ``datas`` 內嵌進 exe；執行時
  ``app/api.py`` 的 ``STATIC_DIR = Path(__file__).resolve().parent / "static"``
  在 frozen 模式下會指向 ``sys._MEIPASS/app/static``，與這裡的目的地路徑
  （第二個 tuple 元素）對應。
- ``winsdk``（Windows.Media.Ocr 的 Python binding）用
  ``collect_all`` 整包收，因為它是 WinRT 產生的巨大 namespace package
  （沒有單一 ``__init__.py``，且大量子模組用字串動態載入 WinRT metadata），
  手動列 hidden-imports 很容易漏掉。**即使現在是備援引擎也不能拿掉**——
  拿掉之後 Windows OCR 這個備援路徑在 exe 裡就完全不存在了。
- ``rapidocr_onnxruntime``（增補：更換 OCR 主引擎）同樣用 ``collect_all``
  整包收，因為它的 ONNX 模型檔（``models/*.onnx``）跟 ``config.yaml`` 是
  package data，模型路徑在程式碼裡是用
  ``Path(__file__).resolve().parent`` 算出來的相對路徑（見
  ``rapidocr_onnxruntime/main.py``）——只要 ``collect_all`` 把這些檔案放進
  跟原始套件一樣的相對目錄結構，frozen 模式下 ``__file__`` 會指向
  ``sys._MEIPASS/rapidocr_onnxruntime/...``，模型路徑自動就能解析，不需要
  額外的 runtime hook（已實測驗證：見交付報告的「打包驗證」章節）。
- **體積控制**：``collect_all`` 對 ``rapidocr_onnxruntime`` 這種依賴鏈很長
  的套件，很容易連帶把完全用不到的重量級套件也一起收進來（例如某些開發機
  的 site-packages 剛好也裝了 ``torch`` 這種其他專案留下的無關套件——一旦
  被 PyInstaller 的靜態分析掃到，就會被當成相依打包進去）。因此：
    1. ``excludes`` 列出一批 rapidocr/onnxruntime/opencv 執行期完全用不到
       的重量級套件（深度學習框架、科學運算、GUI、notebook、測試框架…）。
    2. 額外過濾 ``binaries``：opencv-python 的 ``cv2`` 附帶兩份
       ``opencv_videoio_ffmpeg*.dll``（VideoCapture/VideoWriter 用，本專案
       只做靜態影像的 OCR 前處理，完全用不到影片編解碼），檔名含
       ``ffmpeg`` 或 ``opencv_videoio`` 的一律濾掉，實測省下約 53MB。
       **這個過濾必須在 ``Analysis()`` 建立之後、對 ``a.binaries`` 再做
       一次**（見下方）——PyInstaller 內建的 ``hook-cv2.py`` 會在
       ``Analysis()`` 執行期間自動重新偵測並加回這兩個 DLL，只過濾傳進
       ``Analysis(binaries=...)`` 的那份手動收集清單沒有效果（已實測踩坑：
       只過濾前者，最終 exe 裡這兩個 ffmpeg DLL 仍然原封不動地在）。
    3. **已知可再壓縮的空間（本輪未動，記錄給之後想繼續壓體積的人）**：
       ``cv2.pyd`` 是目前單一最大的檔案（實測約 90MB，遠大於 rapidocr 兩個
       ONNX 模型檔加起來的 ~16MB）。這是因為這台建置機器 site-packages 裝的
       是完整版 ``opencv-python``（含 GUI/highgui 相依），而 RapidOCR 內部
       只用 cv2 做靜態影像前處理（resize/warp 等），完全不需要 GUI 功能。
       改裝 ``opencv-python-headless``（同樣提供 ``cv2`` 這個 import 名稱，
       drop-in 相容）可以再省下可觀的體積，但本輪刻意不去動這台開發機既有
       的 site-packages（避免影響環境裡其他依賴完整版 opencv 的專案）——
       正式建置 exe 時建議在乾淨的 venv 裡只裝
       ``opencv-python-headless``（不要同時裝 ``opencv-python``），親自
       量測效果。
- ``mss`` / ``uvicorn`` 的 standard extras（httptools、websockets、
  h11 等）用 ``collect_submodules`` 補齊，避免 onefile 執行時才發現
  缺 import。
- ``data/``、``settings.json``、``preset.json`` **不會**被打進 exe——
  它們一律以 exe 所在目錄為基準（見 ``app/config.py`` 的
  ``get_base_dir()``），由程式在執行期自行建立/讀取。
"""

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [("app/static", "app/static")]
binaries = []
hiddenimports = []

# winsdk（Windows OCR 備援）、rapidocr_onnxruntime（預設引擎）：都是
# 「手動列 hidden-imports 很容易漏掉」的套件（winsdk 是 WinRT 動態載入的
# namespace package；rapidocr_onnxruntime 有 ONNX 模型檔等 package data），
# 整包收最保險。
for pkg in ("winsdk", "rapidocr_onnxruntime"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# 體積控制：opencv-python 附帶的 ffmpeg / videoio DLL 只有影片讀寫需要，
# rapidocr 只用 cv2 做靜態影像前處理（resize/warp 等），完全用不到——實測
# 這兩個檔案加起來數十 MB，濾掉不影響 OCR 功能。用檔名關鍵字比對
# （大小寫不敏感），不管 PyInstaller 收集到的路徑寫法長什麼樣子都抓得到。
_EXCLUDED_BINARY_KEYWORDS = ("ffmpeg", "opencv_videoio")
binaries = [
    b for b in binaries
    if not any(kw in b[0].lower() for kw in _EXCLUDED_BINARY_KEYWORDS)
]

# uvicorn[standard] 的 protocol/loop 自動偵測模組，PyInstaller 靜態分析
# 常常找不到（是用字串動態 import 的），明確列出來。
hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "websockets",
    "websockets.legacy",
    "websockets.legacy.client",
    "websockets.legacy.server",
    "mss",
    "mss.windows",
    "multipart",
    "zhconv",
]

# 體積控制：這些套件對本專案的執行期完全用不到，但可能被 rapidocr 依賴鏈
# 的靜態分析、或這台建置機器 site-packages 裡剛好存在的無關套件牽連進來
# （實測不排除的話，exe 會從 ~95MB 暴衝到 ~277MB，主因是牽連進完全用不到
# 的 torch/torchvision 等深度學習框架）。
excludes = [
    "torch",
    "torchvision",
    "torchaudio",
    "scipy",
    "matplotlib",
    "pandas",
    "tkinter",
    "IPython",
    "notebook",
    "sympy",
    "numba",
    "sklearn",
    "tensorflow",
    "transformers",
    "PyQt5",
    "PySide2",
    "PySide6",
    "wx",
    "pytest",
    "setuptools",
    "pip",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# 體積控制（實測踩到的坑）：上面對 ``binaries`` 這個 list 做的 ffmpeg/videoio
# 過濾，只影響「我們自己手動 collect_all 收集到、傳給 Analysis() 的那份
# 清單」——但 PyInstaller 在 ``Analysis()`` 執行期間，還會透過它內建的
# ``hook-cv2.py`` **自動**重新偵測 cv2 的原生 DLL 並加進 ``a.binaries``，
# 這條路徑完全繞過我們傳進去的 ``binaries=`` 參數。實測驗證：不對
# ``a.binaries`` 再過濾一次的話，兩個 ffmpeg DLL（合計約 53MB）仍然會被
# hook-cv2 自動加回來、原封不動地出現在最終 exe 裡。因此這裡在 ``Analysis``
# 物件建立**之後**，對它實際收集到的 ``a.binaries`` 再做一次同樣的過濾，
# 這是唯一真正有效果的位置。
a.binaries = [
    b for b in a.binaries
    if not any(kw in b[0].lower() for kw in _EXCLUDED_BINARY_KEYWORDS)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="KortzHeistTracker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
