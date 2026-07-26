# Opus 5 Code Review — 2026-07-25

統計：CRITICAL 1、HIGH 8、MEDIUM 12、LOW 13。
建議修復順序：C1 → H1 → H2 → H3 → H6 → H7 → H8 → H4 → H5 → M1/M2/M3 → 其餘。

## CRITICAL

### C1. 匯入時直接沿用他人 DB 的 `item_id`，跨機合併會把紀錄掛到錯誤展品（或直接炸掉）
位置：`app/services.py:349-359`（import 建立 sighting）、`app/services.py:272-285`（export 只輸出 `item_id`）
`item_id` 是各機 SQLite 的 AUTOINCREMENT 序號，沒有跨機意義。朋友機上的 `item_id=2`（女公爵）在主揪機上可能是「古董手鐲」→ 統計靜默錯掛；`item_id` 本機不存在時 FK IntegrityError → 500，且 run 已 commit 留下孤兒場次。
修法：export 每筆 sighting 增加 `item_name`（與 `location_name`），import 以名稱解析成本機 id，查不到 → `item_id=NULL` + `raw_text=item_name`。

## HIGH

### H1. 匯入沒有交易邊界，中途失敗留下半套資料
位置：`app/services.py:290-361`、`app/api.py:283-285`
修法：整個 import_data 包單一 transaction，失敗整批回滾。

### H2. 匯入完全沒有 payload 驗證，壞檔可永久癱瘓統計頁
位置：`app/api.py:284`（`payload: dict` — `models.ExportPayload` 定義了卻沒用）
實測：字串 price 可寫入 INTEGER 欄位 → run_summary TypeError → GET /api/runs 永久 500。
修法：endpoint 改用 `models.ExportPayload`，create_sighting 前 `int(price)`。

### H3. 刪除已有偵察紀錄的展品 → FK 例外 → 500
位置：`app/db.py:191-194`、`app/api.py:130-134`
修法：delete_item 先 `UPDATE sightings SET item_id=NULL, raw_text=<item name> WHERE item_id=?`（保留歷史樣本）。

### H4. SPEC §5.4「OCR 測試預覽」沒實作
修法：加 `POST /api/calibration/test`：用目前 region 截圖 → recognize → 回傳裁切圖 + full_text + parse_notifications 結果，設定頁顯示。

### H5. SPEC §6「重發 preset.json 覆蓋」不可能達成（DB 非空即略過）
位置：`app/config.py:111-112`
修法：加「重新套用 preset」端點+按鈕，以名稱為 key upsert（更新 bag_pct/floor/x/y、新增缺少的、不刪使用者自建、不動 runs/sightings）。

### H6. OCR 事件把整個場次分頁 innerHTML 清空重建，打字中被打斷
位置：`app/static/js/runs.js:13-21`、`app/static/js/state.js:75`
備註打到一半 OCR 進帳 → 焦點消失、值被舊資料蓋回；手動新增表單消失；背包建議被清掉。
修法：render 改增量更新（只重繪 sightings tbody 與統計數字），或有 input 聚焦時延後重繪。

### H7. 模糊比對門檻 0.7 偏低 + 命中後丟棄 raw_text 導致錯配不可回溯
位置：`app/services.py:15, 161`
實測錯配：裝飾藝術風格耳環→戒指(0.750)、拜占庭方耳環→圓耳環(0.833)、生育女神像（銀）→（金）(0.875)、淫蕩鞦韆七零號→六九號(0.714)、女公爵夫人→女公爵(0.750)。
修法：(a) 一律保留 raw_text；(b) 門檻長度感知（短名要求更高）+ 第一二名分差 <0.1 視為未命中；(c) 分數 <0.9 標「待確認」。

### H8. 地圖標記拖曳無位移門檻，點擊編輯幾乎必變成移動點位
位置：`app/static/js/map.js:98-109, 81-85`
修法：位移超過 3~4px 才算 drag。

## MEDIUM

### M1. 場內去重是「同展品」，SPEC §3.2 是「同點位」
位置：`app/services.py:142-152`、`app/db.py:278-284`
修法：去重 key 改為 item 所屬 location_id（location NULL 時退回 item_id）。

### M2. WS 重連後不重新同步狀態
位置：`app/static/js/ws.js:38-51`
修法：open handler 重新拉 activeRun / locations / items。

### M3. `/api/sightings/ocr` async endpoint 跑同步 SQLite 阻塞事件迴圈
位置：`app/api.py:221-235`
修法：改 def 丟 threadpool，廣播用 run_coroutine_threadsafe / queue。

### M4. Schema 沒有版本欄位，無升級路徑
位置：`app/db.py:17-59, 76-78`
修法：PRAGMA user_version + migration dispatch。

### M5. 每個 request 重跑完整 schema DDL
位置：`app/db.py:62-73`、`app/api.py:73-78`
修法：init_db 只在 lifespan 跑一次。

### M6. watcher 例外每畫格噴 traceback；無檔案 log
位置：`app/ocr/watcher.py:79-122`、main.py 無 logging 設定
修法：同類錯誤只在狀態轉換記一次；main.py 加 RotatingFileHandler 寫 data/app.log。

### M7. 監看螢幕寫死主螢幕，多螢幕玩家無法用
位置：`app/ocr/watcher.py:37`、`app/ocr/capture.py:15,42`
修法：settings 加 monitor_index，設定頁下拉（mss().monitors），校準沿用。

### M8. 匯入場次比對 key (started_at, note) 會誤合不同人的場次
位置：`app/services.py:310, 320`
修法：runs 表加 uid 欄位（配合 M4 migration），export/import 以 run uid 比對。

### M9. settings 缺伺服端邊界檢查；load_settings 淺層 merge
位置：`app/models.py:95-105`、`app/config.py:76-77`、`app/ocr/watcher.py:107`
修法：poll_interval Field(ge=0.1, le=10)、region 欄位 ge=0 le=1、ocr_region 巢狀 merge。

### M10. Parser 對名稱無合理性檢查（HUD 雜訊/小地圖文字會成為垃圾紀錄）
位置：`app/ocr/parser.py:236-251`
修法：finalize 前檢查至少 2 個 CJK 字元、非純數字斜線；未命中 sighting 以 normalize 後 raw_text 同場去重。

### M11. 改名撞 UNIQUE → 500
位置：`app/db.py:179-188, 124-135`、`app/api.py:95-100, 123-128`
修法：update 前查重回 409，前端顯示可讀訊息。

### M12. 無單一實例保護；data/ 不可寫時錯誤訊息不友善
位置：`main.py:81-90, 130-174`、`app/config.py:58-61`
修法：data/ lock 檔擋第二實例；ensure_data_dir 失敗印中文指引。

## LOW

- L1 settings.json 損毀靜默退預設：壞檔改名 .bak + 重寫 + 提示（config.py:71-78）
- L2 save_settings 非原子寫入：tmp + os.replace（config.py:81-87）
- L3 players 無上下界：Field(1, ge=1, le=8)（models.py:51-58）
- L4 optimizer FFD 可行性為近似：回應標註近似解（optimizer.py:57-87）
- L5 黃色偵測平手算黃：改嚴格多數或 >=60%（parser.py:209）
- L6 SightingUpdate 沒開放 recorded_at，SPEC §4 說全欄位可編輯（models.py:75-79）
- L7 ExportPayload/escapeHtml 定義未使用（H2 應使用前者）
- L8 api.py:192 函式內 import uuid，不一致
- L9 runs.js:266 querySelector 未跳脫 uid：改 CSS.escape 或 rows.find
- L10 WS 無 Origin 檢查；非 WebSocketDisconnect 例外留殭屍連線（api.py:321-328）
- L11 校準截圖 base64 JSON 7MB：改 Response(image/png)（api.py:305-315）
- L12 每次輪詢重建 mss instance：thread-local 重用（capture.py:22,48）
- L13 end_run 不擋已結束場次，重複呼叫覆寫 ended_at（api.py:162-167）

## 總評摘錄

整體品質中上，可進入修復階段。無 XSS（全用 textContent/createTextNode）；執行緒模型正確（watcher 獨立 thread 經 HTTP 回後端，WS 廣播都在 uvicorn loop）；frozen 路徑與 build.spec datas 一致，winsdk 完整收包。主要風險集中在多人合併主線（C1+H1+H2）。
