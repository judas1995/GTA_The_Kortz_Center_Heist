# Opus 5 Code Review — 第二輪改動 — 2026-07-25

統計：CRITICAL 0、HIGH 3、MEDIUM 7、LOW 7。pytest 79 passed。
根因：就地更新取代整頁重繪後，缺少 DOM ↔ state 的 reconcile 機制。
建議修復順序：H-1+H-2（同一個 reconcile 解掉）→ H-3 → M-1/M-2 → M-3~M-7 → LOW。

## 驗收符合度

- #1 CP 欄：達成。#3 後端：完全達成。#4：達成。#5：達成。
- #2：部分達成 —（a）map.js:60 renderMarkers() 仍 innerHTML 全清重建且掛在 activeRun 事件；（b）就地更新引入 H-1/H-2 兩個一致性破口。
- #3 前端：場次頁 widget 預設人數會過期（H-3）。

## HIGH

### H-1. refreshActiveRun() 之後表格不再重建 → M2「WS 重連重同步」實質失效
位置：runs.js:38-46、157-172（配合 ws.js:32-38）
render() 只在 activeRun.id !== renderedRunId 時重建；WS 重連、refreshActiveRun() 拿回的新 sightings 陣列不反映到表格，只更新標頭數字。實測：斷線期間新增/刪除後，畫面留舊列、缺新列，標頭 $137,999 與列合計 $145,500 矛盾。OCR 在斷線期間記的紀錄永遠不出現。
修法：updateActiveRun() 內以 uid 為 key reconcile（增缺列、移多列、欄位變更 upsert），跳過含 document.activeElement 的列。

### H-2. 統計頁明細刪除/編輯後，場次頁留幽靈列（操作即 404）
位置：stats.js:391-411（makeRunDetailSightingOpts）+ runs.js:157-172
activeOpts.onRowDeleted() 只改 state 並 emit，updateActiveRun 不動表格。實測幽靈列操作 → 「sighting not found」。與 H-1 同根因，同一 reconcile 解掉。

### H-3. 場次頁背包建議人數是渲染快照，改 N 後算舊答案
位置：runs.js:152（renderOptimizerWidget(run.id, run.players || 1)）、449-477
defaultPlayers 被閉包捕獲，updateActiveRun() 不同步。實測 players 改 2→4 後 widget 仍送 ?players=2。背包建議是核心產出，靜默錯誤。SPEC #3「場次頁預設 run.players」未達成。
修法：onclick 時讀 state.activeRun.players 或傳 getter；updateActiveRun() 用 setValueIfNotFocused 同步 widget 人數輸入框。

## MEDIUM

### M-1. 同列並發編輯：舊 closure 的 tr 已 detached，replaceWith 靜默 no-op
位置：runs.js:231-239（replaceRow）
改價格（debounce 400ms）後緊接勾指定 → 後者的 tr 已被換掉 → serverRequested:true / domRequested:false。
修法：replaceRow 前檢查 tr.isConnected，否則以 uid 定位 upsert；或每列 in-flight 序號只套最新回應。

### M-2. WS/OCR 進帳整列替換使用者正在編輯的列，輸入與焦點丟失
位置：runs.js:217-229（upsertRowInTable）、436-441
同 uid ws:sighting 進來 → 節點被換、輸入值丟失。場內去重會頻繁更新同一筆，實戰會踩。
修法：existing.contains(document.activeElement) 時只更新非輸入儲存格或延後到 blur。

### M-3. 編輯模式「所屬點位」是唯一沒有 revert 的欄位
位置：stats.js:215-218
修法：saveField 補 revert callback 還原下拉。

### M-4. 淡出動畫期間可重複點刪除（double-delete）
位置：runs.js:275-289 + style.css:149
修法：.row-fade-out { pointer-events: none; } + handler 先 btn.disabled=true。統計頁刪除鈕同樣加 in-flight 鎖。

### M-5. 地圖側欄刪展品只 splice state.items、不 emit → 其他分頁下拉停舊清單
位置：map.js:243-257
stats.js:241-243 用 refreshItems() 做同一件事，兩邊不一致。刪掉本場已偵察展品時前端 sightings 仍顯示舊 item_name。
修法：splice 後 emit("items")；items 事件時同步受影響 sighting 欄位。

### M-6. 金庫點位刪除無 try/catch，失敗無提示
位置：map.js:391-405
修法：加 try/catch + toast + emit("locations"/"items")。

### M-7. 從統計頁刪掉進行中場次不清 state.activeRun
位置：stats.js:460-466（removeRunRow）
修法：if (state.activeRun?.id === runId) state.refreshActiveRun()。

## LOW

- L-1 CP 格式不一致：stats.js:86-99 用 fmtNum（無千分位）、偵察紀錄表用 toLocaleString（有千分位）。統一。
- L-2 runs.js:454 optimizer widget 固定 id="optimizer-result"，兩處同時存在 → 重複 id。改 class。
- L-3 map.js:58-89 renderMarkers() 全清重建掛 activeRun：拖曳中 OCR 進帳會丟棄被拖節點。改增量或至少拖曳中跳過重繪。
- L-4 map.js:435 新增金庫點位整個側欄重建，打斷同側欄輸入。
- L-5 models.py:36,43 bag_pct 無下界：編輯入口可打入 -5 → CP 負數、optimizer 容量錯亂。Field(ge=0, le=100)。
- L-6 測試補強：players=0/非數字 422；cp min==avg==max 單樣本；price=0 行為。
- L-7 stats.js:379-411 展開的進行中場次不吃 WS 進帳，舊快照回寫外層件數/總價。

## 總評摘錄

功能面幾乎達標；後端改動乾淨；第一輪 H6/H8/L9 未被破壞；XSS 習慣維持。問題集中在就地更新缺 reconcile。修完建議補三個測試：reconcile 後 DOM uid 集合＝state、跨分頁刪除無幽靈列、widget 送出 players＝當前 run.players。
