# Opus 5 Code Review — 截圖佐證功能 — 2026-07-25

統計：CRITICAL 0、HIGH 1、MEDIUM 7、LOW 7。pytest 103 綠。
驗收：SPEC「增補（截圖佐證）」8 條全部實測通過。
安全性：22 種路徑穿越 vector 全擋（uuid.UUID 驗證正確）；cleanup 只動 data/shots/*.jpg。
修復順序：HIGH-1 → MEDIUM-2 → MEDIUM-1/3/4 → MEDIUM-5/6 → 重新打包。

## HIGH

### HIGH-1. 去重更新後截圖與紀錄不符（佐證會說謊）
位置：app/api.py:302-308（＋app/services.py:212-223）
只有「這次有帶 shot_b64 且存檔成功」才動 has_shot。場內去重更新既有紀錄（uid 不變）時若這次沒有新圖，舊圖原封不動留著、has_shot 仍 True。
實測：第1次 price=100 存圖A；第2次 price=999 無 shot_b64 → 仍是圖A；第3次關閉 save_screenshots 後 price=777 → 仍是圖A。
使用者複核時看到「777」的列配上寫著「100」的截圖 → 得到與事實相反的結論。觸發路徑不罕見（中途關閉截圖開關、裁圖/編碼失敗）。
修法：record_sighting 回傳標示 create/update（如 deduped: True）；api 層在「update 且本次沒成功寫入新圖」時主動 delete_shot(uid) + has_shot=False。寧可顯示「—」，不可顯示過期佐證。

## MEDIUM

### MEDIUM-1. shot_b64 無大小上限
位置：app/models.py:96、app/api.py:302-306、app/shots.py:51-79
實測送 20MB base64（非合法 JPEG）→ 200 OK，20MB 原封落到 data/shots/<uid>.jpg。過程常駐三份（body+str+bytes）。正常裁圖僅 5~8KB。
修法：Field(default=None, max_length=2_000_000)，並在 save_shot_b64 對 decode 後長度再設一道上限。

### MEDIUM-2. 截圖路徑的非預期例外讓「已寫入 DB 的紀錄」回 500
位置：app/api.py:302-308
shots.py 只吃 OSError/binascii.Error，api 層無兜底。實測注入 MemoryError → HTTP 500，但 DB 已 commit → broadcast 沒跑、watcher 判定失敗不播提示音 → 紀錄存在但畫面看不到。db.update_sighting 遇 database is locked 同樣下場。
修法：整個截圖區塊包 try/except Exception + logger.exception，不得影響已 commit 的 result 與 broadcast。

### MEDIUM-3. days=0 會清光全部截圖，確認訊息沒說
位置：app/api.py:339（ge=0）、app/static/js/settings.js:155-164
實測 cleanup?days=0 → 檔案全滅。前端 min="0" 放行，確認文案只寫「確定清理 0 天前的截圖嗎？」。
修法：後端改 ge=1；或前端 days===0 時改用「將刪除全部 N 張截圖」明確文案。

### MEDIUM-4. 極大 days 直接 500
位置：app/shots.py:130（cutoff = time.time() - days * 86400）
實測 400 位數 → OverflowError → 500。（-1/abc/1.5/1e9/NaN 皆正確 422。）
修法：Query(..., ge=0, le=36500)。

### MEDIUM-5. hover 預覽會變成關不掉的孤兒浮動框
位置：app/static/js/ui.js:95-122
remove() 只掛 mouseleave/blur；blur 對從未 focus 的按鈕永不觸發。實測：hover 📷 → 就地替換該列（reconcile）→ 預覽框殘留，滑鼠移開仍在，CSS pointer-events:none 導致點不掉，每次重複多疊一個。觸發情境日常（hover 看佐證時 OCR 對同一列去重更新）。
修法：preview 節點記在 module 層單一 slot；每次 mouseenter 先全域清除 .shot-hover-preview；加 triggerEl.isConnected 定時檢查。

### MEDIUM-6. hover 預覽無下緣夾取，靠近視窗底部被切掉
位置：app/static/js/ui.js:111-116
左右有處理、上緣有 Math.max，下緣沒有。實測 1280x720 最後一列：preview bottom=742 > 視窗高 720，溢出 22px；較高的裁切圖最壞溢出約 180px。
修法：img.onload 後重算 top = Math.min(rect.top - 10, innerHeight - offsetHeight - 4) 再 Math.max(4, ...)。

### MEDIUM-7. 錨點與價格行間夾中文雜訊行時 bbox 暴衝
位置：app/ocr/parser.py:330-334
_looks_like_name_fragment 不檢查垂直鄰接性。合成測試：錨點 y=100 / 無關字幕 y=600 / 價格 y=700 → bbox 高 620px，裁出含小地圖與字幕的長圖。8 張實圖未踩到，但 OCR 區含左下小地圖，GTA 中文街名正是 CJK。
修法：續行 y 與區塊最後一行 bottom 距離超過 ~1.5 行高就不併入 bbox_words；或 _crop_shot_b64 對裁切高度設上限。

## LOW

- L-1 app/shots.py:41-42 uid 未正規化：uuid.UUID 接受 {}/urn:/無破折號/大小寫混合，大寫 uid 在 Windows 回 200（FS 大小寫不敏感），同筆資料多個 URL。修法：uid = str(uuid.UUID(str(value))) 後再組路徑。
- L-2 app/shots.py:62-76 合法 base64 但非圖片會存成 .jpg 並以 image/jpeg 送出，無 nosniff。修法：PIL verify + X-Content-Type-Options: nosniff。
- L-3 app/shots.py:72-75 寫入中途失敗留下 <uid>.jpg.tmp，stats/cleanup 只 glob *.jpg → 永遠清不掉。修法：except OSError 內 tmp_path.unlink(missing_ok=True)。
- L-4 app/api.py:344-347 cleanup 同步 DB 但無 WS 廣播，已開的頁面仍顯示 📷 直到重整。修法：清理後 broadcast 或前端 refreshActiveRun()。
- L-5 app/static/js/ui.js:127-151 modal 無焦點管理（無 focus trap、關閉不還原、無 role="dialog"/aria-modal）。
- L-6 dist/KortzHeistTracker.exe 是舊的（解包確認 ui.js 無 attachShotHoverPreview、無 shots 模組，停在第二輪）。交付前必須重新打包。
- L-7 app/api.py:556-557（既有，非本輪）Windows 磁碟機代號路徑讓 StaticFiles 回 500（ValueError: Paths don't have the same drive），僅噪音不洩漏內容。

## 回歸確認（前兩輪修正未被破壞）

has_shot 已納入 sightingSignature；無 innerHTML 注入（新增 DOM 全走 createElement/textContent）；刪除不重繪維持；v3→v4 migration 對舊庫安全且冪等；磁碟滿/權限不足/壞 base64 時紀錄一律建立成功且 has_shot 不說謊（唯一破口是 MEDIUM-2）；frozen 路徑正確；OCR 低對比救援路徑（2x/3x）的 bbox 座標還原正確。
