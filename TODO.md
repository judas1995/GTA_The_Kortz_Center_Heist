# v4 Heist Planner — 可稽核工作清單

基準：`main@6b2b895`（開始前先確認目前變更不會被本次工作覆蓋）。

## 不可違反的保護規則

- `LICENSE-AUDIT.md` 永不修改、永不 `git add`／暫存；即使它出現在工作目錄也一律保留原狀。
- `data/`、`dist/`、`build/` 的產物不進版控；僅作本機資料、打包或驗證用途。
- 使用者明確回覆「資料更新完成」前，禁止建立 tag、GitHub Release 或發佈 `v4-heist-planner`。
- 每一項只有在驗收完成且 review 無未解 finding 後才能勾選；勾選 `TODO.md` 必須與該項實作在**同一個 commit**。此檔一般不記自身 completion commit hash；唯一例外是項目 11 在 Release review 通過後，可記錄實際 Release URL 與 tag 目標 hash，但不得把 tag 改指向該事後紀錄 commit。

## 固定代理流程與模型稽核

每個項目開始前都要依序執行：Plan（唯讀）→ Execute → Review（唯讀）。發現問題時，回到 Execute 修正後重新 Review，直到沒有未解 finding。難以決定時先由主 agent 與 `gpt-5.6-sol/max` 仲裁；仍無法決定才詢問使用者。

- Plan：`gpt-5.6-sol/high`，唯讀。
- Execute：原指定 Luna Max，但此環境沒有 Luna；經 `gpt-5.6-sol/max` 仲裁後暫用 `gpt-5.6-terra/max`。
- Review：`gpt-5.6-sol/xhigh`，唯讀。
- 每項完成 commit 前，將其「實際模型紀錄」填為實際執行的 `Plan / Execute / Review` 模型；若使用替代或仲裁，也記錄原因。不可僅填預設模型。
- 清單建立紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，經 `gpt-5.6-sol/max` 仲裁）；Review = `gpt-5.6-sol/xhigh`；finding 往復 = 3 輪後通過。

共用稽核欄位格式（每項在完成時填寫）：

`實際模型紀錄：Plan = pending；Execute = pending；Review = pending；仲裁／finding 往復 = pending`

## 工作項目

- [x] **1. Schema v9：展品資格欄位與 1–4 人基礎資料**
  - 依賴：無。
  - 範圍：將 schema 升至 v9；item 增加 `requires_two_players`、`requires_cutter`；更新 preset；既有 59 項新欄位預設不勾選。`RunCreate`、`RunUpdate`、optimizer query 與所有 UI 玩家數入口一律只接受整數 1–4。preset 新 item 任一缺 key 時，該 key 視為 `false`；重新套用到既有 item 時，只有 preset 明確帶 key 才覆寫，缺 key 必須保留本機既有值。
  - 驗收：升級／新建／載入舊資料皆可用；preset 保留兩欄與相容行為；所有入口接受 1、2、3、4 並拒絕 0、5、8；既有資料不被意外改寫；本項 migration、model、API 與 UI 驗證測試通過。
  - Commit：`feat(schema): add v9 item eligibility flags and 1-4 player support`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 3 次 finding 修正往復，第四輪 Review 通過。

- [x] **2. 限時精確最佳化器與近似 fallback**
  - 依賴：1。
  - 範圍：實作先求精確解的背包／分配最佳化；timeout 必須可設定／注入，production 預設每套方案上限 1.0 秒；僅超時才退回近似解，並在結果與 UI 明確標示近似而非精確。
  - 驗收：小型可驗證案例回傳精確最優解；以注入的立即 timeout 測試 fallback，整個呼叫少於 2 秒並回傳可行近似解及標示；不會無限等待、靜默降級或把非 timeout 錯誤誤當 fallback；本項最佳化與 timeout 測試通過。
  - Commit：`feat(optimizer): add time-bounded exact solve with explicit fallback`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 3 次 finding 修正往復，第四輪 Review 通過。

- [x] **3. 1–4 人方案 API、收益公式、推薦與資格限制**
  - 依賴：1、2。
  - 範圍：同時計算 1–4 人方案及拿法，並採用固定公式：`secondary_per_player = floor(secondary_total / N)`；`team_total = effective_primary + secondary_total`（不扣 cutter）；`overall_per_player = floor(team_total / N)`；`host_take = overall_per_player - cutter_cost`（僅已購買切割器時扣一次，未購買時 `cutter_cost = 0`）；所有餘數均不分配。以 `secondary_total ÷ N` 推薦、同分取較少人、全為 $0 不推薦。`requires_cutter` 必須完全取代以 `bag_pct == 30` 猜測切割器需求的舊規則；強制雙人／切割器／郵局車資格，且買家指定品也不能繞過資格，排除時 API 必須回傳並由 UI 顯示原因警告。
  - 驗收：每個人數有可序列化 API 結果；公式、floor、餘數不分配與切割器僅扣房主一次均有測試；單人與無切割器時排除不合資格展品；`bag_pct` 不再決定切割器資格；郵局車永遠不要求切割器且參與推薦、未確認時為暫估；不合資格的買家指定品具可回傳／可見警告原因；本項 API、規則與推薦測試通過。
  - Commit：`feat(plans): calculate eligible 1-4 player plans and recommendations`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型；首次 Execute agent 空轉且零檔案變更，重啟同模型替代 agent 後完成）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 2 次 finding 修正往復，第三輪 Review 通過。

- [x] **4. 地圖展品與統計展品總表的雙人／切割器 UI**
  - 依賴：1、3。
  - 範圍：在地圖展品編輯，以及統計展品總表的新增／編輯 UI 加入「雙人才能搶」與「需要切割器」欄位；預設不勾選；preset 相容／覆寫規則完全歸項目 1；不將欄位做成每筆偵察紀錄快照。
  - 驗收：兩個既有 UI 入口均可新增、編輯、儲存及重開後正確保留兩欄；舊展品保持未勾選；UI 不在 sighting／歷史紀錄建立不必要快照；本項 UI 測試通過。
  - Commit：`feat(ui): expose item player and cutter eligibility flags`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 4 次 finding 修正往復，第五輪 Review 通過。

- [x] **5. 進行中／歷史偵察的全欄位三段式排序**
  - 依賴：1。
  - 範圍：讓進行中與歷史 sightings 表的所有資料欄——時間、點位、展品、雙人才能搶、需要切割器、價格、占比、CP 值、指定、佐證、來源（不含操作欄）——都可排序。每欄點擊順序必須是原始 → 升冪 → 降冪 → 原始；`null`／空值永遠置後、同值保持穩定順序。live OCR、新增／編輯／刪除後保留目前排序並重新依其排序；進行中表與歷史表的 sort state 必須彼此獨立。
  - 驗收：兩張表每個列出的資料欄都通過三態、型別、null-last 與 stable-tie 測試；live OCR、手動編輯與刪除均不重設排序；切換／重載不造成資料遺失或兩張表互相污染排序狀態；本項排序測試通過。
  - Commit：`feat(sightings): add tri-state sorting to all data columns`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 1 次 finding 修正往復，第二輪 Review 通過。

- [x] **6. 四方案比較表與可展開背包明細**
  - 依賴：3、4。
  - 範圍：以 1–4 人比較表呈現四套方案；每列明列「次要總價」、「次要每人分紅」、「團隊總收益」、「整體每人分紅」、「切割器房主成本」、「房主實收」與可展開的背包拿法；不得再顯示「淨收益」。預設展開實際人數與推薦人數的聯集（相同只展開一次）；全為 $0、沒有推薦時只展開實際人數。移除背包建議中的重複人數輸入框，保留自動重算與手動重算。
  - 驗收：比較表同時呈現四方案且欄名、數值對應 API；不出現「淨收益」；預設展開 actual + recommended 聯集與全 $0 例外均正確；展開內容可讀且反映資格／近似狀態；不再出現重複人數輸入；本項 UI 測試通過。
  - Commit：`feat(ui): compare four crew plans with expandable bag details`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 2 次 finding 修正往復，第三輪 Review 通過。

- [x] **7. 文件、規格與完整自動化測試**
  - 依賴：1、2、3、4、5、6。
  - 範圍：更新 README 與 SPEC，涵蓋 v4 規則、限制、計算與操作；只補足前六項無法各自覆蓋的跨模組整合／UI 測試，並執行完整 test suite（各功能項目的直接測試必須已隨其 commit 完成）。
  - 驗收：文件與實作一致；跨模組整合／UI 邊界有測試；完整 suite 通過，且不把本應屬於項目 1–6 的功能測試延後到本項。
  - Commit：`docs(test): document v4 behavior and complete coverage`
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 1 次 finding 修正往復，第二輪 Review 通過。

- [x] **8. Browser QA、候選 exe 與 QA 報告**
  - 依賴：7。
  - 範圍：完成 browser QA，涵蓋 v4 主要流程與邊界情況；建置並驗證 Windows x64 架構的候選 exe（不進版控）；產出可追溯 QA 報告與必要證據。此項 completion commit 必須是 review 通過的 final candidate/readiness commit，供項目 9 的 tag 指向。
  - 驗收：QA 報告列出環境、測項、結果與已知限制；候選 exe 的 Windows x64 架構與可啟動核心流程均經驗證；阻斷問題皆修正並重測；completion commit 已通過 review 並明確作為 final candidate/readiness tag target；產物未被暫存或提交。
  - Commit：`test(qa): validate v4 candidate build and record browser QA`
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，依清單建立前的 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = B16 Windows 埠回退 blocker 1 次 finding 修正往復、第二輪 Review 通過；final QA 證據 1 次 finding 修正往復、第二輪 Review 通過。

  - 歷史狀態：本項完成時的候選 commit 是 v10 點位資格重構之前的版本；該候選仍保留作稽核紀錄，但不可作為新的 release tag 目標。完成點位規則重構後，必須由項目 10 產生新的候選與 QA 報告。

- [x] **9. Schema v10：雙人／切割器資格改由展品點位決定**
  - 依賴：1、3、4、5、6、7、8。
  - 範圍：新增 location-level `requires_two_players` 與 `requires_cutter`；v9→v10 migration 以各點位展品池的舊 item flags 做保守 OR backfill，並用 migration marker 避免重跑覆蓋人工修正。已知偵察位置、候選位置共識、混合候選與 legacy fallback 均由 resolver 明確標示來源；混合未知只在該資格會影響目前方案時排除。preset、地圖、統計、進行中／歷史紀錄與最佳化器均改用點位規則；保留舊 item flags 作相容 fallback，不再於 UI 提供 item-level 編輯。
  - 驗收：位置資格可持久化且重開不遺失；migration、preset 相容／安全重套用、候選混合與空池 fallback、active/history 即時同步、map/stats 競態與 PUT rollback、方案資格與警告、所有欄位排序及 UI regression 測試通過；完整 suite 與 Node 合約測試通過，Node heap 上限 64 MB；`data/`、`dist/`、`build/` 未變更，`LICENSE-AUDIT.md` 未觸碰。
  - Commit：`feat(locations): move loot eligibility rules to exhibit positions`（功能 commit 必須包含本項測試）。
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，經 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 多輪 source 與 coverage finding 修正後通過，最終 Review PASS。

- [x] **10. 修正後 Browser QA、fresh x64 candidate 與報告**
  - 依賴：9。
  - 範圍：針對 v10 點位資格重構後的完整流程重新執行 browser QA；建置並驗證新的 Windows x64 候選 exe（不進版控），更新可追溯 QA 報告與證據。舊項目 8 的候選不可沿用作本項 release readiness。
  - 驗收：涵蓋地圖／統計點位資格編輯、1–4 人方案、混合／空池／legacy fallback、進行中與歷史紀錄、排序與重開流程；fresh candidate 的 x64 架構與核心流程可啟動；阻斷問題修正並重測；completion commit 明確作為新的 release tag target；產物未被暫存或提交。QA 報告與 evidence 位於 `qa/v4/QA-REPORT.md`、`qa/v4/evidence/browser-v10.md`、`qa/v4/evidence/non-browser-v10.md`、`qa/v4/evidence/non-browser-v10-transcript.txt` 及 `qa/v4/evidence/v10/`；fresh candidate SHA-256 = `59D4633C02D5AF44EBC561E0A996DA987E62A0757199DD948737F95D075BDADA`，大小 `110098463` bytes，確認為 Windows x64。
  - Commit：`test(qa): revalidate v10 candidate build and record browser QA`
  - 實際模型紀錄：Plan = `gpt-5.6-sol/high`；Execute = `gpt-5.6-terra/max`（Luna 不可用，經 `gpt-5.6-sol/max` 仲裁採用替代模型）；Review = `gpt-5.6-sol/xhigh`；仲裁／finding 往復 = 兩輪 QA evidence finding 修正後通過，最終 Review PASS。

- [ ] **11. 發佈閘門：使用者更新資料後才打包／Release**
  - 依賴：10，以及使用者明確回覆「資料更新完成」。
  - 範圍：只有收到閘門回覆後才建立 tag `v4-heist-planner` 與 GitHub Release；tag 必須指向項目 10 已 review 通過的 fresh final candidate/readiness completion commit。Release 名稱固定為「v4 搶劫收益與組隊最佳化」、標記 Latest，絕不覆蓋既有 tag／Release `v3.1-ppocrv6`。Release 僅提供一個 Windows x64 壓縮包；再次核對包內 exe 為 x64，並含 `data/heist.db`、`data/settings.json` 及 `data/shots/` 下 208 張佐證截圖，精確排除 `data/app.log`、`data/.instance.lock`。Release 建立且 release review 通過後，才建立項目 11 completion commit 勾選本項，並寫入實際 Release URL 與 tag 目標 hash；tag 保持指向項目 10 commit，不必也不得改指向項目 11 的事後紀錄 commit。
  - 驗收：在使用者回覆前不 tag／不 release；回覆後先核對唯一 Windows x64 archive、其 x64 exe／`data/heist.db`／`data/settings.json`／`data/shots/` 結構與 208 張數量，再建立指定 tag 和 Latest Release；tag 解析到項目 10 的已審查 fresh final candidate/readiness completion commit；release review 通過後的項目 11 completion commit 已勾選 TODO 並記下實際 Release URL／tag 目標 hash；`v3.1-ppocrv6` 未被覆蓋；Release／archive 精確不含 `data/app.log` 與 `data/.instance.lock`；所有資料與打包產物均不進版控。
  - Commit：`chore(publication): record v4 release manifest and gate`。
  - 實際模型紀錄：Plan = pending；Execute = pending；Review = pending；仲裁／finding 往復 = pending。
  - 修訂說明：本項原始文字中的項目 8／9 release target 指涉已由項目 10／11 取代；實際 tag 必須指向項目 10 的 fresh candidate，並由項目 11 記錄 Release。
