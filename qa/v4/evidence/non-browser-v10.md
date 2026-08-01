# v10 non-browser candidate evidence

This evidence belongs to source `52a376deb78dc3012d2be494299cf64a3ee04e37`.
The executable and all runtime data were kept under the ignored candidate-local
directory:

`build/qa-item10/52a376deb78dc3012d2be494299cf64a3ee04e37/candidate/`

The repository-root `data/` directory was not read, copied, or modified.

## Baseline

- `.venv\\Scripts\\python.exe -m pytest -q`: **290 passed**, 8 dependency/Pillow
  deprecation warnings (39.81 seconds).
- `.venv\\Scripts\\python.exe -m compileall -q app`: **passed**.
- `node --check` over every `app/static/js/*.js`: **passed**.
- `pytest tests/test_item_flags_ui.py tests/test_sightings_sort_ui.py -q`:
  **2 passed**; the UI contract uses Node `--max-old-space-size=64` and a
  30-second timeout.
- `git diff --check`: **passed** (only Git's normal LF→CRLF warnings were
  emitted by the Windows worktree).

## Build and PE identity

- Build command: `.venv\\Scripts\\python.exe -m PyInstaller build.spec --noconfirm`
- PyInstaller 6.21.0 / Python 3.10.11 / Windows 10 x64.
- The original candidate build terminal recorded 83.2 seconds; its exact
  terminal start/end stamps were not retained.  The output file was created
  at approximately 20:14:46 local time and copied to the candidate at
  approximately 20:15:01.  An exact, separately labelled diagnostic rebuild
  interval is retained in
  [non-browser-v10-transcript.txt](non-browser-v10-transcript.txt); that
  diagnostic output was not substituted for this candidate.
- Fresh output was copied from ignored `dist/KortzHeistTracker.exe` to the
  candidate-local path above.
- Candidate size: **110,098,463 bytes**.
- Candidate SHA-256:
  **59D4633C02D5AF44EBC561E0A996DA987E62A0757199DD948737F95D075BDADA**.
- PE checks: DOS `MZ`; PE signature `PE\\0\\0`; COFF machine **`0x8664`**
  (Windows x64).

## B15 — single instance

PASS. The first candidate process tree was root `147224` → worker `132396` and
served the only listener on `127.0.0.1:8765`. A second launch (`151292`) exited
with code `1`; the original tree and sole listener remained. Both processes
were stopped by their verified PID tree after the check.

## B16 — occupied-port fallback

PASS. A synthetic external TCP holder occupied `127.0.0.1:8765` (holder root
`147260` → worker/listener `147664`). The candidate root `19820` → worker
`147008` selected **8766** and `GET /api/ocr/control` returned HTTP 200 with
`{"paused":true,"active_run_id":null}`. The holder and candidate trees were
then stopped by their exact verified PIDs; no listener remained.

## B17 — restart auto-end

PASS. Against the candidate-local database, `POST /api/runs` created synthetic
run `1` (`QA B17 restart auto-end`) and `/api/runs/active` returned it. The
candidate tree `95932` → `130156` was force-stopped by those exact PIDs. On the
next startup (`150624` → `146280`), `/api/runs/active` returned `null`,
`/api/runs/1` reported a non-null `ended_at` (`2026-08-01T20:22:03`), and
`/api/ocr/control` reported `active_run_id:null, paused:true`.

## B18 — frozen startup and RapidOCR

PASS. The fresh candidate served `/` with HTTP 200 and HTML content, and
`/api/ocr/control` returned HTTP 200 with no active run and OCR paused. The
frozen `/api/ocr/status` response reported:

`OCR 引擎就緒（RapidOCR / onnxruntime，PP-OCRv6 rec 模型，rec 字典 18710 字，不需要語言包）`

The frozen settings endpoint retained `ocr_engine:rapidocr`, cutter default
`70000`, postal default `120000`, and the candidate's static UI was reachable.

## Cleanup

All candidate and holder process trees were stopped using their recorded root
and worker PIDs. No broad `node`/Python kill was used. Only candidate-local
synthetic `data/` files were created. This page records the result summary;
the complete retained transcript of HTTP responses, PIDs, startup log, and
diagnostic build interval is in
[non-browser-v10-transcript.txt](non-browser-v10-transcript.txt).
