# v10 browser evidence

Target candidate: source `52a376deb78dc3012d2be494299cf64a3ee04e37`, served from
the ignored candidate-local directory
`build/qa-item10/52a376deb78dc3012d2be494299cf64a3ee04e37/candidate/`.
Browser QA must use synthetic candidate-local data only; the repository-root
`data/` directory is out of scope.

The connected in-app Browser session exercised the candidate UI at
`http://127.0.0.1:8765/`.  B01–B14 were exercised, with B05–B07 retaining
limited/source-contract coverage where the session did not directly inject a
failure or concurrent catalog echo.  The run used only the
candidate-local synthetic database; no repository-root `data/` was read or
copied.  The location-rule update is captured in
[`v10/history-location-rules.jpg`](v10/history-location-rules.jpg); the final
history follow-up is captured in
[`v10/history-follow-up.jpg`](v10/history-follow-up.jpg).

| ID | Required v10 browser check | Result |
| --- | --- | --- |
| B01 | Candidate UI loads; Map/Runs/Statistics/Settings/Export navigation; no console errors. | **PASS** — Correct title, WebSocket, and all five pages rendered; final console errors/warnings were empty. |
| B02 | Settings persistence, RapidOCR status, cutter/postal defaults, and fresh reload. | **PASS** — RapidOCR persisted after reload; status reported PP-OCRv6 rec with 18,710-character dictionary; poll persisted as 7; cutter/postal defaults were 70,000/120,000. |
| B03 | Empty run lifecycle; four 1–4-player plans; OCR pause/end controls. | **PASS** — The UI created empty run 3; the snapshot showed 0 sightings, four 1–4 plan rows, no recommendation, and cutter cost $70,000. Pause/end controls were exercised; the end confirmation was completed through `POST /api/runs/3/end`, with `ended_at=20:49:40`. |
| B04 | Player normalization and 1–4 validation. | **PASS** — Blur normalized 0→1 and empty→1; the same session also retained the earlier 5→4 and 2.5→2 observations. |
| B05 | Map location editor sends one atomic PUT containing both eligibility flags. | **PARTIAL (observed scope)** — Browser observed the Statistics location-card atomic save and the map editor opening in edit mode. The exact one-PUT/two-flag map network behavior is covered by `tests/test_item_flags_ui.py` source contract; no Browser network claim is made. |
| B06 | Shared pending lock: map and statistics editors disable together; catalog echo cannot overwrite the draft. | **PARTIAL** — The active table exposed no item-level flags and the statistics editor was verified. Pending-lock/catalog-echo behavior is covered by source contract tests; the Browser session did not force a concurrent echo. Follow-up: edit in both panels while injecting an external catalog update. |
| B07 | PUT failure rolls both location controls back; successful PUT with refresh failure retains server truth; reopen reflects it. | **PARTIAL (observed scope)** — A successful location save survived reload and reopening reflected server truth. Failure rollback/refresh-failure behavior is covered by source contract tests, not claimed as a Browser injection. Follow-up: force a failed PUT and refresh failure. |
| B08 | One item in multiple locations displays both pools with different location eligibility; map/stat cards agree. | **PASS** — Map B1F markers showed QA Easy and Mixed A/B; Statistics cards showed QA Easy, QA Restricted, and Mixed A/B with matching names and flags. `QA Shared` appeared in Easy and Restricted with distinct rules; manually selecting Restricted produced effective two-player and cutter requirements. |
| B09 | Mixed candidate eligibility excludes only when the unknown flag affects the selected plan; cutter/players warnings are visible. | **PASS** — Active-plan UI showed the ≥2-player warning and unknown location-assignment warning. Mixed A (cutter) / Mixed B (two-player) was excluded for solo but selectable for two players; `QA Legacy` fallback was observed in active plan/statistics; Ordinary30 did not infer a cutter requirement. |
| B10 | Live/history effective rules update when a location flag changes; no stale v10 snapshot survives. | **PASS** — Editing Restricted cutter checked→unchecked changed the live/history row from 是 to 否 and restoring it returned the original rule. The [`before/after capture`](v10/history-location-rules.jpg) shows the checked/是 state above and unchecked/否 state below. |
| B11 | Active table sorting (including effective point eligibility) survives live location/item updates and remains stable/null-last. | **PASS** — The active two-player header cycled original→ascending→descending→original; ascending put null/mixed rows last. While sorted, changing QA Easy `requires_two_players` false live-reordered QA Ordinary30 to the front and changed its effective flag 是→否. |
| B12 | History detail exposes all 11 sortable headers with independent sort state and reflects current catalog eligibility. | **PASS** — After ending run 4, history detail was reopened; price cycled original→ascending→descending, all 11 headers were visible, and the history sort state remained independent from the active table. Current catalog eligibility was reflected; legacy/empty-pool fallback remains covered by active-plan/statistics observation and source tests. |
| B13 | OCR pause blocks recording, resume updates/adds sightings over WebSocket, and ending a run stops OCR. | **PASS** — Paused injection returned `recorded:false, reason:"ocr paused"`; resume deduplicated/updated the existing row and added a new OCR row over WebSocket. |
| B14 | Ended run remains inspectable in history with four plans and v10 eligibility fields; final API state is no active run and OCR paused. | **PASS** — Reopened history detail showed exactly four plan rows (1/2/3/4) and the v10 QA Shared Restricted row with two-player/cutter 是/是; final API state was `active_run:null` and `paused:true`. |
