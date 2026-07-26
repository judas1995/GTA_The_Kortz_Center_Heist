# Opus 5 Code Review — PP-OCRv6 + uv venv — 2026-07-26

統計：CRITICAL 0、HIGH 1、MEDIUM 2、LOW 5。
自陳數據逐項抽驗**全部屬實**（pytest 228、29/30、exe 104.96MB、frozen 字典 18710、前綴觸發 0 次、系統環境未動）。
reviewer 另行建置 4 顆 exe（正常版、缺模型版、改壞 assert 版、系統 Python 版）交叉驗證。

## 驗收：frozen 模型載入（三重交叉驗證通過）

1. `_MEIPASS` 實際內容：只有 `models/PP-OCRv6_rec_small.onnx`（21,234,383 B）+ rapidocr 的 det 4.5MB / cls 0.56MB。
   **v4 rec 不存在**、ffmpeg/videoio DLL 0 個、`zhcdict.json` 在 → 物理上沒有第二顆 rec 模型可 fallback。
2. `rec_dict_size()` 可信：追過 rapidocr 原始碼，`get_character_list()` 讀的是**推論用的那個 session 自己的
   ONNX custom metadata `character`**，與推論同一顆模型，不可能對不上。
3. 真實推論交叉驗證：把三張樣本圖 1:1 顯示在主螢幕，打 frozen exe 的 `/api/calibration/test`，讀出
   「螳螂捕**蟬**」「最後的放**縱**」「古董手**镯**」——這三個字都不在 v4 的 6623 字字典裡，v4 物理上吐不出來。

## 驗收：build.spec 的 assert（改壞實測）

| 改壞方式 | 結果 |
|---|---|
| 移除 models datas | build 在 Analysis 前失敗 |
| rec 濾除關鍵字改成不匹配 | build 失敗 |
| `_EXCLUDED_BINARY_KEYWORDS` 改成不匹配 | Analysis 後失敗（實際濾到 0） |
| 未改動 | 全部通過 |

ffmpeg DLL 放寬 `>=2`→`>=1` 的推論成立：乾淨 venv 的 opencv-python 4.11.0.86 確實只帶 1 份
`opencv_videoio_ffmpeg4110_64.dll`，放寬後仍能達成「濾失效 → build 失敗」的原始目的。

## HIGH

### HIGH-1. build.spec 沒有檢查「建置環境的 onnxruntime 載不載得動這顆模型」，用系統 Python 打包會靜默產出壞 exe
位置：build.spec:113（datas）與 133-152（assert 群組）
**與 REVIEW-5 CRITICAL-1 同一個模式，換了失效點。** build.spec 為「檔案有沒有收進去」寫了 5 個 assert，
卻沒有為本輪新引入、且 README 自己點名為頭號地雷的條件（onnxruntime >= 1.19）寫任何檢查。

實測：系統環境同時具備 PyInstaller 6.6.0 / rapidocr / winsdk / zhconv / cv2，所有 collect 都成功、
5 個 assert 全過、build log 乾淨、exit 0，產出 117MB exe。執行後：
```
[OCR] RapidOCR 引擎初始化失敗，將以「手動模式」啟動。
[OCR] 詳細訊息：…CPU 可能不支援 AVX…或模型檔遺失/未正確打包
      （詳細錯誤：Unsupported model IR version: 10, max supported IR version: 9）
```
訊息把根因指向**兩個都不對的方向**，真正原因只在一行英文 raw error 裡，且給的建議對打包者毫無幫助。
README 只用散文寫「打包必須在 venv 裡」——這正是本專案一貫用 assert 取代散文的那類約定。

修法（3 行，順便把「是不是 v6」從檔名比對升級成從模型本身讀）：
```python
import onnxruntime as _ort
_meta = _ort.InferenceSession("models/PP-OCRv6_rec_small.onnx",
    providers=["CPUExecutionProvider"]).get_modelmeta().custom_metadata_map
assert len(_meta["character"].splitlines()) > 18000, "...不是 PP-OCRv6"
```
用系統 ort 1.15.1 執行這段會直接丟 `Unsupported model IR version: 10`，正好把 build 擋在該擋的地方。

## MEDIUM

### MEDIUM-1. 模型相關的濾除/assert 只作用在 Analysis 之前的 datas，沒有對 a.datas 覆驗
位置：build.spec:122-152（datas）vs 276-305（binaries 的正確做法）
同一份檔案在 276-289 行用大段註解記錄了 hook-cv2 的教訓：「只過濾傳進 Analysis 的清單沒有效果，
hook 會在 Analysis 期間加回來，**必須對 a.binaries 再濾一次**」。但 rec 模型的濾除與 4 個 assert
全部只作用在 pre-Analysis 的 datas，`a.datas` 一次都沒檢查。
目前沒有壞（hooks-contrib 只有 hook-cv2 / hook-onnxruntime，沒有 rapidocr hook），但這是不對稱防護：
哪天 hooks-contrib 補上 rapidocr hook，10.4MB 舊 rec 模型會悄悄回到 exe，而現有 assert 設計上偵測不到。
修法：Analysis 後補一組對稱檢查（濾 a.datas + assert v6 在、det 在）。

### MEDIUM-2. services.py 的前綴規則註解已過時，與 SPEC 新結論直接矛盾
位置：app/services.py:55-84（尤其 71-77）、104-107
註解仍寫「救回 4/7 已知截斷漏配」「本輪能救回的 3 個真實截斷案例（看到我嗎、螳螂捕蟬、古董手鐲）」，
但這三個在 v6 下**全部 score=1.000 直接命中**，前綴規則實際貢獻為 0（30 筆觸發 0 次）。
SPEC 誠實記錄了，但程式碼註解沒同步 → 只讀 services.py 的維護者會以為它承載 4 筆命中。
這正是「未來換模型時變成隱藏地雷」的路徑。
第 6 項評估結論：**保留是恰當的**（純 fallback、分數優先、唯一性 + 缺字上限雙重限制、單元測試覆蓋、
強制 needs_review），SPEC 說明也誠實。缺口只有 (a) 過時註解 (b) 端到端已無覆蓋。
修法：更新註解；`scripts/test_ocr_images.py` 總結加印「前綴 fallback 本次觸發 N 次」讓存活狀態每次可見。

## LOW

- L1 `engine_rapid.py:192-194`：`rec_dict_size()` 回 None 時訊息仍斷言「PP-OCRv6 rec 模型」，
  只是把唯一證據拿掉——與整輪「沒有證據不要假裝成功」的原則相反。
- L2 `config.py:35-72`：`get_bundle_dir()`/`get_models_dir()` 沒有 `base_dir` 參數，違反同檔 docstring
  宣告的覆寫慣例，導致測試只能整顆 monkeypatch 函式（較脆弱）。
  **兩套路徑慣例確認無交叉污染**（逐一查過所有呼叫點 + frozen 實跑：exe 旁只長 data/，models/ 留在 _MEIPASS）。
- L3 `models/` 目前未進版控（`?? models/`）。commit 前務必 `git add models/`。
  另建議在 SPEC 補 SHA256 / 下載日期，21MB 二進位資產才有辦法驗證與上游一致。
- L4 opencv-python 未釘版——本輪 assert 從 >=2 放寬到 >=1 的根本原因就是這個，同樣的事會再發生。
  建議改 opencv-python-headless 並釘版（連續兩輪建議，實測 cv2.pyd 74.9MB 是最大單一檔案）。
  附帶：README:386 寫「cv2.pyd 約 90MB」，乾淨 venv 實測 74.9MB，數字該更新。
- L5 `win-ocr-only` 分支本輪**沒有壞**（excludes 了 rapidocr/onnxruntime，engine_rapid 不會初始化；
  新測試都是 monkeypatch 且 branch-agnostic）。但日後正向合併有兩個必然衝突：
  (a) v6 模型 datas 會把 21MB 帶進刻意輕量的分支（29MB → 50MB）；
  (b) 那條分支的 ffmpeg assert 是 `_opencv_present` 條件式，與 main 新的無條件 `>=1` 版本會對打。
  建議先在 build.spec 的分支說明段落寫下這兩點。

## 總評摘錄

六輪裡最紮實的一輪。根因診斷（不是「模型能力不足」而是「字典缺字」）真的推翻並修正了上一輪的錯誤結論；
選型有五方案對照且拒絕了「看起來該用」的 chinese_cht；`--engine` 腳本、`rec_dict_size()` 診斷、
frozen 雙端點驗收、venv 前後對照都可稽核而非自我宣稱。測試腳本的期望值 reviewer 逐張看過裁切圖，
確認是人眼判讀而非 OCR 輸出回填，連金色 is_requested 都與圖上黃字相符。
相依升級無回歸（全專案只有 engine_rapid 一處用 numpy，黃色偵測走純 PIL）。
必修只有 HIGH-1。
