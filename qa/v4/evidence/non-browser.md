# Non-browser candidate evidence

## Build and architecture

The post-fix source was `main@1b38be658d89bdd7a13e4fa00c9fd73ea79a605a`.
A fresh PyInstaller build completed successfully in 42.696 seconds.  The copy
executed for QA had SHA-256
`290C1A5ED5F99C9FFD64FB2177442BE3194967E92FE3B56F536D87D706596DA1`, size
110,088,663 bytes, DOS signature `4D5A`, PE signature `50450000`, and COFF
machine `0x8664`.

## B15 — single instance

The primary onefile process pair was `124696,132252`; listener `132252` served
127.0.0.1:8765.  A second launch (`129516`) exited with code 1.  Its stdout
reported the same-data-directory single-instance condition; no extra candidate
process or listener remained.

## B16 — occupied port regression and retest

Pre-fix evidence is retained under the ignored candidate path for
`ba2e4c2271883f82507a694a590cc4d4a1c3df95`:

- an external listener occupied 8765;
- the old candidate still selected 8765; and
- uvicorn then exited with `[Errno 10048]` while binding 127.0.0.1:8765.

The minimal reviewed fix removes `SO_REUSEADDR` from `main.find_free_port()`'s
availability probe and has an OS-controlled regression test.  On the post-fix
candidate, external holder worker `124500` owned 8765 and candidate worker
`132336` owned 8766.  The frozen stdout explicitly reported the default port
was occupied and that it had changed to 8766; `GET /api/ocr/control` at
127.0.0.1:8766 returned HTTP 200 with no active run and `paused: true`.
The holder's exact bootstrap/worker tree (`102180,124500`) was then stopped;
no listener remained on 8765.

## B17 — interrupted active run recovery

Synthetic active run 2 was verified open, then only its verified onefile
candidate worker/root pair (`132252,124696`) was force-stopped.  The next
candidate startup served 8765 with worker `32448`; `/api/runs/active` returned
JSON null and `/api/runs/2` had a non-null `ended_at`.  This demonstrates the
product rule that a run left open across program restart is treated as ended.

## B18 — startup and dependency smoke

The fresh candidate initially served its static assets plus `/api/ocr/control`
at 127.0.0.1:8765, with `paused: true` and no active run.  Its Windows OCR
status was available for `zh-Hant`.  On the retained post-fix candidate,
switching settings to RapidOCR and requesting `/api/ocr/status` returned:

`OCR 引擎就緒（RapidOCR / onnxruntime，PP-OCRv6 rec 模型，rec 字典 18710 字，不需要語言包）`

Switching back to Windows OCR also remained available.  The candidate worker
working set was 89.5 MiB before the RapidOCR smoke and 170.6 MiB afterward;
the retained browser candidate worker is 192.6 MiB.  This is distinct from the
resolved cyclic-MiniDOM Node test-memory incident.

## Synthetic fixture for browser QA

At the start of Browser QA, the retained candidate at 127.0.0.1:8766 had
locations 1–2, items 1–7, history runs 1–2, and active run 3.  Run 3 began
with the OCR sighting `e6a560ef-4d54-45fa-992a-4bf31a7a0209` and a retrievable
366,663-byte shot.  The fixture exposed all four plans, initially marked OCR
paused, excluded only actual two-player/cutter requirements for the solo plan,
and left the ordinary 30% item eligible.

Browser checks B03 and B14 subsequently ended their active runs.  The final
candidate state is therefore no active run with OCR paused; run 3 is now a
history record, not an active fixture.

All detailed stdout/stderr files are intentionally kept in the ignored
`build/qa-item8/.../candidate/` folders, not versioned.
