# Opus 5 Code Review — 更換 OCR 引擎（RapidOCR）+ 唯一前綴比對 — 2026-07-26

統計：CRITICAL 1、HIGH 3、MEDIUM 5、LOW 7。pytest 200 綠（重跑兩次）。
端到端命中率已復現：開發環境 1440p 13/14、720p 12/16、合計 25/30、價格 30/30 全對。
**但打包後的 exe 只有 17/30**（CRITICAL-1）。

修復範圍建議：
- 必修：CRITICAL-1、HIGH-2、HIGH-3
- 應修：HIGH-1、MEDIUM-1
- 建議一併：MEDIUM-2、MEDIUM-5
- 可延後：MEDIUM-3、MEDIUM-4、LOW

## CRITICAL

### CRITICAL-1. zhconv 資料檔沒被打包，exe 裡簡繁正規化靜默失效（25/30 → 17/30）
位置：build.spec:112（只把 "zhconv" 加進 hiddenimports）+ app/services.py:116-120（例外被吞）
zhconv 的簡繁對照表是 package data（`zhconv/zhcdict.json`），用 `pkg_resources.resource_stream` 在第一次
呼叫 convert() 時惰性載入。hiddenimports 只收 .py 模組、不收 data files；PyInstaller 6.6 與
pyinstaller-hooks-contrib 都沒有 zhconv 的內建 hook。
實測（用專案同一份 spec 打出來的 exe）：
```
frozen: True / pkg_resources OK
convert FAILED: FileNotFoundError 'C:\...\_MEI2046282\zhconv\zhcdict.json'
```
接著 normalize_text 的 except Exception 吞掉、回傳未轉換文字 → RapidOCR 輸出簡體、清單是繁體 → 比對系統性失敗。
用本輪 30 筆真實 OCR 原文模擬退化狀態：開發環境 25/30、exe 17/30，13 筆漏配，包括
古董手镯→None(0.750)、拜占庭圆耳環→None(0.833)×2、装飾藝術風格戒指→None(0.875)、滚！→None(0.500)×2。
**為什麼上一輪打包驗收沒抓到**：驗收走 `/api/calibration/test`（app/api.py:779-796），那條路徑完全不經過
services.normalize_text，只到 parser 為止；比對是在 `/api/sightings/ocr` → record_sighting 才發生。
修法：(1) build.spec 加 `datas += collect_data_files("zhconv")`；(2) 打包驗收改成「exe 裡 POST 一筆
`/api/sightings/ocr`，raw_name 用簡體、確認命中繁體展品」。

## HIGH

### HIGH-1. 唯一前綴規則沒有缺字上限，清單不完整時會錯配到同族展品
位置：app/services.py:143-156（_unique_prefix_match）
SPEC 的安全論證「要求恰好一個候選 → 對換成另一個真實存在的同類展品免疫」只在**同族展品全都在清單裡**時成立，
而清單是使用者手動維護的，「只建了同族其中一個」是使用初期常態。實測：
```
清單只有「裝飾藝術風格戒指」，畫面其實是「裝飾藝術風格耳環」：
  '裝飾藝術風格'/'裝飾藝術風'/'裝飾藝術'/'裝飾藝' 全部錯配到「戒指」（最短的覆蓋率僅 38%）
3 字片段配到任意長度展品（無上限）：
  '科卡爾'→科卡爾寶石項圈（丹泉石）覆蓋率 25%；'金黃土'→金黃土庫曼汗血寶馬 覆蓋率 33%
```
危害不只「多一筆待確認」：錯配紀錄帶 item_id 進 stats_items，價格會算進**錯誤展品**的 min/avg/max 與 CP 值。
needs_review 只是提示，不會排除在統計外。
修法（reviewer 已實測驗證，本輪救回的 3 筆全保住）：唯一性判定**之後**再加「被截掉的尾字數上限」（建議 2）
或等價覆蓋率下限。**順序關鍵**：先唯一性、再缺字上限；反過來「先過濾再判唯一」會製造偽唯一
（科卡爾 過濾後只剩一個候選反而被放行）。

### HIGH-2. normalize_text 吞例外後無任何使用者可見訊號，且每次呼叫都噴 traceback
位置：app/services.py:116-120
(1) 沒有任何 UI／啟動檢查會告知「簡繁換算掛了」，使用者只看到「OCR 明明讀對了卻都不比對」，無從診斷。
(2) logger.exception 在每一次 normalize_text 呼叫都執行（一次 record_sighting 多次，_scored_candidates
對每個候選各一次）→ app.log 被同一份 traceback 灌滿，與 M6「同類錯誤只在狀態轉換記一次」原則自相矛盾。
修法：模組層級只記一次的旗標（比照 watcher.py 的 settings_failing）；main.py 啟動檢查加
`zhconv.convert("测试","zh-hant")` smoke test，失敗時比照 OCR 不可用印明確警告 → 吵鬧地壞掉而不是靜默退化。

### HIGH-3. RapidOCR 啟動失敗時，「切回 Windows 引擎」的救援路徑實際無效
位置：main.py:236 → main.py:204（launch_after_ready 只在 ocr_available 為真時 start_watcher）
ocr_available 只在啟動時算一次。RapidOCR 起不來 → watcher 執行緒從頭到尾沒被建立。使用者照指引到設定頁
切成 Windows，設定頁還寫著「下一次 OCR 輪詢即會套用新引擎」——但根本沒有輪詢在跑，也沒提示要重啟。
（反向是對的：OCR 可用時 watcher.py:183 每圈重讀 ocr_engine，切換立即生效，已確認。）
修法：最小改動＝失敗分支明講「切換引擎後必須重新啟動本工具」，設定頁文案依條件分流；
較完整＝無條件 start_watcher（watcher 本來就有 per-frame 的 ocr_failing 節流），再補 /api/ocr/status。

## MEDIUM

### MEDIUM-1. 前綴命中的 needs_review 徽章顯示**事實錯誤**的理由（瀏覽器實測重現）
位置：app/static/js/runs.js:538-545
理由推斷沒跟上第四種語意，且第三個分支對「全新的 OCR 紀錄」就會成立：
`else if (s.item_id && s.location_id == null && (s.candidate_location_ids||[]).length)`
→ 前綴命中一定有 item_id，共用池未收斂時 location_id 為 null、candidate 非空 → 直接命中。
實測畫面：「原文：看到我 | ⚠ 待確認（手動指派的位置已不在候選池內，已清除）」——使用者從未手動指派過。
比 REVIEW-4 M6 當初要修的「寫死低信心度」更糟（憑空捏造）。
修法：理由由後端決定（見 MEDIUM-2），前端只顯示；location 分支至少要加「確實曾被手動指派過」的條件。

### MEDIUM-2. needs_review 一個旗標承載四種語意，API 沒把「是哪一種」傳出來
位置：app/services.py:707-711、sighting_to_view（app/services.py:207~）
matched_via_prefix 在 record_sighting 算完就丟掉，回傳欄位沒有痕跡（實測 /api/sightings/ocr response
只有 needs_review: true）。前端只能猜，才有 MEDIUM-1。DB 也沒存，事後無法回溯。
修法：新增 review_reason（"low_score"|"zero_price"|"prefix_match"|"location_cleared"）隨 sighting 存與回傳。
也讓「前綴命中」這批可以被單獨列出人工掃一遍（考慮 HIGH-1 的錯配風險，值得做）。

### MEDIUM-3. 主目標比對也吃到前綴 fallback，但完全沒有複核記號
位置：app/services.py:685（fuzzy_match_item 丟棄第三個回傳值）、app/services.py:167
主目標不建立 sighting、沒有 needs_review 可標。實測 `最後的` → `最後的放縱` prefix=True score=0.750。
主目標清單通常只有 1~2 個，唯一性檢查形同虛設——任何 3 字片段只要是開頭就會靜默改寫 run.primary_name。
修法：SPEC 寫明主目標也適用；或主目標分支明確關掉前綴 fallback。

### MEDIUM-4. word 等分在「RapidOCR 掉字但框沒縮」時偏差可達 1~3 字寬（目前無害，但無測試無防護）
位置：app/ocr/engine_rapid.py:122-148（_line_to_ocr_line）
真正的誤差來源不是全形括號/數字破壞等寬（那只有 5~11px），而是**掉字**：偵測框涵蓋整行字形、rec 輸出少幾個字，
等分被撐開。實測最大偏差 26.7px（超過一個字寬）；金庫內次要目標.jpg 文字剩 9 字、框是 13 字寬，
合成的「淫」在 x≈400、真正的在 x≈338，差近 3 個字。
下游三功能實測結論：(c) 名稱切出**精確**（每 word 恰 1 字元，index 恆等於 char offset，與等分無關）；
(b) bbox **完全正確**（等分不改外接框，watcher 橫向取整條寬度）；(a) 黃色偵測**未失手且餘裕充足**
（7×7 patch 取最亮 5 像素，人工塞 0~5 幻覺字元模擬漂移仍全部 True；三張金色圖票數 8/9、7/8、3/3 皆過 0.6 門檻）。
屬風險非缺陷。建議：CJK 行改用字高估字寬並**從行右緣往左排**（名稱在行尾，漂移吸收在錨點側）；
或黃色偵測改對名稱整段 x 區間均勻取 N 點；至少補迴歸測項釘住「最後一字右緣 = 行右緣」。

### MEDIUM-5. a.binaries 二次過濾沒有自我驗證，PyInstaller 升級後會靜默失效
位置：build.spec:165-168
邏輯在 PyInstaller 6.6 正確，但失效時完全無聲 → exe 悄悄從 108MB 胖回 160MB+，build log 一切正常。
修法：改成「數過的」形式，濾不到就讓 build 失敗（assert 濾掉數量 >= 2）；同理 zhconv 加
`assert any("zhcdict.json" in d[0] for d in datas)`。

## LOW

- L1 engine_rapid.py:72,93,157 `_ENGINE_LOCK` 同時當初始化鎖與推論序列化鎖（無 deadlock；實測「測試 OCR」
  在 watcher 連續輪詢下延遲 0.42~0.75s，最多等一次推論）。建議拆成 _INIT_LOCK / _INFER_LOCK。
- L2 engine_rapid.py:89-96 建立失敗時每次呼叫都重試 _create_engine()。建議快取失敗結果。
- L3 engine_windows.py:140-147 `_get_engine()` 無鎖、兩個 global 分兩步寫入（既有問題，備援路徑，影響小）。
- L4 engine_rapid.py:76-77 安裝指引少一個空格 → 顯示成「不支援onnxruntime」。
- L5 engine_windows.__all__ 缺 resolution_warning；app/ocr/__init__.py 也沒重新匯出（靠 getattr 能動）。
- L6 scripts/test_ocr_images.py:194,325 寫死預設引擎，無法測 Windows 引擎 → SPEC 的引擎對照表無法重跑驗證。
  建議加 --engine 參數。
- L7 services.py:78-120 normalize_text 會改動部分合法繁體（公里→公裏、台灣→臺灣、范→範、余→餘、北斗→北鬥、
  為→爲）。兩邊對稱套用故比對不受影響（H7 五案例全部仍被擋下），但
  db.find_unmatched_sighting_by_normalized_raw 的去重會把只差異體字的兩筆合併。建議只記錄在 SPEC。

## 指定實跑三項的結論

1. **word 座標合成**：名稱切出精確、bbox 精確、黃色偵測未失手且餘裕充足。**風險歸因要修正**——不是全形括號
   破壞等寬，而是 RapidOCR 掉字但框不縮（見 MEDIUM-4）。16 張圖未出現多則通知合併成同行的情況。
2. **簡繁正規化副作用**：`zhconv.convert(x,"zh-hant")` 對 U+4E00–U+9FFF 全域冪等（0 反例）。「一簡對多繁」對
   繁體輸入不成立（乾/幹/干、著/着、發/髮 的繁體形式原樣通過）。normalize_text(前綴) 仍是 normalize_text(全名)
   的前綴（24 個含地雷字名稱逐字截斷全測，0 反例）→ 簡繁正規化不會破壞前綴規則。H7 五案例全部仍被擋下。
   **本輪做得最紮實的部分**；真正的問題不在演算法，在打包。
3. **唯一前綴安全性**：MIN_LEN=3 管下界、缺的是上界（見 HIGH-1）。同族齊全時碰撞測試全部正確拒絕；
   與 MATCH_MARGIN_MIN 的互動無漏洞（分數優先的順序設計正確）。

## 回歸確認
example_6 低對比「滾！」1.000 分命中且不需救援（0.375s）；bbox 垂直鄰接正常；佐證截圖 HIGH-1 目視確認
（連漏讀的「蕩鞦韆」「鐲」都完整入鏡）；共用池位置解析、reconcile 就地更新、無 innerHTML 注入皆未動到。
parser 錨點放寬（新增 标/值/侦）在 16 張真實圖上**零誤判**；`值` 不會被價格行的「價值」觸發
（_RECON_PREFIX_RE 要求 值 後接 察/蔡/查/詧）。

## 總評摘錄
技術判斷紮實（根因分析、引擎抽象、備援完整保留、分數優先＋前綴 fallback 的順序設計、SPEC 誠實記錄已知限制），
實測數字全部復現無灌水。但 CRITICAL-1 讓這一切在 exe 裡歸零，且是靜默的——根因是把「exe 能跑完 OCR」
誤當成「exe 能跑完整條管線」，驗收路徑選錯。HIGH-2 決定了它以最難診斷的形式呈現，HIGH-3 又讓文件承諾的
救援路徑在真正需要時不管用。修完務必**用真的打包出來的 exe 記一筆簡體 OCR 原文的 sighting**，
確認命中繁體展品——這是唯一缺的那步驗收。
