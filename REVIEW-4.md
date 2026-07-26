# Opus 5 Code Review — 共用輪換池 / 多對多 / 位置推定 — 2026-07-26

統計：CRITICAL 0、HIGH 3、MEDIUM 6、LOW 6。pytest 153 綠（本輪前 125）。
**遷移相關缺陷：0**（v4→v5 / v3→v5 / v1→v5 / v0→v5 四路徑各 19 項斷言全過；
注入「ALTER 完成、回填做到一半炸掉」後 user_version 停在 4、DML 全回滾、重試自我修復）。

根因：`resolve_run_locations` 與 API 都缺少「**一個點位在一場次內只能被佔用一次**」
這條全域不變量的把關（SPEC 增補領域規則 2 寫得很清楚，但程式碼沒有一處維護它）。
H1/H2/H3 是同一根因的三個面向，建議用同一個「位置佔用表」的重構一起解。

修復順序：H1 → H3 → H2（可一起）→ M1/M2 → M4 → M3 → M5/M6 → LOW。

## HIGH

### H1. 單一候選點位的超量完全沒被偵測：兩筆同時被「確定」指派到同一點位
位置：app/services.py:225-230（Pass 0 唯一候選分支）
Pass 0 對 len(pool)==1 直接寫入 location_presumed=False 並 locked_locations.add(loc)，
不檢查該點位是否已被本場次另一筆佔走；set 讓衝突靜默消失。
實測（3 件展品皆只屬 A1，同場記到 2 件）：兩筆都 loc=A1、presumed=0、needs_review=0。
**這是非共用點位的預設形狀（一個點位 N 件輪換候選、每件只屬該點位），也就是地圖上絕大多數點位。**
REVIEW-2 M1 當初要防的「同點位 OCR 誤判成同池另一件」，新規則正確地不合併，但沒有任何機制接手。
既有測試 test_overquota_pool_sightings_marks_needs_review 用 2 點位 3 展品走 Pass 2，剛好繞過此路徑。
修法：唯一候選改「先蒐集後裁決」，同一 loc 被兩筆以上要求時全部標 needs_review + location_id=None；
或更乾淨——把 len(pool)==1 也丟進 Pass 1 排除法迴圈，讓既有衝突處理自然涵蓋。

### H2. 推定分配的分組之間不互相保留位置，部分重疊池會把同一點位分配給兩筆
位置：app/services.py:268-299（Pass 2）
分組 key 是「排除鎖定後剩餘的候選集合」，但迴圈期間不更新 locked_locations、不記錄本輪已配出的位置。
實測（X1,X2 池={A1,B1}；Y1,Y2 池={B1,C1}；四筆同場）：X1=A1, X2=B1, Y1=B1(重複), Y2=C1。
4 件展品只有 3 個候選點位，正解是「不可行 → needs_review」，實際產生自相矛盾的推定。
副作用：dict 迭代順序讓結果依賴插入順序，此分歧點無穩定性保證。
修法：Pass 2 維護 assigned_this_pass set，配對前先扣除、不足就走超量分支；先處理 len(cand_set) 小的組。
更嚴謹：對「剩餘 sighting × 剩餘點位」跑二分圖最大匹配 + 唯一性檢查，可同時解掉 H2 與 L2。

### H3. 手動指派不檢查點位是否已被佔用；對調中途失敗留下兩筆指向同一點位且無標記
位置：app/api.py:349-366（驗證只檢查候選集合成員）、app/services.py:231-233（已鎖定者原封不動）
實測：X 已確定在 A1，PUT sighting Y 帶 location_id=A1 → 200；兩筆都 loc=A1、presumed=False、needs_review=False。
resolve_run_locations 事後不修正（兩筆都符合「鎖定」定義）。
這正是前端 swapPresumedLocations（runs.js:295-301，兩次獨立 PUT）的失敗模式：第一次成功、第二次失敗
（網路中斷/關頁面/500）就永久停在此狀態，且 UI 兩筆都顯示成確定的純文字（見 M5，無法再改）。
修法：(a) PUT 加「該點位本場次是否已被別筆佔用」檢查，衝突回 409 並指出是哪一筆；
(b) 對調改成單一原子端點（POST /api/sightings/{uid}/swap-location，body 帶 partner uid），同交易完成；
(c) 保底：resolve_run_locations 對「同 run 內重複 location_id」主動標 needs_review，讓已壞資料看得見。

## MEDIUM

### M1. 排除法勝負由不穩定排序決定，且錯誤結論被永久鎖定
位置：app/db.py:560-564（ORDER BY recorded_at，無 tie-breaker）、app/services.py:240-252
recorded_at 只有秒精度，同秒多筆 SQLite 排序不保證穩定；先遇到的搶走 remaining 僅剩位置並標「確定」。
實測（SOLO 只屬 A1；P1、P2 都屬 {A1,B1}；三筆同秒）：P1 被永久鎖定在 B1、P2 needs_review。
資訊上無法分辨 P1/P2 誰是 B1，卻有一筆被寫成確定；之後刪掉 P2，P1 也不會變回推定。
Pass 2 排序 (recorded_at, uid)，uid 是 uuid4 → 同秒時等於隨機決定誰配哪個點位。
修法：(a) list_sightings_by_run 加 , uid 當 tie-breaker；(b) 排除法遇「多筆競爭同一 remaining 位置」
全部走 needs_review，不要挑一個宣告確定；(c) sighting 加 location_source（manual/derived），
只有 manual 才是不可覆寫的鎖定，derived 重算時可被推翻。

### M2. 展品池被編輯後，既有 sighting 的位置不重新驗證，留下不在候選集合內的位置
位置：app/services.py:223-224（len(pool)==0 → continue）、231-233（鎖定分支不比對 pool）
實測：W 池={A1,B1,C1}、sighting 確定在 C1 → 池改成 {A1,B1} → 重算後仍是 C1；池清空成 [] 也停在 C1。
此時 candidate_location_ids=[]，前端顯示確定的「C1」但下拉沒有這個選項，資料與 UI 自相矛盾。
不一致：池縮到剩 1 個時 Pass 0 反而會覆寫掉使用者手動指派（實測 A1 → 被改成 B1）。
修法：Pass 0 開頭先檢查 location_id 是否仍在目前 pool 內，不在就清成 None/presumed=False
（並考慮標 needs_review），池為空同樣要清。

### M3. 匯入完全不觸發位置重算
位置：app/services.py:727-747（import_data 建完 sighting 直接 commit）
實測跨機匯入：目標機展品 X 池只有 B1（唯一候選），匯入後 loc=None。
_resolve_import_location 對「來源位置不在本機候選池內」保守丟棄位置（決定本身合理），
加上沒有重算 → 匯入資料永久沒有位置（歷史場次永遠不會被觸發）。
這讓「匯入合併後看統計」這個主要使用情境的位置維度整片空白。
修法：import_data 成功後對所有寫入過的 run_id 逐一呼叫 resolve_run_locations（同交易內）。

### M4. reapply_preset 會清掉使用者自建的池成員；舊格式 preset 尤其具破壞性
位置：app/config.py:280-299 + _preset_item_location_names（app/config.py:171-181）
update_item(..., location_ids=...) 是整批覆寫。preset 的 item 沒有 locations 也沒有 location key 時，
_preset_item_location_names 回 []，於是把該展品的池清空——「preset 沒講」被當成「preset 說是空的」。
實測（舊格式 preset）：reapply 前 甲[A1,B1] 乙[B1] 丙[A1] → reapply 後 甲[A1] 乙[B1] 丙[]。
README 的協作流程正是「主揪更新 preset.json → 大家覆蓋後重新套用」，而**本輪之前分發出去的所有
preset.json 都是舊格式**，第一次升級後 reapply 就會把使用者建的共用池整片抹掉。
（重複 reapply 不會產生重複列，set_item_locations 先刪後建 + 複合主鍵，這點沒問題。）
修法：_preset_item_location_names 回 Optional[list]——兩個 key 都不存在時回 None，
呼叫端就不要傳 location_ids 給 update_item（維持原狀）。reapply 後也該觸發進行中場次重算。

### M5. 「確定」的位置在 UI 上完全無法修改
位置：app/static/js/runs.js:305-307
只要 location_id 有值且非推定就渲染成純文字。但「確定」有三個來源：手動指派、唯一候選、排除法，
後兩者可能是錯的（H1/H3/M1），使用者沒有任何直接途徑改正。唯一變通是在展品下拉重選同一展品，
靠後端把 location_id 重置成 NULL，既不直覺也會順手清掉 needs_review。
修法：確定狀態也給下拉（加小鎖圖示/樣式區隔），或提供「重新指派」按鈕把該筆重置為待指派。

### M6. needs_review 被複用，UI 理由是錯的，且衝突消失後不會回復
位置：app/services.py:258-262、281-285（resolve 設旗標）；app/static/js/runs.js:514-518（徽章文案）
resolve_run_locations 用同一個 needs_review 表達「位置衝突」，但前端固定顯示
「⚠ 待確認（低信心度自動比對）」——對一筆比對分數 1.0 的紀錄講「低信心度自動比對」是誤導。
旗標只加不減：實測超量（3 件/2 點位）→ 三筆 nr=1；刪掉第三筆後兩筆正確拿回推定，但 nr 仍是 1。
修法：拆成獨立欄位（例如 location_conflict），或至少讓 resolve 在衝突消失時清掉自己設的旗標；
前端徽章文案依旗標來源分開描述。

## LOW

- L1 app/static/js/stats.js:118-130, 241-246：統計頁用 `<select multiple>` 表達池成員，change 即刻整批 PUT。
  原生 select multiple **不按 Ctrl 直接點一個選項會清掉其他所有選取** → 一次誤點就靜默把展品從其他
  點位的池移除並立即存檔。地圖頁用 checkbox（map.js:249-266）是對的，兩處 UI 不一致。建議統一 checkbox。
- L2 app/services.py:275-299：「只處理候選集合完全相同」會漏掉可證明的唯一解。實測 X{A1,B1}、Y{A1,B1}、
  Z{A1,B1,C1}：X、Y 拿到推定，**Z 由 Hall 定理必為 C1 卻留白**。觀感是「猜不準的給了答案、能確定的反而空白」。
  採 H2 的最大匹配 + 唯一性檢查可自然變成「確定」。
- L3 app/db.py:380-394 等 SELECT *：已停用的 items.location_id 仍隨 API 回到前端（值永遠 NULL）。
  全 codebase 除 _migrate_v5 外確無其他讀取點（已 grep 含 preset/export/import/前端）。
  建議 list_items/get_item 把該 key pop 掉；app/db.py:85 的 idx_items_location 也是死索引。
- L4 app/db.py:581-592：find_sighting_by_run_location 完全沒有呼叫端（連測試都沒有），docstring 與事實不符。建議刪除。
- L5 app/services.py:573-585：匯出格式仍不含 needs_review / has_shot。本輪後 needs_review 多了新語意來源
  （位置衝突），跨機合併時這個訊號會遺失。
- L6（既有缺口評估）location CRUD 沒有 WS 廣播，本輪**確實加重**：DELETE /api/locations 會廣播受影響的
  sighting，但不廣播點位清單本身 → 另一分頁 state.locations 仍舊，runs.js:265-275 的候選下拉 fallback 成
  `#id`（純數字看不懂），地圖標記留著已刪點位。PUT /api/items 改池後其他分頁 state.items 也不同步。
  建議補 {"type":"catalog"} 廣播讓其他分頁 refresh locations+items。

## 通過確認（實跑）

遷移四路徑、交易回滾與重試自我修復、items.location_id 停用徹底；去重規則變更正確
（兩個不同點位的不同展品不合併、同展品重複命中更新同一筆且 uid 穩定、raw_text 去重未破壞）；
截圖佐證 HIGH-1 以 uid 為軸不受影響；CP 值/背包最佳化不碰位置欄位無回歸；
手動指派驗證覆蓋紮實（非候選 409、不存在 409、負數 409、字串 422、null 200、item NULL 400）；
前端無 innerHTML 注入；sightingSignature 已納入三個新欄位；reconcile 焦點保護未破壞；
效能無問題（40 筆重算 0.1s/401 條 SQL，無變動時 41 條；30 筆連續 OCR 含每次全場重算共 0.195s）。
