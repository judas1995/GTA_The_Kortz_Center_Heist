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
  額外的 runtime hook（已實測驗證：見交付報告的「打包驗證」章節）。**這個
  套件內建的 rec 模型（``ch_PP-OCRv4_rec_infer.onnx``）換引擎後已經用不到**
  ——見下方「rec 模型換代」段落，被明確濾掉。
- **rec 模型換代（更換為 PP-OCRv6）**：本專案自己的模型檔
  ``models/PP-OCRv6_rec_small.onnx``（不是任何 pip 套件的一部分，直接放在
  repo 裡跟 ``app/static`` 一樣是隨程式分發的唯讀資產，不是執行期下載）
  另外用 ``datas`` 收進去，目的地維持跟開發模式一樣的相對路徑
  ``"models"``——frozen 模式下會落在 ``sys._MEIPASS/models``，跟
  ``app/config.get_models_dir()``（``get_bundle_dir() / "models"``，
  frozen 模式下 ``get_bundle_dir()`` 回傳 ``sys._MEIPASS``）算出來的路徑
  對應，是跟 ``app/static`` 完全同一種慣例。``app/ocr/engine_rapid.py``
  的 ``_create_engine()`` 明確傳 ``rec_model_path`` 指向這個檔案，執行期
  不會再讀套件內建、換引擎前用的 ``ch_PP-OCRv4_rec_infer.onnx``（字典只有
  6623 字，缺很多展品名稱會用到的繁體字）——因此把套件內建那份從
  ``datas`` 濾掉，省下約 10.4MB，且不會有人誤以為兩顆 rec 模型都還在用。
  用 ``assert`` 驗證三件事：新模型確實被收進去、套件內建 rec 模型確實被
  濾掉、det／cls 兩個模型檔沒有被過度濾除的關鍵字誤傷（OCR 偵測/方向分類
  階段仍然需要）。
- **體積控制**：``collect_all`` 對 ``rapidocr_onnxruntime`` 這種依賴鏈很長
  的套件，很容易連帶把完全用不到的重量級套件也一起收進來（例如某些開發機
  的 site-packages 剛好也裝了 ``torch`` 這種其他專案留下的無關套件——一旦
  被 PyInstaller 的靜態分析掃到，就會被當成相依打包進去）。因此：
    1. ``excludes`` 列出一批 rapidocr/onnxruntime/opencv 執行期完全用不到
       的重量級套件（深度學習框架、科學運算、GUI、notebook、測試框架…）。
    2. 額外過濾 ``binaries``：opencv-python 的 ``cv2`` 附帶
       ``opencv_videoio_ffmpeg*.dll``（VideoCapture/VideoWriter 用，本專案
       只做靜態影像的 OCR 前處理，完全用不到影片編解碼），檔名含
       ``ffmpeg`` 或 ``opencv_videoio`` 的一律濾掉。**這個過濾必須在
       ``Analysis()`` 建立之後、對 ``a.binaries`` 再做一次**（見下方）——
       PyInstaller 內建的 ``hook-cv2.py`` 會在 ``Analysis()`` 執行期間自動
       重新偵測並加回這些 DLL，只過濾傳進 ``Analysis(binaries=...)`` 的那份
       手動收集清單沒有效果（已實測踩坑：只過濾前者，最終 exe 裡這些
       ffmpeg DLL 仍然原封不動地在）。**這份 DLL 有幾個檔案、各自多大，
       完全取決於當時 pip 解出來的 opencv-python 版本**（``requirements.txt``
       沒有釘住 opencv-python 版本，它是 ``rapidocr-onnxruntime`` 的間接
       相依）——舊版開發機系統環境解到的版本附帶兩份（合計約 53MB），本輪
       改用 ``uv venv`` 建的乾淨環境解到 ``opencv-python==4.11.0.86`` 只
       附帶一份（約 27MB）；下面的 ``assert`` 因此改成「至少濾到 1
       個」而不是寫死數字 2，避免版本正常變動時被誤判成 build 失敗。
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
  ``get_base_dir()``），由程式在執行期自行建立/讀取。這跟上面
  ``app/static``、``models/`` 這些**唯讀**打包資產是完全相反的路徑慣例
  （後者用 ``get_bundle_dir()``，frozen 模式下指向 ``sys._MEIPASS``），
  兩者不要混用。
"""

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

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

# 增補（更換 rec 模型為 PP-OCRv6）：見上方模組說明「rec 模型換代」。本專案
# 自己的模型檔（不是 pip 套件的一部分），目的地維持跟開發模式一樣的相對
# 路徑 "models"，對應 app/config.get_models_dir() 在 frozen 模式下算出來的
# sys._MEIPASS/models。
datas += [("models/PP-OCRv6_rec_small.onnx", "models")]

# 體積控制 + 避免混淆：rapidocr_onnxruntime 套件內建的
# ch_PP-OCRv4_rec_infer.onnx（約 10.4MB）換引擎後完全用不到——
# app/ocr/engine_rapid.py 的 _create_engine() 明確傳 rec_model_path 指向
# 上面收進來的 PP-OCRv6 模型，執行期不會再讀這顆套件內建的 rec 模型。
# 濾掉節省體積，且避免「exe 裡其實躺著兩顆 rec 模型」這種容易誤導之後維護
# 者的情況。只精準比對 rec 模型的檔名關鍵字，不會誤濾到 det/cls
# （檔名完全不同，見下面的 assert 交叉驗證）。
_bundled_rec_model_removed = 0
_filtered_datas = []
for d in datas:
    if "ch_pp-ocrv4_rec_infer.onnx" in d[0].lower():
        _bundled_rec_model_removed += 1
        continue
    _filtered_datas.append(d)
datas = _filtered_datas

# 自我驗證（同 CRITICAL-1／MEDIUM-5 的一貫原則：收/濾不到就讓 build 直接
# 失敗，而不是打出一份模型不對、或多帶一顆用不到的模型的 exe）。
assert any("pp-ocrv6_rec_small.onnx" in d[0].lower() for d in datas), (
    "collect 不到 models/PP-OCRv6_rec_small.onnx——確認這個檔案是否存在於"
    "專案根目錄的 models/ 資料夾（隨 repo 分發的唯讀資產，不是執行期下載，"
    "見 README「開發環境設置」）。"
)
# HIGH-1（Opus 5 第六輪 review）：上面那些 assert 只證明「檔案有沒有被收進
# 去」，不證明「建置這台環境的 onnxruntime 載不載得動它」。PP-OCRv6 是
# IR version 10，需要 onnxruntime >= 1.19；本專案的 .venv 是 1.22，但這台
# 機器的**系統** Python 還停在 1.15.1，而系統環境剛好也裝了 PyInstaller、
# rapidocr、winsdk、zhconv、cv2——所以只要打包時 python 打成系統那顆，
# 所有 collect 都會成功、5 個 assert 全過、build log 全乾淨、exit 0，
# 卻產出一顆執行期才炸的 exe，而且錯誤訊息會把使用者指向「CPU 不支援 AVX」
# 「模型檔遺失」兩個都不對的方向（reviewer 實測過整個過程）。
#
# 這正是 REVIEW-5 CRITICAL-1 的同一個模式（開發環境好好的、打包後靜默失效），
# 只是換了失效點。README 只用散文寫「打包必須在 venv 裡做」——本專案一貫的
# 做法是用 assert 取代散文約定，這裡補上。
#
# 順帶把「這顆是不是 v6」從檔名比對升級成從模型本身讀字典：檔名可以改，
# 內嵌的 character metadata 不會騙人。
import onnxruntime as _ort_check

_rec_meta = (
    _ort_check.InferenceSession(
        "models/PP-OCRv6_rec_small.onnx", providers=["CPUExecutionProvider"]
    )
    .get_modelmeta()
    .custom_metadata_map
)
_rec_dict_size = len(_rec_meta["character"].splitlines())
assert _rec_dict_size > 18000, (
    f"models/PP-OCRv6_rec_small.onnx 的內嵌字典只有 {_rec_dict_size} 字，"
    "不像是 PP-OCRv6（預期 18708）——模型檔可能被換成別的版本。"
)

assert _bundled_rec_model_removed >= 1, (
    "預期濾掉 rapidocr_onnxruntime 套件內建的 ch_PP-OCRv4_rec_infer.onnx，"
    "實際一個都沒濾到——套件版本可能變了檔名/路徑，需要更新這裡的關鍵字，"
    "否則 exe 會多打包一顆完全用不到的 10MB+ 舊 rec 模型（字典只有 6623 字，"
    "缺很多展品名稱會用到的繁體字，是換模型前的已知根因，不該再被打進去）。"
)
assert any("ch_pp-ocrv4_det_infer.onnx" in d[0].lower() for d in datas), (
    "det 模型（ch_PP-OCRv4_det_infer.onnx）不見了——上面濾掉 rec 模型的關鍵字"
    "比對可能不小心也濾掉了 det，det 模型是 OCR 文字偵測階段必須的，不能被"
    "濾掉（本次只換 rec，det 仍沿用套件內建的預設）。"
)
assert any("ch_ppocr_mobile_v2.0_cls_infer.onnx" in d[0].lower() for d in datas), (
    "cls 模型（ch_ppocr_mobile_v2.0_cls_infer.onnx）不見了——同上，方向分類"
    "模型不能被濾掉。"
)

# CRITICAL-1（Opus 5 review 第五輪）：``zhconv`` 的簡繁對照表
# （``zhconv/zhcdict.json``）是 package data，用
# ``pkg_resources.resource_stream`` 在第一次呼叫 ``convert()`` 時才惰性
# 載入——只把 ``zhconv`` 加進 ``hiddenimports``（見下方 uvicorn 區塊）只會
# 收 .py 模組，收不到這個 json 檔。PyInstaller 6.6 與
# pyinstaller-hooks-contrib 都沒有內建的 zhconv hook，實測的後果是：exe
# 啟動後第一次呼叫 ``app.services.normalize_text`` 時，``zhconv.convert()``
# 丟 ``FileNotFoundError``（``sys._MEIPASS/zhconv/zhcdict.json`` 不存在），
# 被 ``normalize_text`` 的 ``except`` 吞掉、靜默退回未轉換文字——RapidOCR
# 輸出簡體、展品清單是繁體，模糊比對系統性失敗，且完全沒有任何錯誤訊息
# （上一輪就是這樣被打包驗收漏掉的：那次的驗收路徑
# ``/api/calibration/test`` 到 parser 就結束，根本到不了比對層，見交付
# 報告與下面 MEDIUM-5 段落的自我驗證）。修法：明確用 ``collect_data_files``
# 把 zhconv 的 data files 收進來。
datas += collect_data_files("zhconv")

# onnxruntime 的 provider bridge DLL（``onnxruntime_providers_shared.dll``）
# 是**執行期動態載入**、不是連結相依，PyInstaller 的相依分析掃不到它——
# 而我們只 collect_all 了 rapidocr_onnxruntime，沒有 collect onnxruntime
# 本身，於是 ``onnxruntime_pybind11_state.pyd`` 進得去、這個 DLL 卻沒有。
# 後果：exe 一啟動就在主控台最前面噴一行
#   [W:onnxruntime:...] Init provider bridge failed.
# 功能上無害（CPU 推論照常，OCR 完全正常），但那個視窗我們還請使用者
# 「不要關掉」，開頭掛一行看起來像壞掉的警告很容易讓人以為工具有問題。
# 只有 20KB，收進去把噪音消掉。
binaries += collect_dynamic_libs("onnxruntime")

# 同 MEDIUM-5 的自我驗證原則：收不到就讓 build 失敗，而不是靜默打出一份
# 又會噴警告的 exe。
assert any("onnxruntime_providers_shared" in b[0].lower() for b in binaries), (
    "collect_dynamic_libs('onnxruntime') 沒有收到 onnxruntime_providers_shared.dll——"
    "onnxruntime 的安裝或檔案配置可能變了，打包出來的 exe 啟動時會噴 "
    "'Init provider bridge failed.' 警告。"
)

# MEDIUM-5：自我驗證，濾/收不到就讓 build 直接失敗，而不是靜默打出一份
# 缺料的 exe（CRITICAL-1 教訓：這種失效在 build log 裡完全無聲，只有真的
# 打包後端到端測過比對層才會發現）。
assert any("zhcdict.json" in d[0] for d in datas), (
    "collect_data_files('zhconv') 沒有收到 zhcdict.json——"
    "zhconv 套件安裝可能有異常，或這個版本的 zhconv 改變了 package data 的"
    "檔案配置，exe 打包出來簡繁正規化會在執行期靜默失敗（見 CRITICAL-1）。"
)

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
_a_binaries_before = len(a.binaries)
a.binaries = [
    b for b in a.binaries
    if not any(kw in b[0].lower() for kw in _EXCLUDED_BINARY_KEYWORDS)
]
_a_binaries_removed = _a_binaries_before - len(a.binaries)

# MEDIUM-5：這個過濾在 PyInstaller 6.6/6.21 上實測至少濾掉 1 個檔案
# （opencv_videoio_ffmpeg*.dll——確切數量隨 opencv-python 解出來的版本而定，
# 見上方模組說明）。PyInstaller 升級後如果 hook-cv2 的檔名/路徑規則改變，
# 這個關鍵字過濾可能悄悄濾不到任何東西——build log 完全正常、只是 exe 胖了
# 幾十 MB，很容易被忽略。用 assert 把「一個都濾不到」變成立即、明確的
# build 失敗，而不是事後才發現體積異常；不寫死成「至少 2 個」是因為這個
# 數字本來就會隨 opencv-python 版本變動（見上方說明），寫死會把「版本正常
# 更新」誤判成「build 壞了」。
assert _a_binaries_removed >= 1, (
    f"預期過濾掉至少 1 個 ffmpeg/opencv_videoio 相關檔案，實際濾掉 "
    f"{_a_binaries_removed} 個——PyInstaller 版本升級可能改變了 hook-cv2 "
    "收集到的檔名規則，需要更新 _EXCLUDED_BINARY_KEYWORDS，否則 exe 體積"
    "會悄悄變大（見 MEDIUM-5）。"
)

# MEDIUM-1（同一輪 review）：上面對 rec 模型的濾除與 assert 都只作用在
# 「傳進 Analysis() 之前」的 datas，但這個檔案在 a.binaries 那段已經記錄過
# 教訓——PyInstaller 的 hook 會在 Analysis 期間把東西加回來。目前
# pyinstaller-hooks-contrib 還沒有 rapidocr hook 所以沒出事，但防護不對稱：
# 哪天補上了，10.4MB 的舊 rec 模型會悄悄回到 exe 裡，而現有 assert
# 設計上偵測不到。這裡對 a.datas 做同樣的濾除 + 覆驗。
a.datas = [d for d in a.datas if "ch_pp-ocrv4_rec_infer.onnx" not in d[0].lower()]
assert any("pp-ocrv6_rec_small.onnx" in d[0].lower() for d in a.datas), (
    "Analysis 之後 a.datas 裡找不到 PP-OCRv6 rec 模型——它是唯一的辨識模型，"
    "沒進 exe 的話執行期會直接 FileNotFoundError。"
)
assert any("ch_pp-ocrv4_det_infer.onnx" in d[0].lower() for d in a.datas), (
    "Analysis 之後 a.datas 裡找不到 RapidOCR 內建的 det 模型——本專案刻意"
    "只換 rec、保留 v4 det（實測這個組合最好），det 不見的話偵測不到文字框。"
)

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
