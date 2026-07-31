# Browser candidate evidence

## Target and final state

Browser QA used the retained isolated candidate at `http://127.0.0.1:8766/`.
It used synthetic candidate-local locations, items, runs, and screenshots only;
the repository-root `data/` directory was not read, copied, or modified.

After B14, direct API reads confirmed:

- `GET /api/runs/active` returned JSON `null`.
- `GET /api/ocr/control` returned `active_run_id: null` and `paused: true`.

## B01 — candidate navigation and browser health

The candidate opened with the correct title and a connected WebSocket.  The
real UI rendered all five main pages: Map, Runs, Statistics, Settings, and
Export/Import.  The final browser console contained no warnings or errors.

## B02 — settings and frozen RapidOCR

The UI set and persisted RapidOCR, poll interval 7, beep enabled, screenshot
saving enabled, cutter default 71,000, and postal-van default 121,000.  After
reload, the values remained.  A real OCR status request showed RapidOCR with
onnxruntime, PP-OCRv6, and the 18,710-character recognition dictionary.  The
smoke did not fabricate a notification result.

## B03 — empty run and lifecycle

The UI ended fixture run 3, opened an empty run, and immediately paused OCR.
All four 1–4-player plan rows existed.  Secondary total, secondary per player,
team total, and overall per-player income were `$0`; direct-purchase host cost
and host take were `−$71,000`.  No recommendation appeared, and only the
actual one-player detail was expanded by default.  The new run captured the
71,000/121,000 defaults, then the UI ended that empty run.

## B04 — player input normalization

The UI normalized player values as follows: `0 → 1`, `5 → 4`, and `2.5 → 2`.
An empty input on blur fell back to the previous value of 2; the final active
value was 2.

## B05–B07 — four-plan display and accounting

The active UI set four players, direct-purchase cutter cost 70,000, confirmed
the postal-van's actual value, and enabled primary target ×4.  The comparison
displayed fixed 1/2/3/4-player rows, a recommendation for one player and an
actual-player marker for four players.  All four bag-detail sections could be
expanded, and the manual recalculation control updated the plans.

The six canonical financial fields were present and no deprecated net-income
field appeared.  The cutter's −70,000 appeared only in host cost/host take,
not as a deduction from team total; the confirmed postal-van was included.

## B08–B09 — live eligibility behavior

From Statistics, the UI changed `QA OCR目標` to require a cutter.  Its exact
OCR sighting `e6a560ef-4d54-45fa-992a-4bf31a7a0209` immediately showed
two-player `否`, cutter `是`, source OCR, and a screenshot marker; plans
recalculated live.

With cutter acquisition changed to "not acquired", the solo plan explicitly
excluded cutter items.  A requested `QA 雙人目標` was also excluded for solo
with the warning `需要至少兩名玩家`; it became selectable at 2+ players.
`QA 普通30目標` has `bag_pct=30` but no cutter requirement and remained
eligible, demonstrating that the product does not infer eligibility from 30%.
The recommendation became two players while the actual marker stayed four.

## B10–B12 — sorting and live updates

The active-sighting table exposed these 11 headings: time, location, item,
two-player requirement, cutter requirement, price, bag percentage, CP,
requested, screenshot, and source.  Each header was clicked through
ascending, descending, and none; `aria-sort` and `aria-label` matched each
state.  Returning to none restored the original stable order, including ties.

With active price ascending, keyboard editing changed `QA 普通30目標` from
81,000 to 45,000 and immediately re-sorted the row without clearing the sort
state.  Deleting the cutter row also preserved price ascending.  Later OCR
updates changed `QA OCR目標` from 61,000 to 63,000 and added `QA 切割器目標`
at 97,000; both appeared in their correct ascending positions.

The expanded history fixture had the same 11 sortable headings and the same
three-state behavior.  Its price-ascending state stayed independent from the
active table's price-ascending state.

## B13 — OCR pause/resume

With the UI's OCR control paused, an API injection of `QA OCR目標` at 63,000
returned `{"recorded":false,"reason":"ocr paused"}` and the UI remained at
five rows.  The UI then used its real "resume OCR" control.  The same payload
returned `recorded:true` and updated the existing OCR sighting.  To also prove
an added row rather than only de-duplication, an injection of `QA 切割器目標`
at 97,000 returned `recorded:true` with new UID
`00ae5f37-374c-4c82-b688-515e462f7048`; WebSocket delivery made the UI six
rows.  The UI's real pause control was used again and its button returned to
"恢復 OCR".

## B14 — ending the run and history inspection

The UI ended active run 3.  Active run controls disappeared, leaving only the
new-run control.  In Statistics, the just-ended run retained all four plan
rows and six history sightings, with its price-ascending state preserved.

## Retained screenshots

The two local screenshots retained with this evidence are
[`01-settings.png`](01-settings.png) and
[`02-four-plans.png`](02-four-plans.png).  The remaining browser assertions
are recorded precisely in this document, but no additional local screenshot
files are claimed or implied.
