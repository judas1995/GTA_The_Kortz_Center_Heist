# v10 Candidate QA Report (source 52a376d)

Status: **PASS / NON-RELEASE** (B05–B07 partial Browser observation;
source-contract supplement).  This item-10 candidate is source
`52a376deb78dc3012d2be494299cf64a3ee04e37`, with fresh x64 build, non-browser
B15–B18 evidence, and connected in-app Browser B01–B14 evidence (with
explicit partial rows and follow-up coverage) recorded in
[non-browser-v10.md](evidence/non-browser-v10.md) and
[browser-v10.md](evidence/browser-v10.md).  The old item-8 candidate below is
retained for audit history only and **must not be used as a release/tag
target**.

Candidate identity: SHA-256
`59D4633C02D5AF44EBC561E0A996DA987E62A0757199DD948737F95D075BDADA`,
`110098463` bytes, DOS `MZ`, PE `PE\0\0`, COFF `0x8664` (Windows x64).
Browser history/location-rule evidence includes
[`v10/history-location-rules.jpg`](evidence/v10/history-location-rules.jpg), a
before/after capture with the checked/是 state above and unchecked/否 state
below, and [`v10/history-follow-up.jpg`](evidence/v10/history-follow-up.jpg)
for the ended-run four-plan/history follow-up.

The Browser evidence is intentionally conservative: B05–B07 retain
**PARTIAL** status because the session did not directly inject a concurrent
catalog echo or failed PUT/refresh; source contract tests cover those
pending/rollback paths.  These are documented, non-blocking Browser
observation limitations rather than unresolved product defects.  The candidate
is the release-readiness target pending reviewer sign-off and packaging.

The fresh candidate is isolated under the ignored path
`build/qa-item10/52a376deb78dc3012d2be494299cf64a3ee04e37/candidate/`; no
repository-root `data/` was read, copied, or modified.  No tag, release, or
archive has been created; packaging/reviewer sign-off remains outstanding.

---

# Historical v4 Candidate QA Report (retained; not release)

Status: **PASS**.  Browser checks B01–B14 and non-browser candidate checks
B15–B18 passed on the isolated post-fix build below.  After the final browser
check, an API read confirmed `active_run: null`, `active_run_id: null`, and
`paused: true` on the retained candidate.

## Candidate identity and isolation

- Source commit: `1b38be658d89bdd7a13e4fa00c9fd73ea79a605a` (`main`)
- Build command: `.venv\Scripts\python.exe -m PyInstaller build.spec --noconfirm`
- Build start/end (UTC): `2026-07-31T17:10:47.1229896Z` →
  `2026-07-31T17:11:29.8194268Z` (42.696 seconds)
- Candidate SHA-256:
  `290C1A5ED5F99C9FFD64FB2177442BE3194967E92FE3B56F536D87D706596DA1`
- Candidate size: `110,088,663` bytes
- PE verification: DOS `MZ`, PE signature `PE\0\0`, COFF machine `0x8664`
  (Windows x64)
- PyInstaller's fresh ignored output was
  `dist/KortzHeistTracker.exe`; its SHA-256 matches the copied QA executable.
- The executable actually launched for QA and all synthetic QA data lived only
  under the ignored path
  `build/qa-item8/1b38be658d89bdd7a13e4fa00c9fd73ea79a605a/candidate/`.
  Both output locations are ignored.  The repository-root `data/` directory
  was not read, copied, or modified.

## Baseline validation

- `.venv\Scripts\python.exe -m pytest -q`: `282 passed`, 8 dependency/Pillow
  deprecation warnings.
- `node --check` over all 10 `app/static/js/*.js` files: passed.
- `git diff --check`: passed.
- The tracked worktree was clean before QA; the only unrelated status entry is
  the pre-existing untracked `LICENSE-AUDIT.md`, which was not touched.

## Candidate non-browser checks

| ID | Result | Evidence |
| --- | --- | --- |
| B15 single-instance protection | PASS | A second launch exited `1`; candidate process count and the sole 8765 listener were unchanged. |
| B16 occupied-port fallback | PASS after fix | An external listener held 8765; candidate announced and served on 8766.  The pre-fix candidate failure is retained for comparison. |
| B17 restart recovery | PASS | An active fixture run was force-stopped with the verified candidate process tree; the next startup ended it and returned no active run. |
| B18 startup and frozen dependencies | PASS | Fresh candidate served its static UI/API, began with OCR paused, initialized both Windows OCR and frozen RapidOCR/PP-OCRv6 successfully. |

Detailed commands, process IDs, endpoint assertions, and ignored log locations
are in [non-browser evidence](evidence/non-browser.md).

## Browser checks B01–B14

All browser checks passed against `http://127.0.0.1:8766/` through the actual
candidate UI.  They covered navigation, settings persistence, the four
one-to-four-player plans, cutter/postal-van accounting, eligibility flags,
active/history sorting, live OCR pause/resume updates, and ending a run.  The
final post-B14 API assertion was `active_run: null` and `paused: true`.

| ID | Result | Evidence |
| --- | --- | --- |
| B01 candidate UI and navigation | PASS | Correct title, connected WebSocket, all five main pages rendered (Map, Runs, Statistics, Settings, and Export/Import), and final browser console warnings/errors were empty. |
| B02 settings and RapidOCR | PASS | Saved/reloaded RapidOCR, poll 7, beep/screenshots enabled, cutter default 71,000, and postal default 121,000; the real OCR status reported PP-OCRv6 with the 18,710-character dictionary. |
| B03 empty-run lifecycle | PASS | Ending run 3 and opening/pausing an empty run showed four zero-value plans, direct-purchase host cost/take of −71,000, no recommendation, then ended the empty run. |
| B04 player normalization | PASS | UI normalized 0→1, 5→4, 2.5→2; an empty value on blur fell back to the previous 2, and the final value was 2. |
| B05–B07 plan accounting | PASS | Four fixed plan rows, canonical financial fields, expandable bags, primary ×4, confirmed postal-van value, and a cutter cost deducted only from the host fields. |
| B08–B09 eligibility | PASS | Live item-flag edits propagated to sightings/plans; solo excluded only actual two-player/cutter requirements, while an ordinary non-cutter 30% item remained eligible. |
| B10–B12 sorting | PASS | Active and history tables each exposed all 11 sortable columns with stable asc→desc→none behavior; price-sorted active rows reordered live and sorting state remained independent. |
| B13 OCR pause/resume | PASS | A paused OCR API injection returned `recorded:false, reason:"ocr paused"`; resumed OCR updated the existing row and added a new row over WebSocket, then the UI paused OCR again. |
| B14 final end/history | PASS | Ending run 3 removed active controls; its history retained all four plan rows and six price-sorted sightings. |

Detailed steps, exact UI observations, OCR response data, and screenshot
inventory are in [browser evidence](evidence/browser.md).

## Test-harness memory incident

During QA setup, the previously reported Node memory spike was reproduced and
fixed in the test harness before this candidate was built: a failing direct
assertion formatted a cyclic MiniDOM object graph and reached 2.18 GiB in
4.35 seconds.  The assertion now compares boolean node identity; all five
Python-launched Node harnesses use a 64 MiB old-space command-line limit and a
timeout.  Repeated full-suite runs after the fix left no Node process behind.

During this browser pass, the Browser CUA Node process was about 106.5 MiB and
the candidate's two processes together were about 208 MiB.  No GB-scale Node
growth recurred.  These observations are distinct from the resolved test
harness failure above.

## Known limitations

- This report covers a synthetic isolated database only; it does not validate
  the user's real data.
- No tag, Release, release archive, or user-data packaging action has been
  performed.  The publication gate remains closed until the user explicitly
  confirms that their data update is complete.
