# Darnahi goals for the daily check

Darnahi is a phone-first app for keeping health records on your own server. It should:

1. **Store** any record a patient collects: PDFs (text and scanned), C-CDA XML, FHIR JSON, phone photos
   of handwritten notes and prescriptions, CSV logs, text reports and DICOM images.
2. **Derive meaningful insights**: answer questions with cited excerpts; read handwriting; surface
   trends (blood pressure, glucose, A1c), out-of-range lab values, and safety issues such as a documented
   allergy alongside a prescription from the same drug class.
3. **Share encrypted records seamlessly**: AES-encrypted ZIP, one-use links, and a password sent separately.

## How the daily check works

`harnesses/cron/run_daily.sh` runs at 06:00. It starts the real app if it is off, then runs
`harnesses/e2e_check.py`. That check uses a throwaway instance on port 3101 with temporary folders
and the synthetic files in `harnesses/samples`, and deletes them afterwards. Reports are written to
`harnesses/reports/<date>/` and pruned after 14 days.

Two Claude agents follow the check. The **fixer** runs only when something failed or warned and writes
`fixes.md`. The **humanizer** runs every day: it makes one to three phone UI usability improvements
(tap targets, readable text, plain words, clear feedback, accessibility) and writes `ui.md`. Both re-run
the check, never commit, and are skipped while earlier changes are uncommitted.

## Constraints

- Keep prompts to local Ollama models at most half a page: instructions plus identity under 200 words,
  and record excerpts within about 2,400 characters. Tighten wording rather than adding sentences.
  `e2e_check.py` enforces the instruction limit.
- Python 3.10 must keep working (the venv runs 3.10). Avoid 3.11+ APIs such as `asyncio.timeout`.
- Everything runs locally. Model calls go to local Ollama (`medgemma2` for chat and vision,
  `embeddinggemma-2` for embeddings).
- Never touch `data/`, `instance/` or real records. Never commit or push automatically.

## Backlog (proposed, not yet approved)

- An **Insights** page: latest labs with flags, BP and glucose trends from all sources, the
  allergy-vs-medication check (Ask already runs it, see `medication_safety.py`), and a medication list built from every record.
- Phone sharing: AES ZIPs do not open in iOS Files. Offer a recipient page that decrypts in the browser.
- Capture from the phone camera on the upload page, with an automatic crop and contrast fix.
